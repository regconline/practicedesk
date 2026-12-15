"""Who works at a practice, in which role, and how they were invited."""

from __future__ import annotations

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models

from core.models import TenantModel
from staff.permissions import Cap, Role


class PermissionSet(TenantModel):
    """A custom set of capabilities (Practice and Group plans)."""

    name = models.CharField(max_length=80)
    capabilities = ArrayField(models.CharField(max_length=40, choices=[(c.value, c.value) for c in Cap]), default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["practice", "name"], name="uniq_permission_set_name")]

    def __str__(self) -> str:
        return self.name


class Membership(TenantModel):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        REMOVED = "removed", "Removed"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="memberships")
    role = models.CharField(max_length=20, choices=Role.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    is_registered_practitioner = models.BooleanField(
        default=False,
        help_text=(
            "Set only by RegC after the council registration check (Phase 2). Needed for clinical notes and signing."
        ),
        editable=False,
    )
    owner_practises = models.BooleanField(
        default=False, help_text="The owner also consults, so uses a practitioner seat."
    )
    manager_can_manage_staff = models.BooleanField(
        default=False, help_text="Practice manager may manage staff, security settings and the audit log."
    )
    permission_set = models.ForeignKey(PermissionSet, on_delete=models.SET_NULL, null=True, blank=True)
    joined_at = models.DateTimeField(auto_now_add=True)
    removed_at = models.DateTimeField(null=True, blank=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        constraints = [models.UniqueConstraint(fields=["practice", "user"], name="uniq_membership")]
        ordering = ["user__full_name"]

    def __str__(self) -> str:
        return f"{self.user} ({self.get_role_display()})"

    @property
    def is_active(self) -> bool:
        return self.status == self.Status.ACTIVE


class Invitation(TenantModel):
    """Single-use invitation. Only a hash of the token is stored; it expires after 48 hours."""

    email = models.EmailField()
    full_name = models.CharField(max_length=150)
    role = models.CharField(max_length=20, choices=Role.choices)
    owner_practises = models.BooleanField(default=False)
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    invited_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    accepted_at = models.DateTimeField(null=True, blank=True)
    accepted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Invitation for {self.full_name}"
