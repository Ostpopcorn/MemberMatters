"""A member's subscriptions, one row each, kept apart from the Profile.

Until this app the only record of a subscription was a handful of Profile
columns, overwritten each time the member signed up again. A Subscription row
is never reused: signing up again starts a new one, and the old one is kept,
cancelled, as history.

The Profile columns `stripe_subscription_id`, `subscription_status` and
`membership_plan` stay, as a mirror of the member's current subscription that
every existing reader keeps using. Only records.py writes either side.

A Payment is one amount a subscription asks for: for Stripe, one invoice. The
subscription tracks what the member signed up for; its payments track the
money. Only payments.py writes them.
"""

from django.conf import settings
from django.db import models
from django.utils import timezone

from profile.models import Profile


class Subscription(models.Model):
    class State(models.TextChoices):
        ACTIVE = "active", "Active"
        # Still running, set to end at the close of the paid period.
        CANCELLING = "cancelling", "Cancelling"
        CANCELLED = "cancelled", "Cancelled"

    class Provider(models.TextChoices):
        STRIPE = "stripe", "Stripe"

    id = models.AutoField(primary_key=True)
    payer = models.ForeignKey(
        "profile.Profile", on_delete=models.CASCADE, related_name="subscriptions"
    )
    state = models.CharField(max_length=10, choices=State.choices)
    # The value Profile.subscription_status has while this is the member's
    # current subscription, kept verbatim. "pending" (an invoice signup not yet
    # paid) can't be told from "active" without payments, so this stays until
    # the status is derived from them.
    legacy_status = models.CharField(max_length=10, choices=Profile.SUBSCRIPTION_STATES)
    plan = models.ForeignKey(
        "api_admin_tools.PaymentPlan",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="subscriptions",
    )
    provider = models.CharField(
        max_length=20, choices=Provider.choices, default=Provider.STRIPE
    )
    billing_method = models.CharField(
        max_length=10, choices=Profile.BILLING_METHODS, default="card"
    )
    # The provider's id for this subscription: for Stripe, the subscription
    # id. Null and "" are kept apart because Profile.stripe_subscription_id,
    # which this is mirrored into, holds both.
    external_ref = models.CharField(
        max_length=100, null=True, blank=True, db_index=True
    )
    # Unknown for subscriptions adopted from the Profile columns.
    started_at = models.DateTimeField(null=True, blank=True)
    cancel_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    created = models.DateTimeField(default=timezone.now, editable=False)
    modified = models.DateTimeField(auto_now=True)
    # Bumped on every write, so a change can be told from a re-read.
    version = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created", "-id"]

    def __str__(self):
        return f"Subscription {self.pk} of {self.payer} ({self.state})"

    @property
    def is_live(self):
        return self.state != self.State.CANCELLED


class Payment(models.Model):
    class State(models.TextChoices):
        # Asked for, not yet paid.
        UNPAID = "unpaid", "Unpaid"
        # Money on its way, such as a bank debit not yet confirmed.
        PENDING = "pending", "Pending"
        PAID = "paid", "Paid"
        # Cancelled before it was paid.
        VOID = "void", "Void"

    # Final: a payment in one of these states never changes state again.
    FINAL_STATES = (State.PAID, State.VOID)

    class Provider(models.TextChoices):
        STRIPE = "stripe", "Stripe"

    id = models.AutoField(primary_key=True)
    # Kept as the subscription's history: the Django admin refuses to delete a
    # member who has subscriptions, and so their payments.
    subscription = models.ForeignKey(
        Subscription, on_delete=models.CASCADE, related_name="payments"
    )
    state = models.CharField(max_length=10, choices=State.choices)
    # What was asked for or paid, copied when the payment is recorded, so a
    # later change to the plan's price leaves it alone. Whole cents.
    amount_cents = models.IntegerField()
    currency = models.CharField(max_length=3)
    # The plan, and so the price, the payment was asked for under: the
    # subscription's plan can change within its tier, so the history of what
    # was paid at which price is kept here. Empty when the provider names a
    # price no plan holds.
    plan = models.ForeignKey(
        "api_admin_tools.PaymentPlan",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="payments",
    )
    # The time the payment pays for. Unknown when the provider doesn't say.
    period_start = models.DateTimeField(null=True, blank=True)
    period_end = models.DateTimeField(null=True, blank=True)
    due_date = models.DateTimeField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    # Can differ from the subscription's, for a payment made some other way.
    provider = models.CharField(
        max_length=20, choices=Provider.choices, default=Provider.STRIPE
    )
    # The provider's id for this payment: for Stripe, the invoice id.
    external_ref = models.CharField(max_length=100, null=True, blank=True)
    # How a payment recorded by hand was made, such as bank_transfer or cash.
    method = models.CharField(max_length=30, blank=True)
    # The admin who recorded a payment by hand.
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    last_reminder_at = models.DateTimeField(null=True, blank=True)
    reminder_count = models.PositiveIntegerField(default=0)
    created = models.DateTimeField(default=timezone.now, editable=False)
    modified = models.DateTimeField(auto_now=True)
    # Bumped on every write, so a change can be told from a re-read.
    version = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created", "-id"]
        constraints = [
            # One row per invoice. Payments without a provider id, such as
            # cash recorded by hand, aren't limited: every supported database
            # lets a unique constraint hold several nulls.
            models.UniqueConstraint(
                fields=["provider", "external_ref"],
                name="payment_unique_external_ref",
            )
        ]

    def __str__(self):
        return (
            f"Payment {self.pk} of subscription {self.subscription_id} ({self.state})"
        )
