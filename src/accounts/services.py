"""Account rules: MFA status, step-up checks, devices, sessions and MFA resets."""

from __future__ import annotations

import functools
import hashlib
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from django.contrib import messages
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone

from accounts.models import KnownDevice, MfaReset, User
from audit.services import record
from notifications.services import queue_email

STEP_UP_MAX_AGE = 300  # seconds (spec Part 10 control 2: no older than 5 minutes)


def has_mfa(user: User) -> bool:
    from allauth.mfa.models import Authenticator

    return bool(
        Authenticator.objects.filter(
            user=user, type__in=[Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN]
        ).exists()
    )


def needs_confidentiality_acceptance(user: User) -> bool:
    from platform_admin.models import LegalAcceptance, LegalDocument

    current = LegalDocument.objects.filter(kind=LegalDocument.Kind.CONFIDENTIALITY, is_current=True).first()
    if current is None:
        return False
    return not LegalAcceptance.objects.filter(user=user, document=current).exists()


def last_mfa_at(request: HttpRequest) -> float | None:
    """When this session last completed a second factor (at sign-in or a re-check)."""
    from allauth.account.authentication import get_authentication_records

    times = [
        float(r.get("at", 0))
        for r in get_authentication_records(request, getattr(request, "user", None))
        if r.get("method") == "mfa" and r.get("type") in {"totp", "webauthn"}
    ]
    return max(times) if times else None


def has_recent_mfa(request: HttpRequest, max_age: int = STEP_UP_MAX_AGE) -> bool:
    at = last_mfa_at(request)
    return at is not None and time.time() - at <= max_age


def require_recent_mfa(action: str) -> Callable[[Callable[..., HttpResponse]], Callable[..., HttpResponse]]:
    """Ask for a fresh second factor before sensitive actions (exports, banking, staff and roles, batch signing)."""

    def decorator(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
        @functools.wraps(view)
        def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            if has_recent_mfa(request):
                return view(request, *args, **kwargs)
            messages.info(request, "Please confirm it's you with your authenticator app or passkey.")
            return redirect(f"{reverse('mfa_reauthenticate')}?next={request.get_full_path()}")

        wrapped.step_up_action = action  # type: ignore[attr-defined]
        return wrapped

    return decorator


def device_fingerprint(user_agent: str) -> str:
    """Coarse device identity (browser and platform), hashed. Not used for tracking, only for alerts."""
    ua = user_agent.lower()
    browser = next((b for b in ("edg", "samsungbrowser", "firefox", "chrome", "safari") if b in ua), "other")
    platform = next((p for p in ("android", "iphone", "ipad", "windows", "mac os", "linux") if p in ua), "other")
    return hashlib.sha256(f"{browser}|{platform}".encode()).hexdigest()


def device_label(user_agent: str) -> str:
    ua = user_agent.lower()
    browser = {
        "edg": "Edge",
        "samsungbrowser": "Samsung Internet",
        "firefox": "Firefox",
        "chrome": "Chrome",
        "safari": "Safari",
    }
    platform = {
        "android": "Android",
        "iphone": "iPhone",
        "ipad": "iPad",
        "windows": "Windows",
        "mac os": "Mac",
        "linux": "Linux",
    }
    b = next((v for k, v in browser.items() if k in ua), "Browser")
    p = next((v for k, v in platform.items() if k in ua), "device")
    return f"{b} on {p}"


def note_device(user: User, user_agent: str) -> bool:
    """Record the device; email the person if it is new. Returns True for a new device."""
    fp = device_fingerprint(user_agent)
    device, created = KnownDevice.objects.get_or_create(
        user=user, fingerprint=fp, defaults={"label": device_label(user_agent)}
    )
    if not created:
        device.save(update_fields=["last_seen"])
        return False
    if KnownDevice.objects.filter(user=user).count() > 1:
        queue_email(
            to=user.email,
            subject="New sign-in to your PracticeDesk account",
            template="emails/new_device",
            context={"name": user.full_name, "device": device.label, "when": timezone.localtime()},
        )
    return True


def end_all_sessions(user: User) -> int:
    """Sign a person out everywhere at once."""
    from allauth.usersessions.models import UserSession

    count = 0
    for us in UserSession.objects.filter(user=user):
        us.end()
        count += 1
    return count


@transaction.atomic
def complete_mfa_reset(reset: MfaReset, approver: User) -> None:
    """Remove the person's second factors; they must set new ones at next sign-in. Notifies them."""
    from allauth.mfa.models import Authenticator

    if reset.status not in {MfaReset.Status.PENDING, MfaReset.Status.APPROVED}:
        raise ValueError("This reset is no longer open.")
    if reset.not_before and timezone.now() < reset.not_before:
        reset.status = MfaReset.Status.APPROVED
        reset.approved_by = approver
        reset.save(update_fields=["status", "approved_by"])
        return
    Authenticator.objects.filter(user=reset.user).delete()
    end_all_sessions(reset.user)
    reset.status = MfaReset.Status.COMPLETED
    reset.approved_by = approver
    reset.completed_at = timezone.now()
    reset.save(update_fields=["status", "approved_by", "completed_at"])
    record("mfa.reset", target_type="user", target_id=reset.user.public_id, reason=reset.reason)
    queue_email(
        to=reset.user.email,
        subject="Your PracticeDesk sign-in methods were reset",
        template="emails/mfa_reset_done",
        context={"name": reset.user.full_name},
    )


def regc_identity_reset(user: User, requested_by: User, notes: str) -> MfaReset:
    """Solo owner who lost every factor: RegC checks identity, then a 24-hour delay with alerts."""
    reset = MfaReset.objects.create(
        user=user,
        reason="Lost all sign-in methods (RegC identity check)",
        requested_by=requested_by,
        identity_check_notes=notes,
        not_before=timezone.now() + timedelta(hours=24),
        status=MfaReset.Status.APPROVED,
        approved_by=requested_by,
    )
    record("mfa.reset_scheduled", target_type="user", target_id=user.public_id, practice_id=None)
    queue_email(
        to=user.email,
        subject="A reset of your PracticeDesk sign-in methods was requested",
        template="emails/mfa_reset_scheduled",
        context={"name": user.full_name, "not_before": timezone.localtime(reset.not_before)},
    )
    return reset
