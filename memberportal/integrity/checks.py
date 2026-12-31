"""The checks: pure functions from a CheckContext to Findings.

Each check compares one thing MemberMatters records with what Stripe says.
None of them reads the database or calls Stripe; the runner gathers both
sides first. Adding a check is one function and one line in CHECKS.

A check reports drift and suggests a fix. It never repairs anything: an
automatic repair would hide the bug that caused the drift.
"""

import dataclasses
from collections import defaultdict
from datetime import timedelta
from typing import Callable

from django.utils import timezone

from api_billing.invoices import STATE_FOR_STATUS
from subscriptions.models import Payment, Subscription
from subscriptions.payments import derived_status

from .models import Severity, Source
from .data import (
    EVENTS,
    PRICES,
    SUBSCRIPTIONS,
    WEBHOOK_ENDPOINTS,
    Finding,
    SkippedPart,
)

# Subscription statuses after which Stripe never bills again.
ENDED = ("canceled", "incomplete_expired")

# Local statuses under which a member has, or is getting, a subscription.
HAS_SUBSCRIPTION = ("active", "cancelling", "pending")

RESEND_HINT = (
    "Resend the event from the Stripe dashboard under Developers → Events, "
    "if it is less than 30 days old."
)


def _day(moment):
    if moment is None:
        return "an unknown date"
    return timezone.localtime(moment).strftime("%d %b %Y").lstrip("0")


def _money(cents, currency):
    return f"{cents / 100:.2f} {(currency or '').upper()}".strip()


def _status_text(local):
    if local.status == "pending":
        return "pending (waiting for the first payment)"
    return local.status


def _plan_names(ctx):
    return {plan.stripe_id: plan.name for plan in ctx.plans if plan.stripe_id}


def _tracked(ctx):
    """Each member tracking a subscription, with Stripe's copy of it (None if
    Stripe answered 404). Members whose subscription changed too recently to
    judge are left out."""
    for local in ctx.local:
        if not local.subscription_id:
            continue
        if ctx.is_deferred(local.profile_id, local.subscription_id):
            continue
        yield local, ctx.snapshot.subscriptions.get(local.subscription_id)


def _finding(check, local, severity, message, **kwargs):
    """A finding about one member, keyed by that member."""
    kwargs.setdefault("stripe_ref", local.subscription_id or "")
    return Finding(
        check=check,
        severity=severity,
        subject=f"profile:{local.profile_id}",
        message=message,
        profile_id=local.profile_id,
        **kwargs,
    )


def shared_subscription_id(ctx):
    by_subscription = defaultdict(list)
    for local in ctx.local:
        if local.subscription_id:
            by_subscription[local.subscription_id].append(local)

    for subscription_id, members in by_subscription.items():
        if len(members) < 2:
            continue
        names = ", ".join(sorted(member.name for member in members))
        for local in members:
            yield Finding(
                check="shared_subscription_id",
                severity=Severity.CRITICAL,
                subject=f"{subscription_id}:{local.profile_id}",
                message="Subscription shared with another member",
                profile_id=local.profile_id,
                stripe_ref=subscription_id,
                mm=f"{len(members)} members track {subscription_id}: {names}",
                cause="The subscription ID was copied to another member by hand.",
                action=(
                    "Find whose subscription it is in Stripe, and clear the ID on "
                    "the other members in the Django admin."
                ),
            )


def status_without_subscription(ctx):
    for local in ctx.local:
        if local.subscription_id or local.status not in HAS_SUBSCRIPTION:
            continue
        if ctx.is_deferred(local.profile_id):
            continue
        yield _finding(
            "status_without_subscription",
            local,
            Severity.WARNING,
            f"Subscription is {local.status} with no subscription ID",
            mm=f"{_status_text(local)}, no subscription ID",
            cause=(
                "The subscription ID was cleared without resetting the status, "
                "by hand or by an interrupted signup."
            ),
            action=(
                "Look the member up in Stripe. If they have no subscription, set "
                "their subscription status to inactive in the Django admin."
            ),
        )


def subscription_missing(ctx):
    for local, subscription in _tracked(ctx):
        if local.subscription_id not in ctx.snapshot.missing_subscriptions:
            continue
        yield _finding(
            "subscription_missing",
            local,
            (
                Severity.CRITICAL
                if local.status in HAS_SUBSCRIPTION
                else Severity.WARNING
            ),
            "Subscription not found in Stripe",
            mm=f"{_status_text(local)}, tracks {local.subscription_id}",
            stripe="No such subscription",
            cause=(
                "The ID belongs to another Stripe account or mode (test or live), "
                "or was edited by hand."
            ),
            action=(
                "Look the member up in Stripe, then correct or clear the "
                "subscription ID in the Django admin."
            ),
        )


def customer_mismatch(ctx):
    for local, subscription in _tracked(ctx):
        if subscription is None or subscription.customer == (local.customer_id or None):
            continue
        yield _finding(
            "customer_mismatch",
            local,
            Severity.CRITICAL,
            "Subscription belongs to another Stripe customer",
            mm=f"customer {local.customer_id or '(none)'}",
            stripe=f"{subscription.id} belongs to {subscription.customer}",
            cause=(
                "Webhooks are matched to members by customer, so the events for "
                "this subscription go to someone else or nowhere."
            ),
            action=(
                "Check in Stripe which customer is right, and correct the member's "
                "customer or subscription ID in the Django admin."
            ),
        )


