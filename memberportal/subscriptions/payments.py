"""The single writer for payments, and the status derived from them.

Every Payment row is written by record(), from what the payment provider
reports about it: for Stripe, an invoice, as webhooks deliver it or as the
backfill reads it. The caller translates the provider's object into a
ReportedPayment, so nothing here knows about Stripe.

Callers hold the payer's Profile row lock (select_for_update), the same lock
every subscription change takes. Nothing here takes a lock of its own.

Recording a payment never changes a subscription or the Profile columns. Until
the mirrored status is derived from payments, they only add history.
"""

import dataclasses
import logging
from datetime import datetime
from typing import Optional

from .models import Payment, Subscription

logger = logging.getLogger("billing")


@dataclasses.dataclass(frozen=True)
class ReportedPayment:
    """What a provider says about one payment."""

    external_ref: str
    state: str  # a Payment.State
    amount_cents: int
    currency: str
    # When the provider raised it. Picks which subscription it belongs to
    # when several share the provider's subscription id.
    created: Optional[datetime] = None
    period_start: Optional[datetime] = None
    period_end: Optional[datetime] = None
    due_date: Optional[datetime] = None
    paid_at: Optional[datetime] = None
    # The provider's id for the price the payment was asked for at. For
    # Stripe, the price id a PaymentPlan holds as its stripe_id.
    price_id: Optional[str] = None


def subscription_for(payer, external_ref, at=None):
    """The payer's subscription a payment for `external_ref` belongs to.

    Several of a payer's subscriptions can share one provider id: a cancelled
    subscription that became live again (D9), or one moved to another tier
    (D17), was replaced by a new row for the same Stripe subscription. A
    payment belongs to the latest of them created
    no later than `at`, or the earliest if all are later, as an adopted row is
    created long after the payments it took over. Without `at`, the latest.
    None if the payer has no subscription with that id.
    """
    if not external_ref:
        return None
    rows = list(
        Subscription.objects.filter(payer=payer, external_ref=external_ref).order_by(
            "created", "id"
        )
    )
    if not rows:
        return None
    if at is None:
        return rows[-1]
    earlier = [row for row in rows if row.created <= at]
    return earlier[-1] if earlier else rows[0]


def _plan_id(price_id):
    """The plan holding the provider's price, or None if no plan does."""
    if not price_id:
        return None
    plans = Payment._meta.get_field("plan").related_model.objects
    return plans.filter(stripe_id=price_id).values_list("pk", flat=True).first()


def _values(payment, reported):
    """The fields `reported` sets on `payment`."""
    values = {
        "period_start": reported.period_start or payment.period_start,
        "period_end": reported.period_end or payment.period_end,
        "due_date": reported.due_date or payment.due_date,
    }
    # The plan a payment was asked for under never changes once known.
    if payment.plan_id is None:
        values["plan_id"] = _plan_id(reported.price_id)
    if payment.pk is not None and payment.state in Payment.FINAL_STATES:
        # Paid and void are final. A report of another state is an older
        # event delivered late, so the amount and payment date stay too.
        if reported.state != payment.state:
            return values
    values.update(
        state=reported.state,
        amount_cents=reported.amount_cents,
        currency=reported.currency.lower(),
        paid_at=reported.paid_at if reported.state == Payment.State.PAID else None,
    )
    return values


def record(subscription, reported, provider=Payment.Provider.STRIPE):
    """Record what the provider reports about a payment of `subscription`.

    Creates the payment the first time it is reported, and updates it after.
    Replaying a report, or reporting the same payment again, changes nothing.
    A payment stays with the subscription it was first recorded for. Returns
    the payment.
    """
    payment = Payment.objects.filter(
        provider=provider, external_ref=reported.external_ref
    ).first()
    if payment is None:
        payment = Payment(
            subscription=subscription,
            provider=provider,
            external_ref=reported.external_ref,
        )
    elif payment.subscription_id != subscription.pk:
        logger.warning(
            "Payment %s is recorded for subscription %s; a report named %s.",
            payment.pk,
            payment.subscription_id,
            subscription.pk,
        )

    values = _values(payment, reported)
    if payment.pk is not None and all(
        getattr(payment, field) == value for field, value in values.items()
    ):
        return payment

    for field, value in values.items():
        setattr(payment, field, value)
    payment.version += 1
    payment.save()
    return payment


def derived_status(state, billing_method, paid):
    """The Profile.subscription_status a subscription has, derived from its
    state and its payments rather than kept as a copy.

    `paid` is whether any payment for the subscription has been paid. An
    invoice signup is pending until then; a card signup is active from the
    start, as Stripe charges the card when it is created. Unpaid renewals stay
    active, as Stripe ends a subscription that is never paid.
    """
    if state == Subscription.State.CANCELLED:
        return "inactive"
    if state == Subscription.State.CANCELLING:
        return "cancelling"
    if billing_method == "invoice" and not paid:
        return "pending"
    return "active"
