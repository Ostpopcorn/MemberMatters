"""manage.py backfill_billing_history: payments and subscription dates read from
Stripe, against a fake Stripe at the SDK's class methods."""

from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from io import StringIO

import pytest
import stripe
from django.core.management import CommandError, call_command
from django.db import OperationalError

from api_admin_tools.models import PaymentPlan
from api_billing.backfill import Backfill
from integrity.stripe_reader import StripeReader
from profile.models import Profile
from subscriptions import payments
from subscriptions.models import Payment, Subscription
from tests.factories import PaymentPlanFactory, ProfileFactory

pytestmark = pytest.mark.django_db

CUSTOMER = "cus_1"
JAN_1 = 1767225600  # 2026-01-01 00:00 UTC
FEB_1 = 1769904000  # 2026-02-01 00:00 UTC
MAR_1 = 1772323200  # 2026-03-01 00:00 UTC
STARTED = 1735689600  # 2025-01-01 00:00 UTC


def when(timestamp):
    return datetime.fromtimestamp(timestamp, tz=dt_timezone.utc)


def _missing(object_id):
    return stripe.error.InvalidRequestError(
        f"No such subscription: '{object_id}'", "id", code="resource_missing"
    )


class FakeStripe:
    def __init__(self):
        self.subscriptions = {}
        self.invoices = {}
        self.errors = {}
        self.calls = []

    def add(self, subscription_id, customer=CUSTOMER, **fields):
        self.subscriptions[subscription_id] = {
            "id": subscription_id,
            "customer": customer,
            "status": "active",
            "start_date": STARTED,
            "created": STARTED,
            "collection_method": "charge_automatically",
            "cancel_at": None,
            "cancel_at_period_end": False,
            "ended_at": None,
            "items": {"data": [{"price": {"id": "price_monthly"}}]},
            **fields,
        }
        self.invoices.setdefault(subscription_id, [])

    def invoice(
        self,
        subscription_id,
        invoice_id,
        status="paid",
        created=JAN_1,
        price="price_monthly",
    ):
        self.invoices.setdefault(subscription_id, []).append(
            {
                "id": invoice_id,
                "status": status,
                "amount_due": 5500,
                "amount_paid": 5500 if status == "paid" else 0,
                "currency": "sek",
                "created": created,
                "status_transitions": {
                    "paid_at": created if status == "paid" else None
                },
                "lines": {
                    "data": [
                        {
                            "type": "subscription",
                            "price": {"id": price},
                            "period": {"start": created, "end": created + 31 * 86400},
                        }
                    ]
                },
            }
        )

    def _call(self, name, key):
        self.calls.append((name, key))
        error = self.errors.get((name, key)) or self.errors.get(name)
        if error is not None:
            raise error

    def subscription_retrieve(self, subscription_id, **params):
        self._call("Subscription.retrieve", subscription_id)
        if subscription_id not in self.subscriptions:
            raise _missing(subscription_id)
        return self.subscriptions[subscription_id]

    def invoice_list(self, subscription=None, **params):
        self._call("Invoice.list", subscription)
        return {"data": list(self.invoices.get(subscription, [])), "has_more": False}

    def subscription_list(self, customer=None, status=None, **params):
        self._call("Subscription.list", customer)
        data = [s for s in self.subscriptions.values() if s["customer"] == customer]
        return {"data": data, "has_more": False}


@pytest.fixture
def fake_stripe(monkeypatch):
    fake = FakeStripe()
    monkeypatch.setattr(stripe.Subscription, "retrieve", fake.subscription_retrieve)
    monkeypatch.setattr(stripe.Subscription, "list", fake.subscription_list)
    monkeypatch.setattr(stripe.Invoice, "list", fake.invoice_list)
    return fake


def reader(max_requests=1000):
    return StripeReader(rate=1000, max_requests=max_requests, sleep=lambda _: None)


def backfill(history=False, dry_run=False, profile_ids=None, max_requests=1000):
    return Backfill(reader(max_requests), history=history, dry_run=dry_run).run(
        profile_ids
    )


