"""Shared view helper: the current membership, checked against a capability."""

from __future__ import annotations

from django.core.exceptions import PermissionDenied
from django.http import HttpRequest

from staff.models import Membership
from staff.permissions import Cap
from staff.services import require


def member_with(request: HttpRequest, cap: Cap, *, action: str = "") -> Membership:
    m = getattr(request, "membership", None)
    require(m if isinstance(m, Membership) else None, cap, action=action or f"open.{cap.value}")
    if not isinstance(m, Membership):  # pragma: no cover - require() already refused
        raise PermissionDenied
    return m