def ended_in_stripe(ctx):
    for local, subscription in _tracked(ctx):
        if subscription is None or subscription.status not in ENDED:
            continue
        if local.status not in HAS_SUBSCRIPTION:
            continue
        ended = subscription.ended_at or subscription.canceled_at
        yield _finding(
            "ended_in_stripe",
            local,
            Severity.CRITICAL,
            f"Cancelled in Stripe, still {local.status} here",
            mm=_status_text(local),
            stripe=f"{subscription.status} on {_day(ended)}",
            cause="The customer.subscription.deleted webhook was missed or failed.",
            action=(
                f"{RESEND_HINT} Otherwise cancel the membership immediately on the "
                "member's Billing tab."
            ),
        )


def cancel_not_scheduled(ctx):
    for local, subscription in _tracked(ctx):
        if subscription is None or local.status != "cancelling":
            continue
        if subscription.status in ENDED or subscription.cancel_scheduled:
            continue
        yield _finding(
            "cancel_not_scheduled",
            local,
            Severity.CRITICAL,
            "Cancelling here, but Stripe will renew it",
            mm="cancelling",
            stripe=f"{subscription.status}, renews automatically",
            cause=(
                "The cancellation was undone in Stripe, or never reached it. The "
                "member expects no more charges."
            ),
            action=(
                "Schedule the cancellation at period end in Stripe. If the member "
                "changed their mind, they can resume the membership instead."
            ),
        )


def paid_but_pending(ctx):
    for local, subscription in _tracked(ctx):
        if subscription is None or local.status != "pending":
            continue
        invoice = subscription.latest_invoice
        if invoice is None or invoice.status != "paid":
            continue
        # As the invoice.paid webhook decides: a lock only holds the payment
        # of a member who isn't active yet.
        if local.state_locked and local.member_state != "active":
            severity = Severity.INFO
            cause = (
                "The member is locked, so the payment is held until an admin "
                "unlocks them."
            )
            action = "Unlock the member on their Profile tab when they should start."
        else:
            severity = Severity.CRITICAL
            cause = (
                "The invoice.paid webhook was missed or failed, or it arrived "
                "while the member was locked."
            )
            action = (
                "If the member was locked, use Make Member on their Profile tab "
                f"when they should start. Otherwise: {RESEND_HINT}"
            )
        yield _finding(
            "paid_but_pending",
            local,
            severity,
            "Paid in Stripe, still pending here",
            mm=_status_text(local),
            stripe=f"invoice {invoice.id} paid on {_day(invoice.paid_at)}",
            cause=cause,
            action=action,
        )


def cancel_not_shown(ctx):
    for local, subscription in _tracked(ctx):
        if subscription is None or local.status != "active":
            continue
        if subscription.status in ENDED or not subscription.cancel_scheduled:
            continue
        if subscription.cancel_at is not None:
            stripe_says = f"cancels on {_day(subscription.cancel_at)}"
        else:
            stripe_says = "cancels at the end of the period"
        yield _finding(
            "cancel_not_shown",
            local,
            Severity.WARNING,
            "Cancellation scheduled in Stripe, not shown here",
            mm="active",
            stripe=stripe_says,
            cause=(
                "The cancellation was made in the Stripe dashboard, which "
                "MemberMatters doesn't hear about until the subscription ends."
            ),
            action=(
                "Nothing breaks: the membership ends when the subscription does. "
                "Undo the cancellation in Stripe if it was a mistake."
            ),
        )


def unpaid_but_active(ctx):
    for local, subscription in _tracked(ctx):
        if subscription is None or subscription.status != "unpaid":
            continue
        if local.status not in ("active", "cancelling"):
            continue
        yield _finding(
            "unpaid_but_active",
            local,
            Severity.WARNING,
            f"Unpaid in Stripe, still {local.status} here",
            mm=local.status,
            stripe="unpaid: every payment retry failed",
            cause=(
                "Stripe kept the subscription as unpaid instead of cancelling it, "
                "so no webhook ends the membership."
            ),
            action=(
                "Cancel the membership on the member's Billing tab, and check what "
                "Stripe does after the last retry under Billing → Revenue recovery."
            ),
        )


def paused_or_incomplete(ctx):
    for local, subscription in _tracked(ctx):
        if subscription is None:
            continue
        if subscription.status not in ("paused", "incomplete"):
            continue
        if local.status not in HAS_SUBSCRIPTION:
            continue
        if subscription.status == "paused":
            cause = (
                "The subscription was paused in Stripe, so the member isn't "
                "billed but keeps their membership here."
            )
            action = "Resume the subscription in Stripe, or cancel the membership."
        else:
            cause = (
                "The first payment needs action from the member, such as "
                "confirming their card."
            )
            action = (
                "Ask the member to finish the payment, or cancel the subscription "
                "in Stripe."
            )
        yield _finding(
            "paused_or_incomplete",
            local,
            Severity.WARNING,
            f"Subscription is {subscription.status} in Stripe",
            mm=_status_text(local),
            stripe=subscription.status,
            cause=cause,
            action=action,
        )