def subscriber(subscription_id="sub_1", status="active", **fields):
    fields.setdefault("stripe_customer_id", CUSTOMER)
    if "membership_plan" not in fields:
        fields["membership_plan"] = PaymentPlan.objects.filter(
            stripe_id="price_monthly"
        ).first() or PaymentPlanFactory(stripe_id="price_monthly")
    return ProfileFactory(
        subscription_status=status, stripe_subscription_id=subscription_id, **fields
    )


def current(profile):
    return Profile.objects.get(pk=profile.pk).current_subscription


class TestTrackedSubscriptions:
    def test_records_every_invoice_and_the_start(self, fake_stripe):
        member = subscriber()
        fake_stripe.add("sub_1")
        fake_stripe.invoice("sub_1", "in_1", "paid", JAN_1)
        fake_stripe.invoice("sub_1", "in_2", "open", FEB_1)

        result = backfill()

        row = current(member)
        assert row.started_at == when(STARTED)
        recorded = {p.external_ref: p for p in row.payments.all()}
        assert recorded["in_1"].state == Payment.State.PAID
        assert recorded["in_1"].paid_at == when(JAN_1)
        assert recorded["in_2"].state == Payment.State.UNPAID
        assert {p.plan for p in recorded.values()} == {member.membership_plan}
        assert (result.subscriptions, result.invoices) == (1, 2)
        assert (result.payments, result.dated) == (2, 1)

    def test_a_second_run_changes_nothing(self, fake_stripe):
        member = subscriber()
        fake_stripe.add("sub_1")
        fake_stripe.invoice("sub_1", "in_1")
        backfill()
        versions = (
            current(member).version,
            list(Payment.objects.values_list("version", flat=True)),
        )

        result = backfill()

        assert (result.payments, result.dated) == (0, 0)
        assert versions == (
            current(member).version,
            list(Payment.objects.values_list("version", flat=True)),
        )

    def test_drafts_are_not_recorded(self, fake_stripe):
        subscriber()
        fake_stripe.add("sub_1")
        fake_stripe.invoice("sub_1", "in_draft", "draft")

        backfill()

        assert not Payment.objects.exists()

    def test_leaves_the_billing_columns_alone(self, fake_stripe):
        member = subscriber(status="pending", billing_method="invoice")
        fake_stripe.add("sub_1", collection_method="send_invoice")
        fake_stripe.invoice("sub_1", "in_1", "paid")

        backfill()

        assert Profile.objects.get(pk=member.pk).subscription_status == "pending"

    def test_a_cancelling_subscription_gets_its_end(self, fake_stripe):
        member = subscriber(status="cancelling")
        fake_stripe.add("sub_1", cancel_at_period_end=True, current_period_end=MAR_1)

        backfill()

        assert current(member).cancel_at == when(MAR_1)

    def test_the_end_is_read_from_the_items_on_newer_api_versions(self, fake_stripe):
        member = subscriber(status="cancelling")
        fake_stripe.add(
            "sub_1",
            cancel_at_period_end=True,
            items={"data": [{"price": {"id": "p"}, "current_period_end": MAR_1}]},
        )

        backfill()

        assert current(member).cancel_at == when(MAR_1)

    def test_an_active_subscription_gets_no_end(self, fake_stripe):
        member = subscriber()
        fake_stripe.add("sub_1", cancel_at_period_end=True, current_period_end=MAR_1)

        backfill()

        assert current(member).cancel_at is None

    def test_a_cancelled_leftover_gets_when_it_ended(self, fake_stripe):
        member = subscriber(status="inactive")
        fake_stripe.add("sub_1", status="canceled", ended_at=FEB_1)

        backfill()

        assert current(member).cancelled_at == when(FEB_1)

    def test_payments_go_to_the_row_current_when_they_were_raised(self, fake_stripe):
        # A cancelled leftover replaced by a new row for the same Stripe
        # subscription: earlier invoices stay with the leftover.
        member = subscriber(status="inactive")
        leftover = current(member)
        Subscription.objects.filter(pk=leftover.pk).update(created=when(STARTED))
        replacement = Subscription.objects.create(
            payer=member,
            state=Subscription.State.ACTIVE,
            legacy_status="active",
            external_ref="sub_1",
        )
        Subscription.objects.filter(pk=replacement.pk).update(created=when(FEB_1))
        fake_stripe.add("sub_1")
        fake_stripe.invoice("sub_1", "in_old", created=JAN_1)
        fake_stripe.invoice("sub_1", "in_new", created=MAR_1)

        backfill()

        assert Payment.objects.get(external_ref="in_old").subscription == leftover
        assert Payment.objects.get(external_ref="in_new").subscription == replacement

    def test_a_subscription_stripe_no_longer_has_is_reported(self, fake_stripe):
        member = subscriber(subscription_id="sub_gone")

        result = backfill()

        assert result.missing == [(member.pk, "sub_gone")]
        assert current(member).started_at is None

    def test_another_customers_subscription_is_skipped(self, fake_stripe):
        member = subscriber()
        fake_stripe.add("sub_1", customer="cus_other")
        fake_stripe.invoice("sub_1", "in_1")

        result = backfill()

        assert not Payment.objects.exists()
        assert current(member).started_at is None
        assert "another Stripe customer" in result.errors[0]

    def test_a_failed_read_skips_only_that_subscription(self, fake_stripe):
        subscriber()
        other = subscriber(subscription_id="sub_2", stripe_customer_id="cus_2")
        fake_stripe.add("sub_1")
        fake_stripe.add("sub_2", customer="cus_2")
        fake_stripe.invoice("sub_2", "in_2")
        fake_stripe.errors[("Invoice.list", "sub_1")] = stripe.error.APIError("boom")

        result = backfill()

        assert Payment.objects.get().subscription == current(other)
        assert "invoices of sub_1" in result.errors[0]

    def test_the_request_budget_stops_the_run(self, fake_stripe):
        subscriber()
        fake_stripe.add("sub_1")

        result = backfill(max_requests=1)

        assert "stopped after 1 Stripe requests" in result.stopped

    def test_a_dry_run_counts_and_changes_nothing(self, fake_stripe):
        member = subscriber()
        fake_stripe.add("sub_1")
        fake_stripe.invoice("sub_1", "in_1")

        result = backfill(dry_run=True)

        assert (result.payments, result.dated) == (1, 1)
        assert not Payment.objects.exists()
        assert current(member).started_at is None

    def test_only_the_members_given(self, fake_stripe):
        subscriber()
        other = subscriber(subscription_id="sub_2", stripe_customer_id="cus_2")
        fake_stripe.add("sub_1")
        fake_stripe.add("sub_2", customer="cus_2")

        backfill(profile_ids=[other.pk])

        assert [key for _, key in fake_stripe.calls] == ["sub_2", "sub_2"]


