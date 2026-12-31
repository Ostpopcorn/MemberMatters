"""The checks on payments, run with the Subscription table: each payment on its
own, the status derived from them, and Stripe's latest invoices."""

import dataclasses
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

import pytest

from integrity.checks import SUBSCRIPTION_TABLE_CHECKS, run_checks
from integrity.data import LocalPayment, StripeInvoice
from integrity.models import IntegrityIssue, Severity, Source
from integrity.sources import SubscriptionSource
from integrity.store import record_results
from subscriptions.models import Payment, Subscription
from tests.factories import PaymentPlanFactory, ProfileFactory

from .test_checks import NOW, context, local, sub

JAN = datetime(2026, 1, 1, tzinfo=dt_timezone.utc)
FEB = datetime(2026, 2, 1, tzinfo=dt_timezone.utc)
MAR = datetime(2026, 3, 1, tzinfo=dt_timezone.utc)


def paid(pk=1, ref="in_1", start=JAN, end=FEB, **fields):
    values = dict(
        pk=pk,
        external_ref=ref,
        state="paid",
        amount_cents=5500,
        currency="sek",
        period_start=start,
        period_end=end,
        paid_at=start,
    )
    values.update(fields)
    return LocalPayment(**values)


def table_local(**overrides):
    """A member as the table source reads them: columns agreeing, and their
    first payment matching their first-subscribed date."""
    columns = local()
    values = dict(
        subscription_pk=7,
        subscription_state="active",
        live_subscriptions=1,
        mirror=columns,
        payments=(paid(),),
        first_subscribed=JAN,
        first_paid_at=JAN,
    )
    values.update(overrides)
    return dataclasses.replace(columns, **values)


def findings(*locals_, subs=None):
    results = run_checks(
        context(list(locals_), subs=subs),
        Source.SUBSCRIPTIONS,
        checks=SUBSCRIPTION_TABLE_CHECKS,
    )
    return {name: found for (_source, name), found in results.findings.items() if found}


def latest_invoice(status="open", **fields):
    values = dict(
        id="in_latest",
        status=status,
        billing_reason="subscription_cycle",
        paid_at=None,
        finalized_at=NOW - timedelta(days=3),
    )
    values.update(fields)
    return sub(latest_invoice=StripeInvoice(**values))


def test_a_member_whose_payments_agree_trips_nothing():
    assert findings(table_local()) == {}


class TestPayments:
    def test_paid_without_a_date(self):
        [finding] = findings(table_local(payments=(paid(paid_at=None),)))[
            "payment_without_paid_date"
        ]

        assert finding.severity == Severity.WARNING
        assert finding.payment_pk == 1
        assert finding.subject == "payment:1"
        assert finding.stripe_ref == "in_1"

    def test_a_payment_of_nothing(self):
        [finding] = findings(table_local(payments=(paid(amount_cents=0),)))[
            "payment_without_amount"
        ]

        assert finding.severity == Severity.WARNING

    def test_a_voided_payment_of_nothing_is_fine(self):
        voided = paid(pk=2, ref="in_2", state="void", amount_cents=0, paid_at=None)

        assert findings(table_local(payments=(paid(), voided))) == {}

    def test_two_payments_for_the_same_time(self):
        overlapping = paid(pk=2, ref="in_2", start=JAN + timedelta(days=10), end=MAR)

        [finding] = findings(table_local(payments=(paid(), overlapping)))[
            "overlapping_payments"
        ]

        assert finding.payment_pk == 2
        assert "in_1" in finding.mm and "in_2" in finding.mm

    def test_one_period_after_another_is_fine(self):
        following = paid(pk=2, ref="in_2", start=FEB, end=MAR)

        assert findings(table_local(payments=(paid(), following))) == {}