def past_due(ctx):
    for local, subscription in _tracked(ctx):
        if subscription is None or subscription.status != "past_due":
            continue
        if local.status not in ("active", "cancelling"):
            continue
        yield _finding(
            "past_due",
            local,
            Severity.INFO,
            "Payment failed, Stripe is retrying",
            mm=local.status,
            stripe="past_due",
            cause=(
                "The latest payment failed or is overdue. Stripe retries it and "
                "cancels the subscription if every retry fails."
            ),
            action="Nothing to do unless the member asks for help.",
        )


def plan_mismatch(ctx):
    names = _plan_names(ctx)
    for local, subscription in _tracked(ctx):
        if subscription is None or subscription.status in ENDED:
            continue
        if not local.price_id or not subscription.price_ids:
            continue
        if local.price_id in subscription.price_ids:
            continue
        stripe_plans = ", ".join(
            names.get(price_id, price_id) for price_id in subscription.price_ids
        )
        yield _finding(
            "plan_mismatch",
            local,
            Severity.WARNING,
            "Plan differs from Stripe",
            mm=names.get(local.price_id, local.price_id),
            stripe=stripe_plans,
            cause="The subscription's price was changed in the Stripe dashboard.",
            action=(
                "Change the price back in Stripe, or set the member's plan here to "
                "what they pay, in the Django admin."
            ),
        )


def billing_method_mismatch(ctx):
    for local, subscription in _tracked(ctx):
        if subscription is None or subscription.status in ENDED:
            continue
        expected = (
            "send_invoice"
            if local.billing_method == "invoice"
            else "charge_automatically"
        )
        if not subscription.collection_method:
            continue
        if subscription.collection_method == expected:
            continue
        yield _finding(
            "billing_method_mismatch",
            local,
            Severity.WARNING,
            "Billing method differs from Stripe",
            mm=f"pays by {local.billing_method}",
            stripe=f"collection method {subscription.collection_method}",
            cause="The collection method was changed in the Stripe dashboard.",
            action=(
                "Change it back in Stripe, or update the member's billing method in "
                "the Django admin. It decides which reminders the member gets and "
                "whether their invoices show under Pending Invoices."
            ),
        )


def inactive_but_billed(ctx):
    for local, subscription in _tracked(ctx):
        if subscription is None or subscription.status != "active":
            continue
        if local.member_state != "inactive":
            continue
        if local.status not in ("active", "cancelling"):
            continue
        yield _finding(
            "inactive_but_billed",
            local,
            Severity.WARNING,
            "Inactive member is still billed",
            mm=f"member inactive, subscription {local.status}",
            stripe="active",
            cause="The member was deactivated without cancelling their subscription.",
            action=(
                "Cancel the membership on the member's Billing tab if they shouldn't "
                "be charged."
            ),
        )


def _untracked_live_subscriptions(ctx):
    """Live membership subscriptions in Stripe that no member tracks.

    An incomplete subscription is left out: it charges nothing and Stripe
    expires it within a day, and a signup whose first payment needed
    authentication leaves exactly that behind.
    """
    membership_prices = {plan.stripe_id for plan in ctx.plans if plan.stripe_id}
    tracked = {local.subscription_id for local in ctx.local if local.subscription_id}

    for subscription in ctx.snapshot.subscriptions.values():
        if subscription.id in tracked:
            continue
        if subscription.status in ENDED or subscription.status == "incomplete":
            continue
        if not membership_prices & set(subscription.price_ids):
            continue
        if ctx.is_deferred(ref=subscription.id):
            continue
        yield subscription


def untracked_subscription(ctx):
    by_customer = {local.customer_id: local for local in ctx.local if local.customer_id}
    for subscription in _untracked_live_subscriptions(ctx):
        local = by_customer.get(subscription.customer)
        if local is None or ctx.is_deferred(local.profile_id):
            continue

        tracked = ctx.snapshot.subscriptions.get(local.subscription_id or "")
        if tracked is not None and tracked.status not in ENDED:
            message = "Second live subscription in Stripe"
            cause = (
                "Two signups raced, or a subscription was created in the Stripe "
                "dashboard. The member may be charged twice."
            )
        else:
            message = "Billed in Stripe, no subscription here"
            cause = (
                "A subscription was created in the Stripe dashboard, or the signup "
                "failed after Stripe created it. The member is charged but "
                "MemberMatters doesn't know."
            )
        yield Finding(
            check="untracked_subscription",
            severity=Severity.CRITICAL,
            subject=subscription.id,
            message=message,
            profile_id=local.profile_id,
            stripe_ref=subscription.id,
            mm=(
                f"{_status_text(local)}, tracks {local.subscription_id}"
                if local.subscription_id
                else _status_text(local)
            ),
            stripe=f"{subscription.id} is {subscription.status}",
            cause=cause,
            action=(
                "Cancel the extra subscription in Stripe and refund if needed, or "
                "ask a developer to link it to the member."
            ),
        )


