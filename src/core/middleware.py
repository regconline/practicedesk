"""Request pipeline: health check, host resolution, security headers, session policy, tenant transaction."""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from typing import Any

from django.conf import settings
from django.contrib.auth import logout
from django.db import connection
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse

from core.context import Actor, tenant_context

Handler = Callable[[HttpRequest], HttpResponse]


def normalise_host(raw: str) -> str:
    host = (raw or "").strip().lower().rstrip(".")
    if host.startswith("["):
        return ""
    return host.split(":", 1)[0]


def client_ip(request: HttpRequest) -> str:
    # Container Apps ingress sets X-Forwarded-For; take the left-most (original client) address.
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if settings.IS_DEPLOYED and forwarded:
        return str(forwarded).split(",")[0].strip()[:45]
    return str(request.META.get("REMOTE_ADDR", ""))[:45]


def device_label(request: HttpRequest) -> str:
    return str(request.META.get("HTTP_USER_AGENT", ""))[:200]


class HealthCheckMiddleware:
    """Answers /healthz before host validation; Container Apps probes use the pod IP as Host."""

    def __init__(self, get_response: Handler) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if request.path == "/healthz":
            try:
                with connection.cursor() as cur:
                    cur.execute("SELECT 1")
            except Exception:
                return HttpResponse("database unavailable", status=503, content_type="text/plain")
            return HttpResponse("ok", content_type="text/plain")
        return self.get_response(request)


class HostResolutionMiddleware:
    """Accept only the staff app host and verified booking hosts stored in the database.

    request.site_kind is "staff" or "booking"; request.booking_practice_id is set for booking hosts.
    """

    def __init__(self, get_response: Handler) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        from practices.models import PracticeHost

        host = normalise_host(request.META.get("HTTP_HOST") or request.META.get("SERVER_NAME", ""))
        request.site_kind = ""  # type: ignore[attr-defined]
        request.booking_practice_id = None  # type: ignore[attr-defined]
        primary = normalise_host(settings.PRIMARY_HOST)
        local_ok = settings.DJANGO_ENV in {"local", "test"} and host in {"localhost", "127.0.0.1", "testserver"}
        if host and (host == primary or local_ok):
            request.site_kind = "staff"  # type: ignore[attr-defined]
            request.META["HTTP_HOST"] = host
            return self.get_response(request)
        match = (
            PracticeHost.objects.filter(hostname=host, verified_at__isnull=False)
            .values_list("practice_id", flat=True)
            .first()
            if host
            else None
        )
        if match is None:
            return HttpResponseBadRequest("Unknown address.", content_type="text/plain")
        request.site_kind = "booking"  # type: ignore[attr-defined]
        request.booking_practice_id = match  # type: ignore[attr-defined]
        request.urlconf = "config.booking_urls"
        request.META["HTTP_HOST"] = host
        return self.get_response(request)


class SecurityHeadersMiddleware:
    """Strict Content Security Policy with a per-request nonce. No inline script, no outside sources."""

    def __init__(self, get_response: Handler) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        request.csp_nonce = secrets.token_urlsafe(16)  # type: ignore[attr-defined]
        response = self.get_response(request)
        csp = (
            "default-src 'self'; "
            f"script-src 'self' 'nonce-{request.csp_nonce}'; "  # type: ignore[attr-defined]
            "style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; "
            "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; "
            "upgrade-insecure-requests"
        )
        response.setdefault("Content-Security-Policy", csp)
        response.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        response.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        if getattr(request, "user", None) is not None and request.user.is_authenticated:
            response.setdefault("Cache-Control", "no-store")
        return response


