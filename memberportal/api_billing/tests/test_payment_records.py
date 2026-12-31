"""Payments recorded from Stripe invoices: how an invoice reads as a payment,
and which webhook events record it on which subscription."""

from datetime import datetime
from datetime import timezone as dt_timezone

import pytest

from api_billing.invoices import reported_payment
from api_billing.models import ProcessedStripeEvent
from profile.models import Profile, SignupTriggeredBy
from subscriptions import payments
from subscriptions.models import Payment, Subscription
from tests.factories import PaymentPlanFactory, ProfileFactory

from .conftest import CUSTOMER_ID, SUBSCRIPTION_ID, build_event, build_invoice

JAN_1 = 1767225600  # 2026-01-01 00:00 UTC
FEB_1 = 1769904000  # 2026-02-01 00:00 UTC
JAN_15 = 1768435200  # 2026-01-15 00:00 UTC
MAR_1 = 1772323200  # 2026-03-01 00:00 UTC


def when(timestamp):
    return datetime.fromtimestamp(timestamp, tz=dt_timezone.utc)


def stripe_invoice(schema="legacy", **fields):
    values = {
        "status": "open",
        "billing_reason": "subscription_cycle",
        "amount_due": 5500,
        "amount_paid": 0,
        "currency": "aud",
        "created": JAN_1,
        "due_date": JAN_15,
        "lines": {"data": [{"period": {"start": JAN_1, "end": FEB_1}}]},
    }
    values.update(fields)
    return build_invoice(schema, **values)


def line(schema, price, start=JAN_1, end=FEB_1, proration=False, kind="subscription"):
    """An invoice line billing `price` for a period, in either schema."""
    if schema == "basil":
        return {
            "parent": {
                "type": f"{kind}_item_details",
                "subscription_item_details": {"proration": proration},
            },
            "pricing": {"price_details": {"price": price}},
            "period": {"start": start, "end": end},
        }
    return {
        "type": "subscription" if kind == "subscription" else "invoiceitem",
        "price": {"id": price},
        "proration": proration,
        "period": {"start": start, "end": end},
    }


def paid(schema="legacy", **fields):
    values = {
        "status": "paid",
        "amount_paid": 5500,
        "status_transitions": {"paid_at": JAN_15},
    }
    values.update(fields)
    return stripe_invoice(schema, **values)