def orphan_subscription(ctx):
    customers = {local.customer_id for local in ctx.local if local.customer_id}
    for subscription in _untracked_live_subscriptions(ctx):
        if subscription.customer in customers:
            continue
        yield Finding(
            check="orphan_subscription",
            severity=Severity.CRITICAL,
            subject=subscription.id,
            message="Billed in Stripe for no member",
            stripe_ref=subscription.id,
            mm=f"no member has customer {subscription.customer}",
            stripe=f"{subscription.id} is {subscription.status}",
            cause=(
                "The member was deleted, or their customer ID was changed, while "
                "the subscription kept running."
            ),
            action=(
                "Find the customer in Stripe. Cancel the subscription, or restore "
                "the customer ID on the right member in the Django admin."
            ),
        )


def plan_price(ctx):
    for plan in ctx.plans:
        if not plan.stripe_id:
            continue
        common = dict(
            check="plan_price",
            subject=f"plan:{plan.id}",
            stripe_ref=plan.stripe_id,
            mm=(
                f"{plan.name}: {_money(plan.cost, plan.currency)} every "
                f"{plan.interval_count} {plan.interval}"
            ),
        )

        if plan.stripe_id in ctx.snapshot.missing_prices:
            yield Finding(
                severity=Severity.CRITICAL if plan.visible else Severity.WARNING,
                message=f"Price for {plan.name} not found in Stripe",
                stripe="No such price",
                cause=(
                    "The price was deleted, or belongs to another Stripe account or "
                    "mode (test or live). Signups on this plan fail."
                ),
                action=(
                    "Point the plan at a price that exists, under Admin Tools → "
                    "Membership Plans."
                ),
                **common,
            )
            continue

        price = ctx.snapshot.prices.get(plan.stripe_id)
        if price is None:
            continue

        if not price.active:
            # Existing subscriptions keep billing on an archived price, so a
            # retired, hidden plan is fine. Only new signups break.
            if plan.visible:
                yield Finding(
                    severity=Severity.CRITICAL,
                    message=f"Price for {plan.name} is archived in Stripe",
                    stripe="archived",
                    cause="Stripe refuses new subscriptions on an archived price.",
                    action=(
                        "Unarchive the price in Stripe, or hide the plan under "
                        "Admin Tools → Membership Plans."
                    ),
                    **common,
                )
            continue

        differences = []
        if price.unit_amount is not None and price.unit_amount != plan.cost:
            differences.append("amount")
        if (price.currency or "").lower() != (plan.currency or "").lower():
            differences.append("currency")
        if price.interval is None:
            differences.append("not recurring")
        elif (price.interval, price.interval_count) != (
            (plan.interval or "").lower(),
            plan.interval_count,
        ):
            differences.append("interval")
        if not differences:
            continue

        if price.interval is None:
            stripe_says = f"{_money(price.unit_amount or 0, price.currency)}, one-off"
        else:
            stripe_says = (
                f"{_money(price.unit_amount or 0, price.currency)} every "
                f"{price.interval_count} {price.interval}"
            )
        yield Finding(
            severity=Severity.WARNING,
            message=f"Price for {plan.name} differs from Stripe",
            stripe=stripe_says,
            cause=(
                "The plan was edited here. Stripe prices can't change, so members "
                "are still charged the Stripe price."
            ),
            action=(
                "Create a new price in Stripe and point the plan at it, or set the "
                "plan back to match Stripe."
            ),
            extra={"differences": differences},
            **common,
        )


def _normalise_url(url):
    return (url or "").strip().rstrip("/").lower()


def webhook_endpoint(ctx):
    expected = _normalise_url(ctx.webhook_url)
    endpoints = ctx.snapshot.webhook_endpoints
    matches = [e for e in endpoints if _normalise_url(e.url) == expected]
    # Each problem is an issue of its own, so a new one isn't hidden by an
    # older one that was already emailed about or acknowledged.
    common = dict(
        check="webhook_endpoint",
        severity=Severity.CRITICAL,
        mm=f"expects events at {ctx.webhook_url}",
    )

    if not matches:
        yield Finding(
            subject="endpoint:missing",
            message="No Stripe webhook endpoint for this site",
            stripe=f"{len(endpoints)} endpoint(s), none for this URL",
            cause=(
                "Stripe isn't sending billing events here, so payments and "
                "cancellations never reach MemberMatters. SITE_URL may also be wrong."
            ),
            action=(
                f"Add an endpoint for {ctx.webhook_url} in the Stripe dashboard "
                "under Developers → Webhooks, or correct SITE_URL."
            ),
            extra={"endpoints": [e.url for e in endpoints]},
            **common,
        )
        return

    enabled = [e for e in matches if e.status == "enabled"]
    if not enabled:
        yield Finding(
            subject="endpoint:disabled",
            message="Stripe webhook endpoint is disabled",
            stripe_ref=matches[0].id,
            stripe=f"{matches[0].id} is {matches[0].status}",
            cause="Stripe disables an endpoint that keeps failing, or someone did.",
            action=(
                "Fix what made deliveries fail, then enable the endpoint in the "
                "Stripe dashboard under Developers → Webhooks."
            ),
            **common,
        )
        return

    def sent(event_type):
        return any(
            "*" in e.enabled_events or event_type in e.enabled_events for e in enabled
        )

    missing = [event_type for event_type in ctx.handled_events if not sent(event_type)]
    if missing:
        yield Finding(
            subject="endpoint:events",
            message="Stripe webhook endpoint is missing events",
            stripe_ref=enabled[0].id,
            stripe=f"doesn't send {', '.join(missing)}",
            cause="These events weren't selected when the endpoint was set up.",
            action=(
                "Add them to the endpoint in the Stripe dashboard under Developers "
                "→ Webhooks."
            ),
            refs=tuple(missing),
            **common,
        )


