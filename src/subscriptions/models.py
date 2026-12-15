"""Plans, limits and prices. All values are edited in the RegC admin console, never hard-coded."""

from __future__ import annotations

from django.core.validators import MinValueValidator
from django.db import models


class Plan(models.Model):
    code = models.SlugField(max_length=30, unique=True)
    name = models.CharField(max_length=60)
    is_active = models.BooleanField(default=True, help_text="Inactive plans cannot be chosen for new practices.")
    is_custom_quote = models.BooleanField(default=False, help_text="Priced by quote (e.g. Group).")

    # Limits
    max_practitioners = models.PositiveIntegerField(null=True, blank=True, help_text="Empty means no limit.")
    max_other_staff = models.PositiveIntegerField(null=True, blank=True, help_text="Empty means no limit.")
    white_label = models.BooleanField(default=False, help_text="Hide 'Powered by RegC Digital'.")
    custom_booking_domain = models.BooleanField(default=False)
    custom_permission_sets = models.BooleanField(default=False)
    dedicated_database_option = models.BooleanField(default=False)

    # Prices in cents (ZAR)
    setup_fee_cents = models.PositiveIntegerField(default=0)
    trial_days = models.PositiveIntegerField(default=0)
    extra_consultation_cents = models.PositiveIntegerField(
        default=0, help_text="Each paid consultation after the last band."
    )
    monthly_cap_cents = models.PositiveIntegerField(null=True, blank=True, help_text="Empty means no cap.")
    vat_rate_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
        help_text="0 while RegC is not VAT-registered.",
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return self.name


class PlanPriceBand(models.Model):
    """'Up to N paid consultations costs R X this month.' Bands are checked in order of size."""

    plan = models.ForeignKey(Plan, on_delete=models.CASCADE, related_name="bands")
    up_to_consultations = models.PositiveIntegerField()
    price_cents = models.PositiveIntegerField()

    class Meta:
        ordering = ["plan", "up_to_consultations"]
        constraints = [models.UniqueConstraint(fields=["plan", "up_to_consultations"], name="uniq_plan_band")]

    def __str__(self) -> str:
        return f"{self.plan}: up to {self.up_to_consultations}"


class UsageEvent(models.Model):
    """Metered usage per practice (e.g. video minutes). Counted for reporting; billing follows the plan bands."""

    practice = models.ForeignKey("practices.Practice", on_delete=models.CASCADE, related_name="usage_events")
    kind = models.CharField(max_length=30)
    quantity = models.PositiveIntegerField(default=1)
    reference = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["practice", "kind", "created_at"])]

    def __str__(self) -> str:
        return f"{self.kind} x{self.quantity}"


class SubscriptionBill(models.Model):
    """RegC's monthly bill to a practice. Count = fully paid consultation invoices in the month."""

    class Status(models.TextChoices):
        OPEN = "open", "Unpaid"
        PAID = "paid", "Paid"
        WAIVED = "waived", "Waived"

    practice = models.ForeignKey("practices.Practice", on_delete=models.PROTECT, related_name="subscription_bills")
    month = models.DateField(help_text="First day of the month billed.")
    plan_code = models.CharField(max_length=30)
    paid_consultations = models.PositiveIntegerField()
    amount_cents = models.PositiveIntegerField()
    vat_cents = models.PositiveIntegerField(default=0)
    total_cents = models.PositiveIntegerField()
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.OPEN)
    due_on = models.DateField()
    paid_at = models.DateTimeField(null=True, blank=True)
    gateway_reference = models.CharField(max_length=80, blank=True, unique=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-month"]
        constraints = [models.UniqueConstraint(fields=["practice", "month"], name="uniq_bill_month")]

    def __str__(self) -> str:
        return f"{self.practice} {self.month:%Y-%m}"

    @property
    def total_rand(self) -> str:
        return f"{self.total_cents // 100}.{self.total_cents % 100:02d}"


class SupportGrant(models.Model):
    """A practice owner lets RegC support see setup data (never clinical records) for up to 60 minutes."""

    practice = models.ForeignKey("practices.Practice", on_delete=models.CASCADE, related_name="support_grants")
    requested_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+")
    reason = models.CharField(max_length=300)
    approved_by = models.ForeignKey(
        "staff.Membership", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Support for {self.practice}"

    @property
    def is_active(self) -> bool:
        from django.utils import timezone

        return bool(self.approved_at and not self.revoked_at and self.expires_at and self.expires_at > timezone.now())