class TestReportedPayment:
    def test_an_open_invoice_asks_for_the_amount_due(self):
        reported = reported_payment(stripe_invoice())

        assert reported.external_ref == "in_test123"
        assert reported.state == Payment.State.UNPAID
        assert reported.amount_cents == 5500
        assert reported.currency == "aud"
        assert reported.created == when(JAN_1)
        assert reported.due_date == when(JAN_15)
        assert reported.paid_at is None

    def test_a_paid_invoice_records_what_was_paid_and_when(self):
        reported = reported_payment(paid(amount_due=5500, amount_paid=5000))

        assert reported.state == Payment.State.PAID
        assert reported.amount_cents == 5000
        assert reported.paid_at == when(JAN_15)

    def test_a_paid_invoice_without_a_payment_date_takes_the_one_given(self):
        moment = when(FEB_1)

        reported = reported_payment(paid(status_transitions={}), paid_at=moment)

        assert reported.paid_at == moment

    @pytest.mark.parametrize(
        "status, state",
        [
            ("void", Payment.State.VOID),
            ("uncollectible", Payment.State.UNPAID),
        ],
    )
    def test_other_statuses(self, status, state):
        assert reported_payment(stripe_invoice(status=status)).state == state

    def test_a_draft_records_nothing(self):
        assert reported_payment(stripe_invoice(status="draft")) is None

    def test_the_period_spans_every_line(self):
        reported = reported_payment(
            stripe_invoice(
                lines={
                    "data": [
                        {"period": {"start": JAN_15, "end": FEB_1}},
                        {"period": {"start": JAN_1, "end": JAN_15}},
                    ]
                }
            )
        )

        assert reported.period_start == when(JAN_1)
        assert reported.period_end == when(FEB_1)

    def test_an_invoice_without_lines_has_no_period(self):
        reported = reported_payment(stripe_invoice(lines=None))

        assert reported.period_start is None
        assert reported.period_end is None

    def test_the_price_is_the_subscription_lines(self, invoice_schema):
        invoice = stripe_invoice(
            invoice_schema, lines={"data": [line(invoice_schema, "price_monthly")]}
        )

        assert reported_payment(invoice).price_id == "price_monthly"

    def test_after_a_price_change_the_new_price_counts(self, invoice_schema):
        # Prorations of both prices for the rest of January, then February
        # at the new price.
        lines = [
            line(invoice_schema, "price_old", JAN_15, FEB_1, proration=True),
            line(invoice_schema, "price_new", JAN_15, FEB_1, proration=True),
            line(invoice_schema, "price_new", FEB_1, FEB_1 + 2419200),
        ]
        invoice = stripe_invoice(invoice_schema, lines={"data": lines})

        assert reported_payment(invoice).price_id == "price_new"

    def test_a_full_line_counts_before_a_proration_of_the_same_period(
        self, invoice_schema
    ):
        lines = [
            line(invoice_schema, "price_old", proration=True),
            line(invoice_schema, "price_monthly"),
        ]
        invoice = stripe_invoice(invoice_schema, lines={"data": lines})

        assert reported_payment(invoice).price_id == "price_monthly"

    def test_a_one_off_line_has_no_say(self, invoice_schema):
        lines = [
            line(invoice_schema, "price_monthly"),
            line(invoice_schema, "price_fee", JAN_1, FEB_1 + 1, kind="invoice"),
        ]
        invoice = stripe_invoice(invoice_schema, lines={"data": lines})

        assert reported_payment(invoice).price_id == "price_monthly"

    def test_lines_without_a_price_give_none(self):
        assert reported_payment(stripe_invoice()).price_id is None

    def test_an_invoice_without_amounts_reads_as_zero(self):
        reported = reported_payment(
            build_invoice(status="open", amount_due=None, amount_paid=None)
        )

        assert reported.amount_cents == 0
        assert reported.currency == ""


@pytest.fixture
def send(post_webhook, stripe_event, django_capture_on_commit_callbacks):
    """Deliver one event, running what it defers until commit."""

    def _send(event_type, invoice, event_id=None):
        stripe_event(
            event=build_event(
                event_type, invoice, event_id=event_id or f"evt_{event_type}"
            )
        )
        with django_capture_on_commit_callbacks(execute=True):
            assert post_webhook().status_code == 200

    return _send


def payment():
    return Payment.objects.get()


def current(profile):
    return Profile.objects.get(pk=profile.pk).current_subscription