def undelivered_events(ctx):
    """Billing events about members that Stripe couldn't deliver.

    Stripe only says whether an event reached every endpoint on the account,
    not which one failed, so events about anyone else are left out: they are
    most likely another integration's.
    """
    cutoff = ctx.now - ctx.settle
    customers = {local.customer_id for local in ctx.local if local.customer_id}
    events = [
        event
        for event in ctx.snapshot.undelivered_events
        if event.type in ctx.handled_events
        and event.customer in customers
        and (event.created is None or event.created <= cutoff)
    ]
    if not events:
        return
    yield Finding(
        check="undelivered_events",
        severity=Severity.WARNING,
        subject="events",
        message=f"{len(events)} billing event(s) not delivered",
        stripe=f"{len(events)} undelivered in the last 7 days",
        cause=(
            "Stripe couldn't deliver them to at least one of the account's "
            "webhook endpoints, which may not be this site's. It retries for up "
            "to 3 days."
        ),
        action=(
            "Look at the failed deliveries in the Stripe dashboard under "
            "Developers → Webhooks. Members they affect show up as their own issues."
        ),
        extra={
            "events": [
                {"id": event.id, "type": event.type, "customer": event.customer}
                for event in events[:20]
            ]
        },
        refs=tuple(event.id for event in events),
    )


@dataclasses.dataclass(frozen=True)
class Check:
    name: str
    fn: Callable
    # Snapshot parts the check reads. If one couldn't be fetched, the check
    # is skipped and its open issues are left alone.
    needs: tuple = ()
    # False for checks that don't read a member's subscription (plans, the
    # webhook endpoint). Those run once, under Source.ACCOUNT, rather than
    # once per local source.
    per_source: bool = True
    # Skipped on a member re-check, which fetches only that member's customer.
    full_only: bool = False


CHECKS = (
    Check("shared_subscription_id", shared_subscription_id, full_only=True),
    Check("status_without_subscription", status_without_subscription),
    Check("subscription_missing", subscription_missing, (SUBSCRIPTIONS,)),
    Check("customer_mismatch", customer_mismatch, (SUBSCRIPTIONS,)),
    Check("ended_in_stripe", ended_in_stripe, (SUBSCRIPTIONS,)),
    Check("cancel_not_scheduled", cancel_not_scheduled, (SUBSCRIPTIONS,)),
    Check("paid_but_pending", paid_but_pending, (SUBSCRIPTIONS,)),
    Check("cancel_not_shown", cancel_not_shown, (SUBSCRIPTIONS,)),
    Check("unpaid_but_active", unpaid_but_active, (SUBSCRIPTIONS,)),
    Check("paused_or_incomplete", paused_or_incomplete, (SUBSCRIPTIONS,)),
    Check("past_due", past_due, (SUBSCRIPTIONS,)),
    Check("plan_mismatch", plan_mismatch, (SUBSCRIPTIONS,)),
    Check("billing_method_mismatch", billing_method_mismatch, (SUBSCRIPTIONS,)),
    Check("inactive_but_billed", inactive_but_billed, (SUBSCRIPTIONS,)),
    Check("untracked_subscription", untracked_subscription, (SUBSCRIPTIONS,)),
    Check(
        "orphan_subscription",
        orphan_subscription,
        (SUBSCRIPTIONS,),
        full_only=True,
    ),
    Check("plan_price", plan_price, (PRICES,), per_source=False, full_only=True),
    Check(
        "webhook_endpoint",
        webhook_endpoint,
        (WEBHOOK_ENDPOINTS,),
        per_source=False,
        full_only=True,
    ),
    Check(
        "undelivered_events",
        undelivered_events,
        (EVENTS,),
        per_source=False,
        full_only=True,
    ),
)


# The columns the Subscription table is mirrored into, as LocalBilling fields.
MIRRORED = (
    ("subscription_id", "subscription ID"),
    ("status", "status"),
    ("price_id", "plan"),
)


def _billing_text(local):
    return (
        f"{_status_text(local)}, subscription {local.subscription_id or '(none)'}, "
        f"price {local.price_id or '(none)'}, pays by {local.billing_method}"
    )


