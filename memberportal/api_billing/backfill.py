"""Fills in from Stripe what MemberMatters didn't record before it kept payments.

For each Stripe subscription a member's Subscription row names, it reads the
subscription and every invoice of it. It records each invoice as a payment
(invoices.reported_payment, as the webhooks do), and the subscription's dates
where the row lacks them: when it started, when a cancelling one ends, and when
a cancelled one ended.

With `history`, it also lists each member's Stripe subscriptions and adds the
ended ones no row names, as cancelled rows with their payments. Live ones no
row names are left for the billing check, which reports them.

Every request goes through the integrity check's StripeReader, so it keeps to
BILLING_AUDIT_MAX_RPS and stops at its request budget. Stripe is read before
the member's Profile row is locked, so no lock is held across a request.

Safe to run again: a second run over the same Stripe data changes nothing. A
subscription Stripe no longer has is reported and left as it is. One that can't
be saved because the database is busy, as SQLite is while something else
writes, is tried again, then reported and skipped.
"""

import collections
import dataclasses
import time

import stripe
from django.db import OperationalError, connection, transaction

from api_admin_tools.models import PaymentPlan
from integrity.snapshot import describe_error
from integrity.stripe_reader import StripeBudgetExceeded
from membermatters.dates import from_unix
from profile.models import Profile
from subscriptions import payments, records
from subscriptions.models import Payment, Subscription

from .invoices import reported_payment


# What a read returns when Stripe answers that the object doesn't exist.
MISSING = object()

# How long to wait before each new try at saving to a busy database, in seconds.
SAVE_RETRY_DELAYS = (0.5, 2)


@dataclasses.dataclass
class BackfillResult:
    subscriptions: int = 0
    invoices: int = 0
    # Rows whose dates changed, payments created or changed, and ended
    # subscriptions added as history.
    dated: int = 0
    payments: int = 0
    added: int = 0
    # (profile id, Stripe subscription id) for each subscription Stripe no
    # longer has.
    missing: list = dataclasses.field(default_factory=list)
    # A sentence for each read that failed, or subscription skipped.
    errors: list = dataclasses.field(default_factory=list)
    # Why the run stopped before the end, if it did.
    stopped: str = ""


def _is_missing(error):
    return (
        isinstance(error, stripe.error.InvalidRequestError)
        and getattr(error, "code", None) == "resource_missing"
    )


def _customer(stripe_subscription):
    customer = stripe_subscription.get("customer")
    return customer.get("id") if isinstance(customer, dict) else customer


def _scheduled_end(stripe_subscription):
    """When Stripe will end a subscription set to cancel, if it says."""
    if stripe_subscription.get("cancel_at"):
        return from_unix(stripe_subscription["cancel_at"])
    if not stripe_subscription.get("cancel_at_period_end"):
        return None
    period_end = stripe_subscription.get("current_period_end")
    if period_end is None:
        # From API version 2025-03-31.basil, the period is on each item.
        items = (stripe_subscription.get("items") or {}).get("data") or []
        ends = [
            item["current_period_end"]
            for item in items
            if item.get("current_period_end")
        ]
        period_end = max(ends) if ends else None
    return from_unix(period_end)


def _started(stripe_subscription):
    return from_unix(
        stripe_subscription.get("start_date") or stripe_subscription.get("created")
    )


def _dates(row, stripe_subscription):
    """The dates Stripe gives a row that it lacks."""
    dates = {}
    if row.started_at is None and _started(stripe_subscription):
        dates["started_at"] = _started(stripe_subscription)
    if row.state == Subscription.State.CANCELLING:
        end = _scheduled_end(stripe_subscription)
        if end is not None:
            dates["cancel_at"] = end
    if (
        row.state == Subscription.State.CANCELLED
        and row.cancelled_at is None
        and stripe_subscription.get("ended_at")
    ):
        dates["cancelled_at"] = from_unix(stripe_subscription["ended_at"])
    return dates


def _plan(stripe_subscription):
    items = (stripe_subscription.get("items") or {}).get("data") or []
    for item in items:
        price = item.get("price")
        price_id = price.get("id") if isinstance(price, dict) else price
        plan = PaymentPlan.objects.filter(stripe_id=price_id).first()
        if plan is not None:
            return plan
    return None


