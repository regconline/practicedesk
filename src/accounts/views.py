"""MFA set-up gate, screen unlock, lost-authenticator requests, devices and the confidentiality undertaking."""

from __future__ import annotations

import time

from allauth.mfa.models import Authenticator
from allauth.mfa.totp.internal.auth import TOTP
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods

from accounts.models import KnownDevice, MfaReset, User
from accounts.services import has_mfa
from audit.services import record
from core.middleware import client_ip
from notifications.services import queue_email


def _safe_next(request: HttpRequest, default: str = "/desk/") -> str:
    nxt = request.POST.get("next") or request.GET.get("next") or default
    if url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return nxt
    return default


@login_required
def mfa_required(request: HttpRequest) -> HttpResponse:
    if has_mfa(request.user):  # type: ignore[arg-type]
        return redirect("/desk/")
    return render(request, "accounts/mfa_required.html")


class UnlockForm(forms.Form):
    password = forms.CharField(required=False, widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))
    code = forms.CharField(
        required=False,
        max_length=6,
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code"}),
    )


def _unlock_rate_ok(user_id: int) -> bool:
    key = f"pd:unlock:{user_id}"
    attempts = cache.get(key, 0)
    if attempts >= 5:
        return False
    cache.set(key, attempts + 1, 300)
    return True


@login_required
@require_http_methods(["GET", "POST"])
def session_unlock(request: HttpRequest) -> HttpResponse:
    """Unlock the idle screen with the password or an authenticator code. Five tries per 5 minutes."""
    user: User = request.user  # type: ignore[assignment]
    wants_json = request.headers.get("Accept", "").startswith("application/json")
    form = UnlockForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if not _unlock_rate_ok(user.pk):
            from django.contrib.auth import logout

            record("session.unlock", result="denied", practice_id=None, details={"reason": "too_many_attempts"})
            logout(request)
            return JsonResponse({"signed_out": True}, status=401) if wants_json else redirect("/accounts/login/")
        ok = False
        if form.cleaned_data["password"]:
            ok = user.check_password(form.cleaned_data["password"])
        elif form.cleaned_data["code"]:
            totp = Authenticator.objects.filter(user=user, type=Authenticator.Type.TOTP).first()
            ok = bool(totp and TOTP(totp).validate_code(form.cleaned_data["code"]))
        if ok:
            request.session["pd_locked"] = False
            request.session["pd_last_seen"] = time.time()
            cache.delete(f"pd:unlock:{user.pk}")
            record("session.unlock", practice_id=None)
            return JsonResponse({"ok": True}) if wants_json else redirect(_safe_next(request))
        record("session.unlock", result="denied", practice_id=None)
        if wants_json:
            return JsonResponse({"ok": False, "error": "That didn't match. Try again."}, status=400)
        messages.error(request, "That didn't match. Try again.")
    return render(request, "accounts/unlock.html", {"form": form, "next": _safe_next(request)})


@login_required
def session_lock(request: HttpRequest) -> HttpResponse:
    """Called by the page's idle timer so the server agrees the screen is locked."""
    if request.method == "POST":
        request.session["pd_locked"] = True
    return JsonResponse({"locked": bool(request.session.get("pd_locked"))})


class LostFactorForm(forms.Form):
    email = forms.EmailField()
    reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), max_length=500)


@require_http_methods(["GET", "POST"])
def lost_authenticator(request: HttpRequest) -> HttpResponse:
    """Ask for a reset of your second factors. Same answer whether or not the address has an account."""
    form = LostFactorForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        key = f"pd:lost:{client_ip(request)}"
        count = cache.get(key, 0)
        if count < 5:
            cache.set(key, count + 1, 3600)
            user = User.objects.filter(email=form.cleaned_data["email"].lower(), is_active=True).first()
            if user is not None and not MfaReset.objects.filter(user=user, status=MfaReset.Status.PENDING).exists():
                from staff.services import notify_owners_of_mfa_request

                notify_owners_of_mfa_request(user, form.cleaned_data["reason"])
        return render(request, "accounts/lost_authenticator_done.html")
    return render(request, "accounts/lost_authenticator.html", {"form": form})


@login_required
def devices(request: HttpRequest) -> HttpResponse:
    return render(
        request,
        "accounts/security.html",
        {
            "devices": KnownDevice.objects.filter(user_id=int(request.user.pk or 0)).order_by("-last_seen"),
            "authenticators": Authenticator.objects.filter(user_id=request.user.pk),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def legal_accept(request: HttpRequest) -> HttpResponse:
    from platform_admin.models import LegalAcceptance, LegalDocument

    doc = LegalDocument.objects.filter(kind=LegalDocument.Kind.CONFIDENTIALITY, is_current=True).first()
    if doc is None:
        return redirect(_safe_next(request))
    if request.method == "POST" and request.POST.get("agree") == "yes":
        LegalAcceptance.objects.get_or_create(
            user_id=int(request.user.pk or 0), document=doc, defaults={"ip": client_ip(request) or None}
        )
        record("legal.accepted", practice_id=None, target_type="legal_document", target_id=f"{doc.kind}:{doc.version}")
        return redirect(_safe_next(request))
    return render(request, "accounts/legal_accept.html", {"doc": doc, "next": _safe_next(request)})


def send_mfa_reset_notice(owner_email: str, owner_name: str, staff_name: str, practice_name: str) -> None:
    queue_email(
        to=owner_email,
        subject="A staff member needs their sign-in methods reset",
        template="emails/mfa_reset_request",
        context={"owner": owner_name, "staff": staff_name, "practice": practice_name},
    )