def mirror_mismatch(ctx):
    for local in ctx.local:
        mirror = local.mirror
        if mirror is None:
            continue
        compared = MIRRORED
        # A live subscription follows the member's billing method; a cancelled
        # one keeps the method it ended with.
        if local.subscription_state not in (None, Subscription.State.CANCELLED):
            compared += (("billing_method", "billing method"),)
        differing = [
            label
            for field, label in compared
            if getattr(local, field) != getattr(mirror, field)
        ]
        if not differing:
            continue
        yield _finding(
            "mirror_mismatch",
            local,
            Severity.CRITICAL,
            "Subscription table disagrees with the billing columns",
            subscription_pk=local.subscription_pk,
            stripe_ref=local.subscription_id or mirror.subscription_id or "",
            mm=(f"Table: {_billing_text(local)}. Columns: {_billing_text(mirror)}"),
            cause=(
                "The billing columns were written past the subscription writer: "
                "by code from before the Subscription table, after a rollback, or "
                "in the database directly."
            ),
            action=(
                "Run manage.py adopt_billing_columns, which brings the table in "
                "line with the columns. If the issue comes back, report it as a "
                "bug."
            ),
            extra={"differs": differing},
        )


def several_live_subscriptions(ctx):
    for local in ctx.local:
        if local.live_subscriptions < 2:
            continue
        yield _finding(
            "several_live_subscriptions",
            local,
            Severity.CRITICAL,
            f"{local.live_subscriptions} live subscriptions in the table",
            subscription_pk=local.subscription_pk,
            mm=f"{local.live_subscriptions} subscriptions not cancelled",
            cause=(
                "A subscription was started without the one before it being "
                "closed, which is a bug in the subscription writer."
            ),
            action=(
                "Report it as a bug. The billing columns, which the portal acts "
                "on, follow only the current subscription."
            ),
        )


def current_subscription_cancelled(ctx):
    for local in ctx.local:
        if local.subscription_state != Subscription.State.CANCELLED:
            continue
        yield _finding(
            "current_subscription_cancelled",
            local,
            Severity.WARNING,
            "Inactive, but a plan or subscription ID is still set",
            subscription_pk=local.subscription_pk,
            mm=(
                f"inactive, subscription {local.subscription_id or '(none)'}, "
                f"price {local.price_id or '(none)'}"
            ),
            cause=(
                "The member's status is inactive while their plan or subscription "
                "ID is still set, left by an interrupted change or an edit by "
                "hand. The Subscription table copied it as it was."
            ),
            action=(
                "Look the member up in Stripe. If they have no subscription, "
                "clear their plan and subscription ID in the Django admin."
            ),
        )


def _payment_finding(check, local, payment, severity, message, **kwargs):
    """A finding about one payment, keyed by that payment."""
    kwargs.setdefault("stripe_ref", payment.external_ref or "")
    return Finding(
        check=check,
        severity=severity,
        subject=f"payment:{payment.pk}",
        message=message,
        profile_id=local.profile_id,
        subscription_pk=local.subscription_pk,
        payment_pk=payment.pk,
        **kwargs,
    )


BACKFILL_HINT = (
    "Run manage.py backfill_billing_history --member with the member's user ID, "
    "which reads their invoices from Stripe again."
)


def payment_without_paid_date(ctx):
    for local in ctx.local:
        for payment in local.payments:
            if payment.state != Payment.State.PAID or payment.paid_at is not None:
                continue
            yield _payment_finding(
                "payment_without_paid_date",
                local,
                payment,
                Severity.WARNING,
                "Paid, with no payment date",
                mm=f"payment {payment.external_ref or payment.pk} paid, no date",
                cause="It was recorded from a report that didn't say when it was paid.",
                action=BACKFILL_HINT,
            )


def payment_without_amount(ctx):
    for local in ctx.local:
        for payment in local.payments:
            if payment.state == Payment.State.VOID or payment.amount_cents != 0:
                continue
            yield _payment_finding(
                "payment_without_amount",
                local,
                payment,
                Severity.WARNING,
                "A payment of nothing",
                mm=(
                    f"payment {payment.external_ref or payment.pk} {payment.state}, "
                    f"{_money(0, payment.currency)}"
                ),
                cause=(
                    "A full discount or a free trial, or an invoice recorded "
                    "without its amount."
                ),
                action=(
                    "If the member pays nothing on purpose, acknowledge this issue. "
                    f"Otherwise check the invoice in Stripe. {BACKFILL_HINT}"
                ),
            )


def _period_text(payment):
    return f"{_day(payment.period_start)} to {_day(payment.period_end)}"


def overlapping_payments(ctx):
    for local in ctx.local:
        dated = sorted(
            (
                payment
                for payment in local.payments
                if payment.state != Payment.State.VOID
                and payment.period_start is not None
                and payment.period_end is not None
            ),
            key=lambda payment: (payment.period_start, payment.pk),
        )
        for earlier, later in zip(dated, dated[1:]):
            if later.period_start >= earlier.period_end:
                continue
            yield _payment_finding(
                "overlapping_payments",
                local,
                later,
                Severity.WARNING,
                "Two payments for the same time",
                mm=(
                    f"{earlier.external_ref or earlier.pk} pays for "
                    f"{_period_text(earlier)}, {later.external_ref or later.pk} for "
                    f"{_period_text(later)}"
                ),
                cause=(
                    "A change of plan in Stripe bills the time the plans overlap, "
                    "or the same period was invoiced twice."
                ),
                action=(
                    "Check both invoices in Stripe, and void one raised by mistake."
                ),
            )


