from django.contrib import admin

from .models import Payment, Subscription

FIELDS = (
    "state",
    "legacy_status",
    "plan",
    "billing_method",
    "external_ref",
    "started_at",
    "cancel_at",
    "cancelled_at",
    "version",
)


PAYMENT_FIELDS = (
    "state",
    "amount_cents",
    "currency",
    "plan",
    "period_start",
    "period_end",
    "due_date",
    "paid_at",
    "external_ref",
    "version",
)


class ReadOnly:
    """Subscriptions change through subscriptions/records.py only, and their
    payments through subscriptions/payments.py."""

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class PaymentInline(ReadOnly, admin.TabularInline):
    """A subscription's payments, newest first."""

    model = Payment
    fields = PAYMENT_FIELDS
    readonly_fields = PAYMENT_FIELDS
    extra = 0
    show_change_link = True


@admin.register(Subscription)
class SubscriptionAdmin(ReadOnly, admin.ModelAdmin):
    inlines = (PaymentInline,)
    list_display = ("id", "payer", *FIELDS[:5], "started_at", "cancelled_at")
    list_filter = ("state", "legacy_status", "provider", "billing_method")
    list_select_related = ("payer__user", "plan")
    search_fields = (
        "external_ref",
        "payer__first_name",
        "payer__last_name",
        "payer__user__email",
    )


class SubscriptionInline(ReadOnly, admin.TabularInline):
    """A member's subscriptions, newest first, on their Profile page."""

    model = Subscription
    fk_name = "payer"
    fields = FIELDS
    readonly_fields = FIELDS
    extra = 0
    show_change_link = True


@admin.register(Payment)
class PaymentAdmin(ReadOnly, admin.ModelAdmin):
    list_display = (
        "id",
        "subscription",
        *PAYMENT_FIELDS[:4],
        "paid_at",
        "external_ref",
    )
    list_filter = ("state", "provider", "currency")
    list_select_related = ("subscription__payer", "plan")
    search_fields = (
        "external_ref",
        "subscription__external_ref",
        "subscription__payer__first_name",
        "subscription__payer__last_name",
        "subscription__payer__user__email",
    )