class TestDerivedStatus:
    @pytest.mark.parametrize(
        "status, billing_method, payments",
        [
            ("active", "card", ()),
            ("active", "invoice", (paid(),)),
            ("pending", "invoice", ()),
            ("pending", "invoice", (paid(state="unpaid", paid_at=None),)),
        ],
    )
    def test_agrees(self, status, billing_method, payments):
        member = table_local(
            status=status,
            billing_method=billing_method,
            payments=payments,
            mirror=local(status=status, billing_method=billing_method),
        )

        assert "derived_status_mismatch" not in findings(member)

    def test_an_invoice_member_without_payments_awaits_the_backfill(self):
        member = table_local(billing_method="invoice", payments=())

        [finding] = findings(member)["derived_status_mismatch"]

        assert finding.severity == Severity.CRITICAL
        assert finding.message == "Payments say pending, the status says active"
        assert "backfill_billing_history" in finding.action

    def test_pending_though_paid(self):
        member = table_local(
            status="pending", billing_method="invoice", mirror=local(status="pending")
        )

        [finding] = findings(member)["derived_status_mismatch"]

        assert finding.extra["derived"] == "active"
        assert finding.severity == Severity.CRITICAL
        assert "Make Member" in finding.action

    def test_a_payment_held_by_a_lock_is_expected(self):
        columns = local(status="pending", member_state="noob", state_locked=True)
        member = table_local(
            status="pending",
            billing_method="invoice",
            member_state="noob",
            state_locked=True,
            mirror=columns,
        )

        [finding] = findings(member)["derived_status_mismatch"]

        assert finding.severity == Severity.INFO
        assert finding.extra["derived"] == "active"

    def test_a_member_with_no_subscription_is_not_judged(self):
        member = table_local(
            subscription_state=None, subscription_pk=None, status="inactive"
        )

        assert "derived_status_mismatch" not in findings(member)


class TestFirstPayment:
    def test_a_day_apart_agrees(self):
        member = table_local(first_subscribed=JAN + timedelta(hours=20))

        assert "first_payment_mismatch" not in findings(member)

    def test_an_earlier_payment(self):
        member = table_local(first_subscribed=FEB, first_paid_at=JAN)

        [finding] = findings(member)["first_payment_mismatch"]

        assert finding.severity == Severity.INFO

    def test_no_first_subscribed_date(self):
        assert findings(table_local(first_subscribed=None))["first_payment_mismatch"]

    def test_without_payments_there_is_nothing_to_compare(self):
        member = table_local(first_subscribed=None, first_paid_at=None)

        assert "first_payment_mismatch" not in findings(member)


class TestLatestInvoice:
    def recorded(self, state):
        paid_at = FEB if state == "paid" else None
        return table_local(
            payments=(
                paid(),
                paid(
                    pk=2,
                    ref="in_latest",
                    state=state,
                    paid_at=paid_at,
                    start=FEB,
                    end=MAR,
                ),
            )
        )

    @pytest.mark.parametrize("status", ["open", "paid", "uncollectible"])
    def test_not_recorded(self, status):
        [finding] = findings(table_local(), subs=[latest_invoice(status)])[
            "invoice_not_recorded"
        ]

        assert finding.severity == Severity.WARNING
        assert finding.stripe_ref == "in_latest"
        assert finding.mm == "invoice in_latest not recorded"
        assert finding.stripe == f"invoice in_latest {status}"

    @pytest.mark.parametrize("status", ["void", "draft", None])
    def test_nothing_missing_to_record(self, status):
        assert findings(table_local(), subs=[latest_invoice(status)]) == {}

    @pytest.mark.parametrize(
        "status, state",
        [
            ("open", "unpaid"),
            ("uncollectible", "unpaid"),
            ("paid", "paid"),
            ("void", "void"),
        ],
    )
    def test_recorded_as_it_is_agrees(self, status, state):
        assert findings(self.recorded(state), subs=[latest_invoice(status)]) == {}

    @pytest.mark.parametrize(
        "status, state", [("open", "paid"), ("paid", "unpaid"), ("void", "unpaid")]
    )
    def test_recorded_as_something_else_disagrees(self, status, state):
        [finding] = findings(self.recorded(state), subs=[latest_invoice(status)])[
            "invoice_not_recorded"
        ]

        assert finding.payment_pk == 2
        assert finding.mm == f"invoice in_latest recorded as {state}"

    @pytest.mark.parametrize(
        "status, moment",
        [("open", "finalized_at"), ("paid", "paid_at"), ("void", "voided_at")],
    )
    def test_a_recent_change_waits_for_its_webhook(self, status, moment):
        recent = latest_invoice(status, **{moment: NOW - timedelta(minutes=5)})

        assert "invoice_not_recorded" not in findings(
            self.recorded("unpaid" if status != "open" else "paid"), subs=[recent]
        )


