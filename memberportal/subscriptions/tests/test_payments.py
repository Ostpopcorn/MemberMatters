"""The payment writer, and the status derived from payments."""

from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

import pytest

from subscriptions import payments
from subscriptions.models import Payment, Subscription
from subscriptions.payments import ReportedPayment
from tests.factories import PaymentPlanFactory, ProfileFactory

pytestmark = pytest.mark.django_db

T0 = datetime(2026, 3, 1, tzinfo=dt_timezone.utc)


def subscription(payer, **fields):
    fields.setdefault("state", Subscription.State.ACTIVE)
    fields.setdefault("legacy_status", "active")
    return Subscription.objects.create(payer=payer, **fields)


def reported(**fields):
    values = {
        "external_ref": "in_1",
        "state": Payment.State.UNPAID,
        "amount_cents": 5000,
        "currency": "SEK",
        "period_start": T0,
        "period_end": T0 + timedelta(days=31),
        "due_date": T0 + timedelta(days=14),
    }
    values.update(fields)
    return ReportedPayment(**values)


@pytest.fixture
def row():
    return subscription(ProfileFactory(), external_ref="sub_1")


class TestRecord:
    def test_the_first_report_creates_the_payment(self, row):
        payment = payments.record(row, reported())

        assert payment.subscription == row
        assert payment.state == Payment.State.UNPAID
        assert payment.amount_cents == 5000
        assert payment.currency == "sek"
        assert payment.period_end == T0 + timedelta(days=31)
        assert payment.due_date == T0 + timedelta(days=14)
        assert payment.paid_at is None
        assert payment.version == 1

    def test_a_replayed_report_changes_nothing(self, row):
        payments.record(row, reported())

        payment = payments.record(row, reported())

        assert payment.version == 1
        assert Payment.objects.count() == 1

    def test_payment_sets_the_paid_amount_and_date(self, row):
        payments.record(row, reported())

        payment = payments.record(
            row, reported(state=Payment.State.PAID, amount_cents=4500, paid_at=T0)
        )

        assert payment.state == Payment.State.PAID
        assert payment.amount_cents == 4500
        assert payment.paid_at == T0
        assert payment.version == 2

    @pytest.mark.parametrize("final", [Payment.State.PAID, Payment.State.VOID])
    def test_a_final_state_survives_a_late_report(self, row, final):
        paid_at = T0 if final == Payment.State.PAID else None
        payments.record(row, reported(state=final, amount_cents=4500, paid_at=paid_at))

        payment = payments.record(row, reported(state=Payment.State.UNPAID))

        assert payment.state == final
        assert payment.amount_cents == 4500
        assert payment.paid_at == paid_at

    def test_a_late_report_still_fills_what_was_missing(self, row):
        payments.record(
            row,
            reported(state=Payment.State.PAID, paid_at=T0, period_start=None),
        )

        payment = payments.record(row, reported())

        assert payment.period_start == T0

    def test_a_report_without_a_period_keeps_the_recorded_one(self, row):
        payments.record(row, reported())

        payment = payments.record(row, reported(period_start=None, period_end=None))

        assert payment.period_start == T0
        assert payment.version == 1

    def test_the_price_names_the_plan(self, row):
        plan = PaymentPlanFactory()

        payment = payments.record(row, reported(price_id=plan.stripe_id))

        assert payment.plan == plan

    def test_a_price_no_plan_holds_leaves_the_plan_empty(self, row):
        payment = payments.record(row, reported(price_id="price_unknown"))

        assert payment.plan is None
        assert payments.record(row, reported(price_id="price_unknown")).version == 1

    def test_the_plan_never_changes_once_known(self, row):
        plan = PaymentPlanFactory()
        payments.record(row, reported(price_id=plan.stripe_id))

        payment = payments.record(
            row, reported(price_id=PaymentPlanFactory().stripe_id)
        )

        assert payment.plan == plan

    def test_a_later_report_fills_a_plan_unknown_before(self, row):
        payments.record(row, reported(state=Payment.State.PAID, paid_at=T0))
        plan = PaymentPlanFactory()

        payment = payments.record(
            row, reported(state=Payment.State.PAID, paid_at=T0, price_id=plan.stripe_id)
        )

        assert payment.plan == plan
        assert payment.version == 2

    def test_a_payment_stays_with_its_subscription(self, row):
        payments.record(row, reported())
        other = subscription(row.payer, external_ref="sub_1")

        payment = payments.record(other, reported(state=Payment.State.PAID, paid_at=T0))

        assert payment.subscription == row
        assert payment.state == Payment.State.PAID

    def test_recording_changes_no_subscription(self, row):
        version = row.version

        payments.record(row, reported(state=Payment.State.PAID, paid_at=T0))

        row.refresh_from_db()
        assert row.version == version


class TestSubscriptionFor:
    def test_none_without_an_id_or_a_match(self, row):
        assert payments.subscription_for(row.payer, None) is None
        assert payments.subscription_for(row.payer, "") is None
        assert payments.subscription_for(row.payer, "sub_other") is None

    def test_only_the_payers_own(self, row):
        assert payments.subscription_for(ProfileFactory(), "sub_1") is None

    def test_the_latest_by_default(self, row):
        later = subscription(row.payer, external_ref="sub_1")

        assert payments.subscription_for(row.payer, "sub_1") == later

    def test_the_one_current_when_the_payment_was_raised(self, row):
        Subscription.objects.filter(pk=row.pk).update(created=T0)
        later = subscription(row.payer, external_ref="sub_1")
        Subscription.objects.filter(pk=later.pk).update(created=T0 + timedelta(days=60))

        assert (
            payments.subscription_for(row.payer, "sub_1", T0 + timedelta(days=1)) == row
        )
        assert (
            payments.subscription_for(row.payer, "sub_1", T0 + timedelta(days=61))
            == later
        )

    def test_the_earliest_for_a_payment_older_than_every_row(self, row):
        # An adopted row is created long after the payments it took over.
        subscription(row.payer, external_ref="sub_1")

        assert payments.subscription_for(row.payer, "sub_1", T0) == row


@pytest.mark.parametrize(
    "state, billing_method, paid, status",
    [
        (Subscription.State.ACTIVE, "card", False, "active"),
        (Subscription.State.ACTIVE, "card", True, "active"),
        (Subscription.State.ACTIVE, "invoice", False, "pending"),
        (Subscription.State.ACTIVE, "invoice", True, "active"),
        (Subscription.State.CANCELLING, "card", True, "cancelling"),
        (Subscription.State.CANCELLING, "invoice", False, "cancelling"),
        (Subscription.State.CANCELLED, "card", True, "inactive"),
        (Subscription.State.CANCELLED, "invoice", False, "inactive"),
    ],
)
def test_derived_status(state, billing_method, paid, status):
    assert payments.derived_status(state, billing_method, paid) == status
