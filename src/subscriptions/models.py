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