@pytest.mark.django_db
@pytest.mark.override_config(ENABLE_STRIPE_MEMBERSHIP_PAYMENTS=True)
class TestWebhooksRecordPayments:
    def test_an_issued_invoice_is_recorded_unpaid(
        self, send, subscribed_member, invoice_schema
    ):
        send("invoice.finalized", stripe_invoice(invoice_schema))

        recorded = payment()
        assert recorded.subscription == current(subscribed_member)
        assert recorded.state == Payment.State.UNPAID
        assert recorded.amount_cents == 5500
        assert recorded.period_start == when(JAN_1)
        assert recorded.period_end == when(FEB_1)
        assert recorded.due_date == when(JAN_15)

    def test_paying_it_marks_it_paid(self, send, subscribed_member, invoice_schema):
        send("invoice.finalized", stripe_invoice(invoice_schema))

        send("invoice.paid", paid(invoice_schema))

        recorded = payment()
        assert recorded.state == Payment.State.PAID
        assert recorded.paid_at == when(JAN_15)

    def test_a_payment_records_the_plan_it_was_asked_for_under(
        self, send, subscribed_member, invoice_schema
    ):
        plan = subscribed_member.membership_plan
        lines = {"data": [line(invoice_schema, plan.stripe_id)]}

        send("invoice.finalized", stripe_invoice(invoice_schema, lines=lines))

        assert payment().plan == plan

    def test_a_price_no_plan_holds_leaves_the_plan_empty(
        self, send, subscribed_member, invoice_schema
    ):
        lines = {"data": [line(invoice_schema, "price_unknown")]}

        send("invoice.finalized", stripe_invoice(invoice_schema, lines=lines))

        assert payment().plan is None

    def test_a_payment_is_recorded_without_the_invoice_being_issued_first(
        self, send, subscribed_member
    ):
        send("invoice.paid", paid())

        assert payment().state == Payment.State.PAID

    def test_a_payment_reported_twice_is_recorded_once(self, send, subscribed_member):
        send("invoice.paid", paid(), event_id="evt_1")
        version = payment().version

        send("invoice.paid", paid(), event_id="evt_2")

        assert Payment.objects.count() == 1
        assert payment().version == version

    def test_a_failed_payment_leaves_it_unpaid(self, send, subscribed_member):
        send("invoice.payment_failed", stripe_invoice())

        assert payment().state == Payment.State.UNPAID

    def test_an_event_arriving_late_cannot_unpay_a_payment(
        self, send, subscribed_member
    ):
        send("invoice.paid", paid())

        send("invoice.finalized", stripe_invoice())

        assert payment().state == Payment.State.PAID

    def test_a_locked_members_payment_is_recorded_and_held(
        self, send, subscribed_member
    ):
        Profile.objects.filter(pk=subscribed_member.pk).update(state_locked=True)

        send("invoice.paid", paid())

        assert payment().state == Payment.State.PAID
        assert current(subscribed_member).legacy_status == "pending"

    def test_making_an_unlocked_member_a_member_settles_the_held_payment(
        self, send, subscribed_member
    ):
        subscribed_member.set_state_locked(True)
        send("invoice.paid", paid())
        subscribed_member.set_state_locked(False)
        # Unlocking alone changes no status: an admin decides when they start.
        assert current(subscribed_member).legacy_status == "pending"

        subscribed_member.complete_signup(SignupTriggeredBy.ADMIN_OVERRIDE_ACTIVATE)

        stored = Profile.objects.get(pk=subscribed_member.pk)
        assert (stored.state, stored.subscription_status) == ("active", "active")
        assert stored.current_subscription.legacy_status == "active"

    def test_making_an_unpaid_signup_a_member_leaves_it_pending(
        self, send, subscribed_member
    ):
        send("invoice.finalized", stripe_invoice())

        subscribed_member.complete_signup(SignupTriggeredBy.ADMIN_OVERRIDE_ACTIVATE)

        stored = Profile.objects.get(pk=subscribed_member.pk)
        assert (stored.state, stored.subscription_status) == ("active", "pending")

    @pytest.mark.parametrize("finalized_first", [True, False])
    def test_a_payment_stays_with_the_subscription_it_was_raised_for(
        self, send, finalized_first
    ):
        """Paying it starts a new subscription in place of the cancelled one
        (D9), but the invoice is from before that."""
        profile = ProfileFactory(
            stripe_customer_id=CUSTOMER_ID,
            stripe_subscription_id=SUBSCRIPTION_ID,
            membership_plan=PaymentPlanFactory(),
        )
        cancelled = current(profile)

        if finalized_first:
            send("invoice.finalized", stripe_invoice())
        send("invoice.paid", paid())

        assert current(profile) != cancelled
        assert payment().subscription == cancelled
        assert payment().state == Payment.State.PAID

    @pytest.mark.parametrize(
        "raised, index", [(JAN_1, 0), (FEB_1, 1)], ids=["before", "after"]
    )
    def test_an_invoice_belongs_to_the_subscription_current_when_it_was_raised(
        self, send, subscribed_member, raised, index
    ):
        """Two rows share the Stripe subscription, as after a move to another
        tier (D17). The backfill picks the same one."""
        row = current(subscribed_member)
        earlier = Subscription.objects.create(
            payer=subscribed_member,
            state=Subscription.State.CANCELLED,
            legacy_status="inactive",
            external_ref=SUBSCRIPTION_ID,
            created=when(JAN_1 - 86400),
        )
        Subscription.objects.filter(pk=row.pk).update(created=when(JAN_15))

        send("invoice.voided", stripe_invoice(status="void", created=raised))

        assert payment().subscription == [earlier, row][index]
        assert payment().subscription == payments.subscription_for(
            subscribed_member, SUBSCRIPTION_ID, when(raised)
        )

    @pytest.mark.parametrize("schema", ["legacy", "basil"])
    def test_a_one_off_charge_doesnt_stretch_the_period(self, schema):
        fee = line(schema, "price_fee", JAN_15, JAN_15, kind="invoice")
        renewal = line(schema, "price_monthly", FEB_1, MAR_1)

        reported = reported_payment(paid(schema, lines={"data": [fee, renewal]}))

        assert reported.period_start == when(FEB_1)
        assert reported.period_end == when(MAR_1)

    def test_a_one_off_invoice_is_not_recorded(self, send, subscribed_member):
        send("invoice.finalized", stripe_invoice(subscription=None))

        assert not Payment.objects.exists()

    def test_an_invoice_for_an_unknown_subscription_is_ignored(
        self, send, subscribed_member
    ):
        send("invoice.finalized", stripe_invoice(subscription="sub_unknown"))

        assert not Payment.objects.exists()
        assert not ProcessedStripeEvent.objects.exists()


