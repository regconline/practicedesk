"""Desk home, explicit practice switching and practice security settings."""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from audit.services import record
from core.context import tenant_context
from practices.models import Practice
from staff.models import Membership
from staff.permissions import Cap
from staff.services import require, seats_in_use


def my_memberships(user_id: int) -> list[Membership]:
    """Active memberships across practices. RLS allows a person to read only their own."""
    with tenant_context(None, user_id=user_id):
        return list(
            Membership.unscoped.filter(user_id=user_id, status=Membership.Status.ACTIVE)
            .select_related("practice")
            .order_by("practice__name")
        )


@login_required
def desk_home(request: HttpRequest) -> HttpResponse:
    membership = getattr(request, "membership", None)
    if membership is None:
        mine = my_memberships(int(request.user.pk or 0))
        if len(mine) == 1:
            request.session["pd_practice_id"] = mine[0].practice_id
            return redirect("desk-home")
        return redirect("practice-switch")
    return render(
        request, "practices/home.html", {"seats": seats_in_use(include_pending=False), "plan": membership.practice.plan}
    )


@login_required
@require_http_methods(["GET", "POST"])
def practice_switch(request: HttpRequest) -> HttpResponse:
    mine = my_memberships(int(request.user.pk or 0))
    if request.method == "POST":
        wanted = request.POST.get("practice")
        chosen = next((m for m in mine if str(m.practice.public_id) == wanted), None)
        if chosen is None:
            raise PermissionDenied
        request.session["pd_practice_id"] = chosen.practice_id
        with tenant_context(chosen.practice_id, user_id=request.user.pk):
            record("practice.switched", target_type="practice", target_id=chosen.practice.public_id, role=chosen.role)
        messages.success(request, f"You're now working in {chosen.practice.name}.")
        return redirect("desk-home")
    return render(request, "practices/switch.html", {"memberships": mine})


class SecuritySettingsForm(forms.ModelForm):  # type: ignore[type-arg]
    class Meta:
        model = Practice
        fields = ["idle_lock_minutes", "session_max_hours"]
        labels = {
            "idle_lock_minutes": "Lock the screen after (minutes idle)",
            "session_max_hours": "Sign everyone out after (hours)",
        }


@require_http_methods(["GET", "POST"])
def security_settings(request: HttpRequest) -> HttpResponse:
    membership = getattr(request, "membership", None)
    require(membership, Cap.SECURITY_SETTINGS, action="settings.security")
    if membership is None:  # pragma: no cover - require() already refused
        raise PermissionDenied
    practice = Practice.objects.get(pk=membership.practice_id)
    form = SecuritySettingsForm(request.POST or None, instance=practice)
    if request.method == "POST" and form.is_valid():
        changed = {f: form.cleaned_data[f] for f in form.changed_data}
        form.save()
        record("settings.security_changed", target_type="practice", target_id=practice.public_id, details=changed)
        messages.success(request, "Security settings saved. They apply from each person's next page.")
        return redirect("security-settings")
    return render(request, "practices/security_settings.html", {"form": form})