class TestNoPaidPayment:
    # A renewal being drawn up, which isn't recorded and so says nothing.
    DRAFT = [latest_invoice("draft")]

    def unpaid(self, **overrides):
        columns = {
            name: value
            for name, value in overrides.items()
            if name in ("status", "billing_method", "member_state")
        }
        values = dict(payments=(), first_paid_at=None, mirror=local(**columns))
        return table_local(**{**values, **overrides})

    @pytest.mark.parametrize("status", ["active", "cancelling"])
    def test_a_card_member_without_payments(self, status):
        member = self.unpaid(status=status, subscription_state=status)

        found = findings(member, subs=self.DRAFT)

        assert "derived_status_mismatch" not in found
        [finding] = found["no_paid_payment"]
        assert finding.severity == Severity.WARNING
        assert "backfill_billing_history" in finding.action

    def test_an_active_invoice_member_is_reported_once(self):
        found = findings(self.unpaid(billing_method="invoice"), subs=self.DRAFT)

        assert "derived_status_mismatch" in found
        assert "no_paid_payment" not in found

    @pytest.mark.parametrize("member_state, reported", [("active", 1), ("noob", 0)])
    def test_a_cancelling_invoice_member(self, member_state, reported):
        """One who never got in cancelled before paying, which is no mistake."""
        member = self.unpaid(
            status="cancelling",
            subscription_state="cancelling",
            billing_method="invoice",
            member_state=member_state,
        )

        assert (
            len(findings(member, subs=self.DRAFT).get("no_paid_payment", []))
            == reported
        )

    def test_a_pending_signup_has_nothing_to_show(self):
        member = self.unpaid(status="pending", billing_method="invoice")

        assert findings(member, subs=self.DRAFT) == {}

    def test_left_to_the_latest_invoice_when_that_is_missing(self):
        found = findings(self.unpaid(), subs=[latest_invoice("paid")])

        assert "invoice_not_recorded" in found
        assert "no_paid_payment" not in found


@pytest.mark.django_db
class TestSource:
    def member(self, **fields):
        return ProfileFactory(
            subscription_active=True,
            stripe_customer_id="cus_1",
            stripe_subscription_id="sub_1",
            membership_plan=PaymentPlanFactory(),
            **fields,
        )

    def pay(self, subscription, ref, paid_at=JAN, state=Payment.State.PAID):
        return Payment.objects.create(
            subscription=subscription,
            state=state,
            amount_cents=5500,
            currency="sek",
            external_ref=ref,
            paid_at=paid_at if state == Payment.State.PAID else None,
        )

    def test_reads_the_payments_for_the_current_stripe_subscription(self):
        member = self.member()
        current = member.current_subscription
        # A cancelled row for the same Stripe subscription, replaced by the
        # current one, and an earlier subscription of another.
        leftover = Subscription.objects.create(
            payer=member,
            state=Subscription.State.CANCELLED,
            legacy_status="inactive",
            external_ref="sub_1",
        )
        earlier = Subscription.objects.create(
            payer=member,
            state=Subscription.State.CANCELLED,
            legacy_status="inactive",
            external_ref="sub_0",
        )
        self.pay(current, "in_now", paid_at=FEB)
        self.pay(leftover, "in_before", paid_at=JAN)
        self.pay(earlier, "in_long_ago", paid_at=JAN - timedelta(days=365))

        [loaded] = SubscriptionSource().load([member.pk])

        assert {p.external_ref for p in loaded.payments} == {"in_now", "in_before"}
        assert loaded.paid
        assert loaded.first_paid_at == JAN - timedelta(days=365)

    def test_unpaid_payments_set_no_first_payment(self):
        member = self.member()
        self.pay(member.current_subscription, "in_open", state=Payment.State.UNPAID)

        [loaded] = SubscriptionSource().load([member.pk])

        assert not loaded.paid
        assert loaded.first_paid_at is None

    def test_an_issue_links_its_payment(self):
        member = self.member(subscription_first_created=JAN)
        payment = self.pay(member.current_subscription, "in_1", paid_at=None)
        locals_ = SubscriptionSource().load([member.pk])
        results = run_checks(
            context(locals_, subs=[]),
            Source.SUBSCRIPTIONS,
            checks=SUBSCRIPTION_TABLE_CHECKS,
        )

        record_results(results, now=NOW)

        issue = IntegrityIssue.objects.get(check_name="payment_without_paid_date")
        assert issue.payment == payment
        assert issue.subscription == member.current_subscription