class SessionPolicyMiddleware:
    """Absolute session limit (12 h, or the practice's shorter limit) and the idle screen lock.

    When locked, the session stays signed in but every request except unlock and sign-out is refused,
    so unsaved work on the open page is kept until the person unlocks.
    """

    EXEMPT_PREFIXES = ("/accounts/logout/", "/session/", "/static/", "/accounts/login/")

    def __init__(self, get_response: Handler) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return self.get_response(request)
        now = time.time()
        session = request.session
        started = session.setdefault("pd_started", now)
        limits = session.get("pd_limits", {})
        max_seconds = min(settings.MAX_SESSION_HOURS, limits.get("max_hours", settings.MAX_SESSION_HOURS)) * 3600
        if now - float(started) > max_seconds:
            logout(request)
            return redirect(settings.LOGIN_URL)
        idle_seconds = (
            min(settings.DEFAULT_IDLE_LOCK_MINUTES, limits.get("idle_minutes", settings.DEFAULT_IDLE_LOCK_MINUTES)) * 60
        )
        last = float(session.get("pd_last_seen", now))
        if now - last > idle_seconds:
            session["pd_locked"] = True
        if session.get("pd_locked") and not request.path.startswith(self.EXEMPT_PREFIXES):
            if request.headers.get("HX-Request") or request.headers.get("Accept", "").startswith("application/json"):
                return JsonResponse({"locked": True}, status=423)
            return redirect(f"{reverse('session-unlock')}?next={request.get_full_path()}")
        # Background polling (e.g. the lock timer) must not count as activity.
        if not request.headers.get("X-PD-Background"):
            session["pd_last_seen"] = now
        return self.get_response(request)


class TenantTransactionMiddleware:
    """Runs each staff request in one transaction with the chosen practice as context.

    The practice comes only from the session (set by the explicit practice switcher) and is
    re-checked against an active membership on every request.
    """

    def __init__(self, get_response: Handler) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        from staff.models import Membership

        user = getattr(request, "user", None)
        user_id = user.pk if user is not None and user.is_authenticated else None
        actor = Actor(
            kind="user" if user_id else "anonymous",
            user_id=user_id,
            label=str(user) if user_id else "",
            ip=client_ip(request),
            device=device_label(request),
            session_key=request.session.session_key or "" if hasattr(request, "session") else "",
        )
        request.membership = None  # type: ignore[attr-defined]
        practice_id: int | None = None
        if getattr(request, "site_kind", "") == "booking":
            practice_id = request.booking_practice_id  # type: ignore[attr-defined]
        elif user_id and hasattr(request, "session"):
            practice_id = request.session.get("pd_practice_id")

        if practice_id and user_id and getattr(request, "site_kind", "") == "staff":
            # Re-check the chosen practice against an active membership on every request.
            with tenant_context(practice_id, user_id=user_id, actor=actor):
                membership = (
                    Membership.objects.select_related("practice", "practice__plan", "permission_set", "user")
                    .filter(user_id=user_id, status=Membership.Status.ACTIVE)
                    .first()
                )
            if membership is None:
                request.session.pop("pd_practice_id", None)
                practice_id = None
                if request.path.startswith("/desk/") and request.path != "/desk/switch/":
                    return redirect("practice-switch")
            else:
                request.membership = membership  # type: ignore[attr-defined]
                request.session["pd_limits"] = {
                    "idle_minutes": membership.practice.idle_lock_minutes,
                    "max_hours": membership.practice.session_max_hours,
                }

        with tenant_context(practice_id, user_id=user_id, actor=actor):
            response = self.get_response(request)
            if response.status_code >= 500:
                from django.db import transaction

                transaction.set_rollback(True)
            return response


class StaffAccessMiddleware:
    """Staff pages need: a signed-in person, a second factor set up, and the confidentiality undertaking."""

    OPEN_PREFIXES = ("/accounts/", "/session/", "/static/", "/invite/", "/legal/", "/healthz", "/verify/", "/webhooks/")

    def __init__(self, get_response: Handler) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        return self.get_response(request)

    def process_view(self, request: HttpRequest, view: Any, args: Any, kwargs: Any) -> HttpResponse | None:
        if getattr(request, "site_kind", "") == "booking":
            # Booking addresses only serve views marked for the public booking page (Phase 3).
            if getattr(view, "booking_public", False) or request.path.startswith("/static/"):
                return None
            from django.http import Http404

            raise Http404
        path = request.path
        if path.startswith(self.OPEN_PREFIXES) or path.startswith("/" + settings.ADMIN_PATH):
            return None
        user = request.user
        if not user.is_authenticated:
            return redirect(f"{settings.LOGIN_URL}?next={path}")
        from accounts.services import has_mfa, needs_confidentiality_acceptance

        if not has_mfa(user):
            return redirect("mfa-required")
        if needs_confidentiality_acceptance(user):
            return redirect(f"{reverse('legal-accept')}?next={path}")
        return None
