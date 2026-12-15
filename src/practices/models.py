"""The tenant registry. These tables hold no patient data and are readable by host resolution."""

from __future__ import annotations

import uuid

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models

from core.models import TenantModel

slug_validator = RegexValidator(
    r"^[a-z0-9](?:[a-z0-9-]{1,38}[a-z0-9])$",
    "Use 3 to 40 lowercase letters, numbers and hyphens, not starting or ending with a hyphen.",
)

RESERVED_SLUGS = frozenset(
    {"www", "practicedesk", "docs", "api", "admin", "mail", "app", "static", "status", "help", "support", "book", "b"}
)


class Practice(models.Model):
    class Status(models.TextChoices):
        TRIAL = "trial", "Free trial"
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Bookings paused"  # unpaid: new bookings stop; records and export stay available
        CANCELLED = "cancelled", "Cancelled"

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    slug = models.SlugField(max_length=40, unique=True, validators=[slug_validator])
    name = models.CharField(max_length=120)
    plan = models.ForeignKey("subscriptions.Plan", on_delete=models.PROTECT, related_name="practices")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.TRIAL)
    trial_ends_on = models.DateField(null=True, blank=True)

    idle_lock_minutes = models.PositiveSmallIntegerField(
        default=10,
        validators=[MinValueValidator(1), MaxValueValidator(10)],
        help_text="Lock the screen after this many idle minutes (10 at most).",
    )
    session_max_hours = models.PositiveSmallIntegerField(
        default=12,
        validators=[MinValueValidator(1), MaxValueValidator(12)],
        help_text="Sign staff out after this many hours (12 at most).",
    )

    # Tenant router: a Group client can later move to its own database alias.
    db_alias = models.CharField(max_length=40, default="default", editable=False)

    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    @property
    def shows_powered_by(self) -> bool:
        return not self.plan.white_label


class PracticeHost(models.Model):
    """A verified booking address. Unknown hosts are rejected before any view runs."""

    class Kind(models.TextChoices):
        REGC_SUBDOMAIN = "regc", "RegC subdomain"
        CUSTOM = "custom", "Own domain"

    practice = models.ForeignKey(Practice, on_delete=models.CASCADE, related_name="hosts")
    hostname = models.CharField(max_length=253, unique=True)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["hostname"]

    def __str__(self) -> str:
        return self.hostname

    def save(self, *args: object, **kwargs: object) -> None:
        self.hostname = self.hostname.strip().lower().rstrip(".")
        super().save(*args, **kwargs)  # type: ignore[arg-type]


class PracticeDataKey(TenantModel):
    """A practice's data-encryption key, stored only in wrapped form (wrapped by the Key Vault key)."""

    version = models.PositiveIntegerField()
    wrapped_key = models.BinaryField()
    kek_id = models.CharField(max_length=300, help_text="Key Vault key version (or 'local') that wrapped it.")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    retired_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["practice", "version"], name="uniq_practice_key_version"),
            models.UniqueConstraint(
                fields=["practice"], condition=models.Q(is_active=True), name="one_active_key_per_practice"
            ),
        ]

    def __str__(self) -> str:
        return f"Data key v{self.version}"