class TestHistory:
    def test_adds_ended_subscriptions_nothing_tracks(self, fake_stripe):
        member = subscriber()
        fake_stripe.add("sub_1")
        fake_stripe.add(
            "sub_old",
            status="canceled",
            ended_at=JAN_1,
            collection_method="send_invoice",
        )
        fake_stripe.invoice("sub_old", "in_old", "paid", STARTED)

        result = backfill(history=True)

        ended = member.subscriptions.get(external_ref="sub_old")
        assert ended.state == Subscription.State.CANCELLED
        assert ended.started_at == when(STARTED)
        assert ended.cancelled_at == when(JAN_1)
        assert ended.billing_method == "invoice"
        assert ended.plan.stripe_id == "price_monthly"
        assert ended.payments.get().external_ref == "in_old"
        assert current(member).external_ref == "sub_1"
        assert result.added == 1

    def test_leaves_live_ones_to_the_billing_check(self, fake_stripe):
        member = subscriber()
        fake_stripe.add("sub_1")
        fake_stripe.add("sub_untracked")

        backfill(history=True)

        assert not member.subscriptions.filter(external_ref="sub_untracked").exists()

    def test_a_second_run_adds_nothing(self, fake_stripe):
        member = subscriber()
        fake_stripe.add("sub_1")
        fake_stripe.add("sub_old", status="canceled", ended_at=JAN_1)
        backfill(history=True)

        result = backfill(history=True)

        assert result.added == 0
        assert member.subscriptions.filter(external_ref="sub_old").count() == 1

    def test_without_history_nothing_is_added(self, fake_stripe):
        member = subscriber()
        fake_stripe.add("sub_1")
        fake_stripe.add("sub_old", status="canceled", ended_at=JAN_1)

        backfill()

        assert not member.subscriptions.filter(external_ref="sub_old").exists()