@pytest.mark.django_db
@pytest.mark.override_config(ENABLE_STRIPE_MEMBERSHIP_PAYMENTS=True)
class TestInvoicesOfEarlierSubscriptions:
    """An event naming one of the member's earlier subscriptions records the
    payment on it and changes nothing else."""

    @pytest.fixture
    def earlier(self, subscribed_member):
        return Subscription.objects.create(
            payer=subscribed_member,
            state=Subscription.State.CANCELLED,
            legacy_status="inactive",
            external_ref="sub_old",
        )

    def test_an_invoice_voided_after_its_subscription_ended(
        self, send, subscribed_member, earlier
    ):
        send("invoice.finalized", stripe_invoice(subscription="sub_old"))

        send("invoice.voided", stripe_invoice(subscription="sub_old", status="void"))

        recorded = payment()
        assert recorded.subscription == earlier
        assert recorded.state == Payment.State.VOID
        assert current(subscribed_member).external_ref == SUBSCRIPTION_ID
        assert current(subscribed_member).legacy_status == "pending"

    def test_a_failed_payment_emails_nobody(
        self, send, subscribed_member, earlier, outbox
    ):
        send("invoice.payment_failed", stripe_invoice(subscription="sub_old"))

        assert payment().subscription == earlier
        assert outbox == []

    def test_a_late_payment_is_recorded_and_an_admin_told(
        self, send, subscribed_member, earlier, outbox
    ):
        send("invoice.paid", paid(subscription="sub_old"))

        recorded = payment()
        assert recorded.subscription == earlier
        assert recorded.state == Payment.State.PAID
        assert "untracked payment" in outbox[0]["Subject"]
        assert current(subscribed_member).legacy_status == "pending"

    def test_a_payment_for_a_subscription_never_tracked_is_only_reported(
        self, send, subscribed_member, outbox
    ):
        send("invoice.paid", paid(subscription="sub_unknown"))

        assert not Payment.objects.exists()
        assert "untracked payment" in outbox[0]["Subject"]
