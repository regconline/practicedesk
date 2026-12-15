"""RegC console screens that work across practices, one practice context at a time.

They show account information only (practitioner registrations), never patient records.
"""

from __future__ import annotations

import os

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse

from core.context import Actor, platform_audit_context, tenant_context
from practices.models import Practice, PractitionerProfile, RegistrationCheck
from practices.setup import verifier_for


def _actor(request: HttpRequest) -> Actor:
    return Actor(kind="support", user_id=request.user.pk, label=f"RegC: {request.user}")


def registrations(request: HttpRequest) -> HttpResponse:
    rows = []
    for practice in Practice.objects.exclude(status=Practice.Status.CANCELLED).order_by("name"):
        with tenant_context(practice.pk, user_id=request.user.pk, actor=_actor(request)):
            for p in PractitionerProfile.objects.prefetch_related("checks"):
                c = p.latest_check
                rows.append({"practice": practice, "profile": p, "check": c, "verified": p.is_verified})
    rows.sort(key=lambda r: (r["verified"], r["practice"].name))
    from django.contrib import admin as _admin  # noqa: F401

    from platform_admin.admin import console

    return TemplateResponse(
        request,
        "platform_admin/registrations.html",
        {**console.each_context(request), "rows": rows, "title": "Registration checks"},
    )


class CheckForm(forms.Form):
    status = forms.ChoiceField(choices=RegistrationCheck.Status.choices)
    evidence = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Name, number, profession and status as shown on the public register, and the date you looked.",
    )
    identity_confirmed = forms.BooleanField(required=False, label="Identity confirmed by ID check and live video call")


def registration_check(request: HttpRequest, practice_id: str, profile_id: str) -> HttpResponse:
    from platform_admin.admin import console

    practice = get_object_or_404(Practice, public_id=practice_id)
    form = CheckForm(request.POST or None)
    with tenant_context(practice.pk, user_id=request.user.pk, actor=_actor(request)):
        profile = get_object_or_404(PractitionerProfile, public_id=profile_id)
        if request.method == "POST" and form.is_valid():
            try:
                verifier_for(profile.council).record(
                    profile,
                    status=form.cleaned_data["status"],
                    evidence=form.cleaned_data["evidence"],
                    identity_confirmed=form.cleaned_data["identity_confirmed"],
                    checker=request.user,  # type: ignore[arg-type]
                )
            except ValidationError as exc:
                messages.error(request, " ".join(exc.messages))
            else:
                messages.success(request, "Check recorded.")
                return redirect("console:registrations")
        return TemplateResponse(
            request,
            "platform_admin/registration_check.html",
            {
                **console.each_context(request),
                "form": form,
                "profile": profile,
                "practice": practice,
                "checks": list(profile.checks.order_by("-checked_at")),
                "title": f"Check {profile.registered_name}",
            },
        )


def health(request: HttpRequest) -> HttpResponse:
    """Platform health: database, outbox, audit checkpoints, adapters. No patient data."""
    from datetime import timedelta

    from django.conf import settings
    from django.db import connection
    from django.utils import timezone

    from audit.models import Checkpoint
    from notifications.models import OutboxMessage
    from platform_admin.admin import console
    from privacy.services import register_problems

    checks: list[dict[str, object]] = []
    try:
        with connection.cursor() as c:
            c.execute("SELECT 1")
        checks.append({"name": "Database", "ok": True, "detail": connection.vendor})
    except Exception as exc:  # pragma: no cover - shown, not hidden
        checks.append({"name": "Database", "ok": False, "detail": type(exc).__name__})
    backlog = OutboxMessage.objects.filter(status__in=["pending", "failed"]).count()
    failed = OutboxMessage.objects.filter(status="dead", created_at__gte=timezone.now() - timedelta(days=1)).count()
    checks.append(
        {
            "name": "Email outbox",
            "ok": backlog < 200 and failed == 0,
            "detail": f"{backlog} waiting, {failed} given up in 24h",
        }
    )
    with platform_audit_context():
        last = Checkpoint.objects.order_by("-day").first()
    stale = last is None or last.day < timezone.localdate() - timedelta(days=2)
    checks.append({"name": "Audit checkpoints", "ok": not stale, "detail": f"last {last.day}" if last else "none yet"})
    checks.append(
        {
            "name": "Key adapter",
            "ok": True,
            "detail": "Key Vault" if getattr(settings, "AZURE_KEY_VAULT_URL", "") else "Local (development only)",
        }
    )
    problems = register_problems()
    checks.append({"name": "Processing register", "ok": not problems, "detail": "; ".join(problems[:3]) or "complete"})
    checks.append(
        {
            "name": "Video",
            "ok": True,
            "detail": "Peer-to-peer WebRTC with TURN"
            if os.environ.get("TURN_URLS")
            else "Peer-to-peer WebRTC, no TURN configured",
        }
    )
    return TemplateResponse(
        request,
        "platform_admin/health.html",
        {**console.each_context(request), "checks": checks, "title": "Platform health"},
    )


class SupportForm(forms.Form):
    reason = forms.CharField(max_length=300)


def support(request: HttpRequest, practice_id: str) -> HttpResponse:
    """Ask a practice for access, or (with an approved grant) see its setup. Never clinical or billing records."""
    from platform_admin.admin import console
    from practices.models import Service
    from staff.models import Membership
    from subscriptions import services as subs

    practice = get_object_or_404(Practice, public_id=practice_id)
    form = SupportForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with tenant_context(practice.pk, user_id=request.user.pk, actor=_actor(request)):
            subs.request_support(practice, request.user, form.cleaned_data["reason"])
        messages.success(request, "Request sent to the practice owner.")
        return redirect(request.path)
    grant = subs.active_grant(practice.pk)
    data = None
    if grant:
        with tenant_context(practice.pk, user_id=request.user.pk, actor=_actor(request)):
            from audit.services import record

            record("support.viewed_setup", target_type="practice", target_id=practice.public_id)
            data = {
                "services": list(Service.objects.values_list("name", "duration_minutes", "is_active")),
                "staff": [(mm.get_role_display(), mm.status) for mm in Membership.objects.all()],
                "hosts": list(practice.hosts.values_list("hostname", "verified_at")),
                "mode": practice.get_mode_display(),
            }
    return TemplateResponse(
        request,
        "platform_admin/support.html",
        {
            **console.each_context(request),
            "practice": practice,
            "grant": grant,
            "data": data,
            "form": form,
            "title": f"Support: {practice.name}",
        },
    )


def run_billing(request: HttpRequest) -> HttpResponse:
    from datetime import timedelta

    from django.utils import timezone

    from platform_admin.admin import console
    from subscriptions import services as subs
    from subscriptions.models import SubscriptionBill

    if request.method == "POST":
        last_month = subs.month_start(subs.month_start(timezone.localdate()) - timedelta(days=1))
        made = [
            b
            for p in Practice.objects.exclude(status=Practice.Status.CANCELLED)
            if (b := subs.bill_month(p, last_month))
        ]
        subs.apply_grace()
        messages.success(request, f"{len(made)} bill(s) for {last_month:%B %Y}.")
        return redirect(request.path)
    return TemplateResponse(
        request,
        "platform_admin/billing.html",
        {
            **console.each_context(request),
            "title": "Monthly billing",
            "bills": SubscriptionBill.objects.select_related("practice")[:100],
        },
    )