def derived_status_mismatch(ctx):
    for local in ctx.local:
        if local.subscription_state is None or ctx.is_deferred(local.profile_id):
            continue
        derived = derived_status(
            local.subscription_state, local.billing_method, local.paid
        )
        if derived == local.status:
            continue
        severity = Severity.CRITICAL
        message = f"Payments say {derived}, the status says {local.status}"
        if (
            derived == "active"
            and local.status == "pending"
            and local.state_locked
            and local.member_state != "active"
        ):
            # Expected: the lock holds the payment, as the webhook decides.
            severity = Severity.INFO
            message = "Paid, held while the member is locked"
            cause = "The member was locked when they paid, so they stay pending."
            action = (
                "Unlock the member and use Make Member on their Profile tab when "
                "they should start."
            )
        elif derived == "active" and local.status == "pending":
            cause = (
                "The member was locked when they paid and has been unlocked "
                "since, or the payment was filled in after its webhook was missed."
            )
            action = "Use Make Member on their Profile tab when they should start."
        elif not local.payments:
            cause = (
                "No payment is recorded for this subscription, so it reads as "
                "an invoice signup not yet paid. The payments from before "
                "MemberMatters recorded them haven't been filled in."
            )
            action = (
                "Run manage.py backfill_billing_history, which fills in every "
                "member's payments from Stripe."
            )
        else:
            cause = (
                "The status and the payments recorded for the subscription "
                "disagree: a payment Stripe reported that never arrived here, or "
                "a status changed by hand."
            )
            action = (
                "Compare the member's invoices in Stripe with their payments on "
                f"the subscription in the Django admin. {BACKFILL_HINT}"
            )
        yield _finding(
            "derived_status_mismatch",
            local,
            severity,
            message,
            subscription_pk=local.subscription_pk,
            mm=(
                f"status {_status_text(local)}; {len(local.payments)} payments, "
                f"{'one paid' if local.paid else 'none paid'}"
            ),
            cause=cause,
            action=action,
            extra={"derived": derived},
        )


# Profile.subscription_first_created is set when the first payment's webhook
# is handled, moments after Stripe's paid_at.
FIRST_PAYMENT_TOLERANCE = timedelta(days=1)


def first_payment_mismatch(ctx):
    for local in ctx.local:
        if local.first_paid_at is None:
            continue
        if (
            local.first_subscribed is not None
            and abs(local.first_subscribed - local.first_paid_at)
            <= FIRST_PAYMENT_TOLERANCE
        ):
            continue
        yield _finding(
            "first_payment_mismatch",
            local,
            Severity.INFO,
            "First subscribed date differs from the first payment",
            subscription_pk=local.subscription_pk,
            stripe_ref="",
            mm=(
                f"first subscribed {_day(local.first_subscribed)}, first payment "
                f"{_day(local.first_paid_at)}"
            ),
            cause=(
                "Members from before late 2023 have the date their account was "
                "made. Otherwise an earlier payment was filled in from Stripe."
            ),
            action=(
                "Nothing to do. It shows how far the date the member and other "
                "apps are shown is from their earliest payment."
            ),
        )


def _unrecorded_invoice(ctx, local, subscription):
    """Stripe's latest invoice of the subscription and the payment recorded for
    it, if any, when that payment doesn't say what the invoice says."""
    invoice = subscription.latest_invoice
    expected = STATE_FOR_STATUS.get(invoice.status) if invoice is not None else None
    if expected is None:
        # No invoice, or a draft, which isn't recorded.
        return None
    changed = [
        moment
        for moment in (invoice.finalized_at, invoice.paid_at, invoice.voided_at)
        if moment is not None
    ]
    if changed and max(changed) > ctx.now - ctx.settle:
        # Its webhook may still be on its way.
        return None
    recorded = next((p for p in local.payments if p.external_ref == invoice.id), None)
    if recorded is None and expected == Payment.State.VOID:
        # Never asked for as far as MemberMatters knows, so nothing is missing.
        return None
    if recorded is not None and recorded.state == expected:
        return None
    return invoice, recorded


def invoice_not_recorded(ctx):
    for local, subscription in _tracked(ctx):
        if subscription is None:
            continue
        unrecorded = _unrecorded_invoice(ctx, local, subscription)
        if unrecorded is None:
            continue
        invoice, recorded = unrecorded
        yield _finding(
            "invoice_not_recorded",
            local,
            Severity.WARNING,
            "Latest invoice in Stripe isn't recorded as it is",
            subscription_pk=local.subscription_pk,
            payment_pk=recorded.pk if recorded is not None else None,
            stripe_ref=invoice.id,
            mm=(
                f"invoice {invoice.id} not recorded"
                if recorded is None
                else f"invoice {invoice.id} recorded as {recorded.state}"
            ),
            stripe=f"invoice {invoice.id} {invoice.status}",
            cause=(
                "An invoice webhook was missed, the endpoint doesn't send it, or "
                "the payments from before MemberMatters recorded them haven't "
                "been filled in."
            ),
            action=(
                "Check that the webhook endpoint sends every event it needs. "
                f"{BACKFILL_HINT}"
            ),
        )


