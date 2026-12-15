"""RegC console screens that work across practices, one practice context at a time.

They show account information only (practitioner registrations), never patient records.
"""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse

from core.context import Actor, tenant_context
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
