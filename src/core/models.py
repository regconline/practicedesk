"""Base classes for practice-owned records."""

from __future__ import annotations

import uuid
from typing import Any, ClassVar, TypeVar

from django.db import models

from core.context import current_practice_id, require_practice_id

T = TypeVar("T", bound=models.Model)


class TenantQuerySet(models.QuerySet[T]):
    pass


class TenantManager(models.Manager[T]):
    """Filters every query by the current practice. Outside a practice context it fails closed.

    PostgreSQL row-level security enforces the same rule a second time.
    """

    def get_queryset(self) -> TenantQuerySet[T]:
        pid = require_practice_id()
        return TenantQuerySet(self.model, using=self._db).filter(practice_id=pid)


class TenantModel(models.Model):
    """A record that belongs to one practice. URLs use ``public_id``; permissions are still checked."""

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    practice = models.ForeignKey("practices.Practice", on_delete=models.PROTECT, related_name="+", editable=False)

    objects: ClassVar[TenantManager[Any]] = TenantManager()
    # Explicitly cross-practice access for migrations and platform jobs; still limited by RLS.
    unscoped: ClassVar[models.Manager[Any]] = models.Manager()

    class Meta:
        abstract = True
        # Framework internals (form fields, related lookups) use the unscoped manager, which row-level
        # security still limits to the current practice. Application code uses ``objects``.
        base_manager_name = "unscoped"
        default_manager_name = "unscoped"

    def save(self, *args: Any, **kwargs: Any) -> None:
        pid = require_practice_id()
        if self.practice_id is None:
            self.practice_id = pid
        elif self.practice_id != pid:
            raise PermissionError("A record cannot be saved for another practice.")
        super().save(*args, **kwargs)


def in_current_practice(obj: models.Model) -> bool:
    return getattr(obj, "practice_id", None) == current_practice_id()


class PlatformDataKey(models.Model):
    """Data key for RegC-level secrets that belong to no practice (e.g. staff authenticator secrets)."""

    version = models.PositiveIntegerField(unique=True)
    wrapped_key = models.BinaryField()
    kek_id = models.CharField(max_length=300)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    retired_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["is_active"], condition=models.Q(is_active=True), name="one_active_platform_key"
            )
        ]

    def __str__(self) -> str:
        return f"Platform data key v{self.version}"