class Backfill:
    def __init__(self, reader, history=False, dry_run=False):
        self.reader = reader
        self.history = history
        self.dry_run = dry_run
        self.result = BackfillResult()

    def run(self, profile_ids=None):
        """Backfill every member, or those in `profile_ids`."""
        rows = Subscription.objects.filter(provider=Subscription.Provider.STRIPE)
        rows = rows.exclude(external_ref__isnull=True).exclude(external_ref="")
        if profile_ids is not None:
            rows = rows.filter(payer_id__in=profile_ids)
        pairs = sorted(set(rows.values_list("payer_id", "external_ref")))

        try:
            for profile_id, subscription_id in pairs:
                self._tracked(profile_id, subscription_id)
            if self.history:
                payers = Profile.objects.exclude(stripe_customer_id__isnull=True)
                payers = payers.exclude(stripe_customer_id="")
                if profile_ids is not None:
                    payers = payers.filter(pk__in=profile_ids)
                for profile_id in payers.order_by("pk").values_list("pk", flat=True):
                    self._history(profile_id)
        except StripeBudgetExceeded as error:
            self.result.stopped = str(error)
        return self.result

    def _read(self, label, fetch):
        """Run one Stripe read. MISSING if Stripe doesn't have the object, and
        None, with the reason noted, if the read failed. The budget running
        out stops the run."""
        try:
            return fetch()
        except StripeBudgetExceeded:
            raise
        except stripe.error.StripeError as error:
            if _is_missing(error):
                return MISSING
            self.result.errors.append(f"Couldn't read {label}: {describe_error(error)}")
            return None

    def _read_all(self, label, method, **params):
        """Every object of a list endpoint, or None if the read failed."""
        listed = self._read(label, lambda: list(self.reader.list_all(method, **params)))
        if listed is MISSING:
            self.result.errors.append(f"Couldn't read {label}: Stripe has none")
            return None
        return listed

    def _invoices(self, subscription_id):
        return self._read_all(
            f"invoices of {subscription_id}",
            stripe.Invoice.list,
            subscription=subscription_id,
        )

    def _tracked(self, profile_id, subscription_id):
        stripe_subscription = self._read(
            subscription_id,
            lambda: self.reader.call(stripe.Subscription.retrieve, subscription_id),
        )
        if stripe_subscription is MISSING:
            self.result.missing.append((profile_id, subscription_id))
            return
        if stripe_subscription is None:
            return

        customer = Profile.objects.filter(pk=profile_id).values_list(
            "stripe_customer_id", flat=True
        )[0]
        if _customer(stripe_subscription) != customer:
            # The billing check reports this as a customer mismatch. Its
            # invoices are another customer's, so none is recorded here.
            self.result.errors.append(
                f"Skipped {subscription_id}: it belongs to another Stripe customer "
                f"than profile {profile_id}'s."
            )
            return

        invoices = self._invoices(subscription_id)
        if invoices is None:
            return
        self.result.subscriptions += 1
        self.result.invoices += len(invoices)

        def save(payer, counts):
            for row in Subscription.objects.filter(
                payer=payer, external_ref=subscription_id
            ):
                if records.set_dates(row, **_dates(row, stripe_subscription)):
                    counts["dated"] += 1
            self._record_invoices(payer, subscription_id, invoices, counts)

        self._save(profile_id, subscription_id, save)

    def _save(self, profile_id, subscription_id, save):
        """Run save(payer, counts) in one transaction, with the member's Profile
        row locked, and add what it counted to the result.

        A busy database gets another try, from the start. If it stays busy,
        the subscription is noted as an error and the run goes on.
        """
        for delay in (*SAVE_RETRY_DELAYS, None):
            counts = collections.Counter()
            try:
                with transaction.atomic():
                    payer = Profile.objects.select_for_update().get(pk=profile_id)
                    save(payer, counts)
                    if self.dry_run:
                        transaction.set_rollback(True)
            except OperationalError as error:
                if not connection.in_atomic_block:
                    # A lost connection is opened again by the next query.
                    connection.close_if_unusable_or_obsolete()
                if delay is None:
                    self.result.errors.append(
                        f"Couldn't save {subscription_id}: {error}. Run the "
                        "backfill again to fill it in."
                    )
                    return
                time.sleep(delay)
                continue
            for name, count in counts.items():
                setattr(self.result, name, getattr(self.result, name) + count)
            return

    def _history(self, profile_id):
        customer = Profile.objects.filter(pk=profile_id).values_list(
            "stripe_customer_id", flat=True
        )[0]
        listed = self._read_all(
            f"subscriptions of customer {customer}",
            stripe.Subscription.list,
            customer=customer,
            status="all",
        )
        if listed is None:
            return
        known = set(
            Subscription.objects.filter(payer_id=profile_id).values_list(
                "external_ref", flat=True
            )
        )

        for stripe_subscription in listed:
            subscription_id = stripe_subscription["id"]
            if (
                subscription_id in known
                or stripe_subscription.get("status") != "canceled"
            ):
                continue
            invoices = self._invoices(subscription_id)
            if invoices is None:
                continue
            self.result.subscriptions += 1
            self.result.invoices += len(invoices)

            self._save(
                profile_id,
                subscription_id,
                lambda payer, counts: self._add_ended(
                    payer, stripe_subscription, invoices, counts
                ),
            )

    def _add_ended(self, payer, stripe_subscription, invoices, counts):
        subscription_id = stripe_subscription["id"]
        # Recorded since the listing, by a run beside this one.
        if not payer.subscriptions.filter(external_ref=subscription_id).exists():
            records.add_ended(
                payer,
                external_ref=subscription_id,
                plan=_plan(stripe_subscription),
                billing_method=(
                    "invoice"
                    if stripe_subscription.get("collection_method") == "send_invoice"
                    else "card"
                ),
                started_at=_started(stripe_subscription),
                cancelled_at=from_unix(
                    stripe_subscription.get("ended_at")
                    or stripe_subscription.get("canceled_at")
                ),
            )
            counts["added"] += 1
        self._record_invoices(payer, subscription_id, invoices, counts)

    def _record_invoices(self, payer, subscription_id, invoices, counts):
        for invoice in invoices:
            reported = reported_payment(invoice)
            if reported is None:
                continue
            row = payments.subscription_for(payer, subscription_id, reported.created)
            before = (
                Payment.objects.filter(
                    provider=Payment.Provider.STRIPE,
                    external_ref=reported.external_ref,
                )
                .values_list("version", flat=True)
                .first()
            )
            if payments.record(row, reported).version != before:
                counts["payments"] += 1