def no_paid_payment(ctx):
    """A running subscription with nothing recorded as paid, where the status
    doesn't show it: derived_status() counts a card member as active without
    looking at payments, and a cancelling member as cancelling."""
    for local, subscription in _tracked(ctx):
        if subscription is None or local.paid:
            continue
        if local.status not in ("active", "cancelling"):
            continue
        if local.billing_method == "invoice" and (
            # An active one is derived_status_mismatch's to report, and one
            # cancelled before it was ever paid is no mistake.
            local.status == "active"
            or local.member_state != "active"
        ):
            continue
        if _unrecorded_invoice(ctx, local, subscription) is not None:
            # Reported by invoice_not_recorded, with the same remedy.
            continue
        yield _finding(
            "no_paid_payment",
            local,
            Severity.WARNING,
            "Running subscription with no paid payment recorded",
            subscription_pk=local.subscription_pk,
            mm=f"{_status_text(local)}; {len(local.payments)} payments, none paid",
            stripe=f"{subscription.id} is {subscription.status}",
            cause=(
                "The payments from before MemberMatters recorded them haven't "
                "been filled in, or the first payment never went through."
            ),
            action=(
                f"{BACKFILL_HINT} If that finds no paid invoice, check the "
                "subscription in Stripe."
            ),
        )


# Run against the Subscription table while the portal acts on the Profile
# columns. They compare the table with the columns and with itself, and its
# payments with the status and with Stripe's latest invoices. The Stripe checks
# of the columns aren't repeated.
SUBSCRIPTION_TABLE_CHECKS = (
    Check("mirror_mismatch", mirror_mismatch),
    Check("several_live_subscriptions", several_live_subscriptions),
    Check("current_subscription_cancelled", current_subscription_cancelled),
    Check("payment_without_paid_date", payment_without_paid_date),
    Check("payment_without_amount", payment_without_amount),
    Check("overlapping_payments", overlapping_payments),
    # Whether the mirrored status can be derived from payments: it must find
    # nothing for every member first.
    Check("derived_status_mismatch", derived_status_mismatch),
    Check("first_payment_mismatch", first_payment_mismatch),
    # Whether the payments that is derived from are all there. The gate needs
    # these clean too, as missing payments can go unseen by the check above.
    Check("invoice_not_recorded", invoice_not_recorded, (SUBSCRIPTIONS,)),
    Check("no_paid_payment", no_paid_payment, (SUBSCRIPTIONS,)),
)


def defer_unsettled(ctx):
    """Mark what changed too recently to judge, or couldn't be fetched.

    A subscription Stripe changed within the settle window may still have its
    webhook in flight, so neither side is trusted yet. A member tracking a
    subscription the snapshot doesn't hold (created after the listing, or a
    failed fetch) can't be judged either. Checks skip deferred members and
    subscriptions, and the store neither updates nor resolves their issues.
    """
    cutoff = ctx.now - ctx.settle
    by_customer = {local.customer_id: local for local in ctx.local if local.customer_id}

    for subscription in ctx.snapshot.subscriptions.values():
        changed = subscription.last_changed
        if changed is None or changed <= cutoff:
            continue
        ctx.deferred_refs.add(subscription.id)
        owner = by_customer.get(subscription.customer)
        if owner is not None:
            ctx.deferred_profiles.add(owner.profile_id)

    if not ctx.snapshot.has(SUBSCRIPTIONS):
        return
    for local in ctx.local:
        subscription_id = local.subscription_id
        if not subscription_id:
            continue
        if subscription_id in ctx.snapshot.subscriptions:
            continue
        if subscription_id in ctx.snapshot.missing_subscriptions:
            continue
        ctx.deferred_profiles.add(local.profile_id)
        ctx.deferred_refs.add(subscription_id)


@dataclasses.dataclass
class CheckResults:
    # Findings of every check that ran, keyed by (source, check name). A check
    # that ran and found nothing maps to an empty list, which is what lets its
    # old issues resolve.
    findings: dict = dataclasses.field(default_factory=dict)
    # SkippedPart of every check that didn't run, keyed the same way.
    skipped: dict = dataclasses.field(default_factory=dict)


def run_checks(ctx, source, checks=CHECKS, include_account=True, on_error=None):
    """Run every applicable check against one local source.

    Checks that don't read a local source run under Source.ACCOUNT, and only
    when `include_account` is set, so a second source doesn't repeat them. A
    check that raises is skipped, not fatal.
    """
    results = CheckResults()
    for check in checks:
        if check.full_only and ctx.member_scope:
            continue
        if not check.per_source and not include_account:
            continue
        key = (source if check.per_source else Source.ACCOUNT, check.name)

        missing = [part for part in check.needs if not ctx.snapshot.has(part)]
        if missing:
            parts = [ctx.snapshot.skipped[part] for part in missing]
            results.skipped[key] = SkippedPart(
                reason="; ".join(part.reason for part in parts),
                incomplete=any(part.incomplete for part in parts),
            )
            continue
        try:
            results.findings[key] = list(check.fn(ctx))
        except Exception as error:
            if on_error is not None:
                on_error(error)
            results.skipped[key] = SkippedPart(reason=f"the check failed: {error}")
    return results
