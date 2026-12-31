"""Stripe invoices as the payments MemberMatters records.

A Stripe invoice is one Payment. Webhooks and the backfill both read invoices
through reported_payment(), so a payment looks the same however it arrived.
"""

from membermatters.dates import from_unix
from subscriptions.models import Payment
from subscriptions.payments import ReportedPayment

from .stripe_utils import (
    invoice_line_is_proration,
    invoice_line_is_subscription,
    invoice_line_price_id,
)

# A draft invoice asks for nothing yet, so it isn't recorded. An uncollectible
# one is still owed, and Stripe still takes payment for it.
STATE_FOR_STATUS = {
    "open": Payment.State.UNPAID,
    "uncollectible": Payment.State.UNPAID,
    "paid": Payment.State.PAID,
    "void": Payment.State.VOID,
}


def _period(invoice):
    """The time the invoice's subscription lines pay for.

    The invoice's own period_start and period_end describe the period before
    it, for usage billing, so the lines are read instead. A one-off charge
    billed along with a renewal is dated when it was added, so its line only
    counts on an invoice with no subscription line.
    """
    lines = (invoice.get("lines") or {}).get("data") or []
    lines = [line for line in lines if invoice_line_is_subscription(line)] or lines
    periods = [line.get("period") or {} for line in lines]
    starts = [period["start"] for period in periods if period.get("start")]
    ends = [period["end"] for period in periods if period.get("end")]
    return (
        from_unix(min(starts)) if starts else None,
        from_unix(max(ends)) if ends else None,
    )


def _price_id(invoice):
    """The Stripe price the invoice bills its subscription at.

    That is the price of the subscription line covering the latest period, a
    full line before a proration: after a price change mid-period, an invoice
    carries prorations of both prices and the next period at the new one.
    """
    lines = [
        line
        for line in (invoice.get("lines") or {}).get("data") or []
        if invoice_line_is_subscription(line) and invoice_line_price_id(line)
    ]
    if not lines:
        return None
    latest = max(
        lines,
        key=lambda line: (
            (line.get("period") or {}).get("end") or 0,
            not invoice_line_is_proration(line),
        ),
    )
    return invoice_line_price_id(latest)


def reported_payment(invoice, paid_at=None):
    """The payment a Stripe invoice records, or None for a draft.

    `paid_at` stands in for the moment of payment when the invoice doesn't
    carry one, as a webhook announcing the payment does.
    """
    state = STATE_FOR_STATUS.get(invoice.get("status"))
    if state is None or not invoice.get("id"):
        return None

    if state == Payment.State.PAID:
        amount = invoice.get("amount_paid")
        transitions = invoice.get("status_transitions") or {}
        paid_at = from_unix(transitions.get("paid_at")) or paid_at
    else:
        amount = invoice.get("amount_due")
        paid_at = None
    if amount is None:
        amount = invoice.get("total") or 0

    period_start, period_end = _period(invoice)
    return ReportedPayment(
        external_ref=invoice["id"],
        state=state,
        amount_cents=int(amount),
        currency=invoice.get("currency") or "",
        created=from_unix(invoice.get("created")),
        period_start=period_start,
        period_end=period_end,
        due_date=from_unix(invoice.get("due_date")),
        paid_at=paid_at,
        price_id=_price_id(invoice),
    )