class TestABusyDatabase:
    """SQLite answers "database is locked" while something else writes."""

    @pytest.fixture
    def busy(self, monkeypatch):
        """Fail the first `times` saves of an invoice, after a write."""
        delays = []
        monkeypatch.setattr("api_billing.backfill.time.sleep", delays.append)
        record = payments.record

        def _busy(invoice_id, times):
            left = [times]

            def fail(row, reported):
                payment = record(row, reported)
                if reported.external_ref == invoice_id and left[0]:
                    left[0] -= 1
                    raise OperationalError("database is locked")
                return payment

            monkeypatch.setattr(payments, "record", fail)
            return delays

        return _busy

    def two_members(self, fake_stripe):
        for number in (1, 2):
            subscriber(
                subscription_id=f"sub_{number}", stripe_customer_id=f"cus_{number}"
            )
            fake_stripe.add(f"sub_{number}", customer=f"cus_{number}")
            fake_stripe.invoice(f"sub_{number}", f"in_{number}")

    def test_a_save_is_tried_again_and_counted_once(self, fake_stripe, busy):
        self.two_members(fake_stripe)
        delays = busy("in_1", times=2)

        result = backfill()

        assert len(delays) == 2
        assert result.errors == []
        assert (result.payments, result.dated) == (2, 2)
        assert Payment.objects.count() == 2

    def test_one_that_stays_busy_is_reported_and_the_run_goes_on(
        self, fake_stripe, busy
    ):
        self.two_members(fake_stripe)
        busy("in_1", times=99)

        result = backfill()

        [error] = result.errors
        assert "sub_1" in error and "database is locked" in error
        assert Payment.objects.get().external_ref == "in_2"
        assert (result.payments, result.dated) == (1, 1)

    def test_an_ended_subscription_is_added_whole_or_not_at_all(
        self, fake_stripe, busy
    ):
        ProfileFactory(stripe_customer_id=CUSTOMER)
        fake_stripe.add("sub_old", status="canceled", ended_at=FEB_1)
        fake_stripe.invoice("sub_old", "in_old")
        busy("in_old", times=99)

        result = backfill(history=True)

        assert result.added == 0
        assert not Subscription.objects.exists()


class TestCommand:
    @pytest.mark.override_config(ENABLE_STRIPE=True, STRIPE_SECRET_KEY="sk_test")
    def test_reports_what_it_did(self, fake_stripe):
        subscriber()
        fake_stripe.add("sub_1")
        fake_stripe.invoice("sub_1", "in_1")
        out = StringIO()

        call_command("backfill_billing_history", stdout=out)

        assert "Read 1 Stripe subscriptions and 1 invoices" in out.getvalue()
        assert "Recorded 1 payments and set dates on 1 subscriptions." in out.getvalue()
        assert Payment.objects.count() == 1

    @pytest.mark.override_config(ENABLE_STRIPE=True, STRIPE_SECRET_KEY="sk_test")
    def test_one_member_by_user_id(self, fake_stripe):
        subscriber()
        other = subscriber(subscription_id="sub_2", stripe_customer_id="cus_2")
        fake_stripe.add("sub_2", customer="cus_2")
        fake_stripe.invoice("sub_2", "in_2")

        call_command(
            "backfill_billing_history",
            "--member",
            str(other.user_id),
            stdout=StringIO(),
        )

        assert Payment.objects.get().subscription == current(other)

    @pytest.mark.override_config(ENABLE_STRIPE=True, STRIPE_SECRET_KEY="sk_test")
    def test_a_dry_run_says_so(self, fake_stripe):
        subscriber()
        fake_stripe.add("sub_1")
        fake_stripe.invoice("sub_1", "in_1")
        out = StringIO()

        call_command("backfill_billing_history", "--dry-run", stdout=out)

        assert "Would record 1 payments" in out.getvalue()
        assert not Payment.objects.exists()

    @pytest.mark.override_config(ENABLE_STRIPE=False)
    def test_needs_stripe(self):
        with pytest.raises(CommandError):
            call_command("backfill_billing_history", stdout=StringIO())
