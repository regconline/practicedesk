"""Audit sign-ins, sign-outs, failures and changes to second factors; alert on new devices."""

from __future__ import annotations

import hashlib
import time
from typing import Any

from allauth.mfa import signals as mfa_signals
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver
from django.http import HttpRequest

from accounts.services import note_device
from audit.services import record
from core.context import Actor
from core.middleware import client_ip, device_label


def _actor(request: HttpRequest | None, user: Any = None) -> Actor:
    if request is None:
        return Actor(kind="system")
    return Actor(
        kind="user" if user is not None else "anonymous",
        user_id=getattr(user, "pk", None),
        label=str(user) if user is not None else "",
        ip=client_ip(request),
        device=device_label(request),
        session_key=getattr(getattr(request, "session", None), "session_key", "") or "",
    )


@receiver(user_logged_in)
def on_login(sender: Any, request: HttpRequest | None, user: Any, **kwargs: Any) -> None:
    if request is not None:
        request.session["pd_started"] = time.time()
        request.session["pd_last_seen"] = time.time()
        request.session.pop("pd_locked", None)
        request.session.pop("pd_practice_id", None)
        new_device = note_device(user, request.META.get("HTTP_USER_AGENT", ""))
    else:
        new_device = False
    record("auth.sign_in", actor=_actor(request, user), practice_id=None, details={"new_device": new_device})


@receiver(user_logged_out)
def on_logout(sender: Any, request: HttpRequest | None, user: Any, **kwargs: Any) -> None:
    if user is not None:
        record("auth.sign_out", actor=_actor(request, user), practice_id=None)


@receiver(user_login_failed)
def on_login_failed(
    sender: Any, credentials: dict[str, Any], request: HttpRequest | None = None, **kwargs: Any
) -> None:
    email = str(credentials.get("email") or credentials.get("username") or "").lower()
    # Store a hash so failed attempts can be grouped without keeping the typed address.
    ref = hashlib.sha256(email.encode()).hexdigest()[:16] if email else ""
    record(
        "auth.sign_in",
        result="denied",
        actor=_actor(request),
        practice_id=None,
        details={"account_ref": ref},
    )


@receiver(mfa_signals.authenticator_added)
def on_mfa_added(sender: Any, request: HttpRequest, user: Any, authenticator: Any, **kwargs: Any) -> None:
    record("mfa.added", actor=_actor(request, user), practice_id=None, details={"type": authenticator.type})


@receiver(mfa_signals.authenticator_removed)
def on_mfa_removed(sender: Any, request: HttpRequest, user: Any, authenticator: Any, **kwargs: Any) -> None:
    record("mfa.removed", actor=_actor(request, user), practice_id=None, details={"type": authenticator.type})
