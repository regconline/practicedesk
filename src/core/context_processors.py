from __future__ import annotations

from typing import Any

from django.conf import settings
from django.http import HttpRequest


def app_context(request: HttpRequest) -> dict[str, Any]:
    membership = getattr(request, "membership", None)
    caps: frozenset[str] = frozenset()
    if membership is not None:
        from staff.services import capabilities

        caps = frozenset(c.value for c in capabilities(membership))
    idle = membership.practice.idle_lock_minutes if membership else 10
    return {
        "csp_nonce": getattr(request, "csp_nonce", ""),
        "membership": membership,
        "practice": membership.practice if membership else None,
        "caps": caps,
        "idle_lock_minutes": idle,
        "public_base_url": settings.PUBLIC_BASE_URL,
    }
