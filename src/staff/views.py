"""Staff pages: list, invite, change role, remove; invitation acceptance; MFA reset approvals."""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.contrib.auth import login, password_validation
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from accounts.models import MfaReset, User
from accounts.services import complete_mfa_reset, require_recent_mfa
from audit.services import record
from core.context import Actor, tenant_context
from staff import services
from staff.models import Invitation, Membership
from staff.permissions import Cap, Role


def _membership(request: HttpRequest) -> Membership:
    m = getattr(request, "membership", None)
    if not isinstance(m, Membership):
        raise PermissionDenied
    return m


class InviteForm(forms.Form):
    full_name = forms.CharField(max_length=150, label="Full name")
    email = forms.EmailField(label="Their own email address")
    role = forms.ChoiceField(choices=[c for c in Role.choices if c[0] != Role.OWNER])


def staff_list(request: HttpRequest) -> HttpResponse:
    me = _membership(request)
    services.require(me, Cap.STAFF_MANAGE, action="staff.list")
    members = Membership.objects.select_related("user").order_by("status", "user__full_name")
    invites = Invitation.objects.filter(
        accepted_at__isnull=True, revoked_at__isnull=True, expires_at__gt=timezone.now()
    )
    return render(
        request,
        "staff/list.html",
        {
            "members": members,
            "invites": invites,
            "form": InviteForm(),
            "seats": services.seats_in_use(),
            "plan": me.practice.plan,
            "roles": [c for c in Role.choices if c[0] != Role.OWNER],
        },
    )


@require_POST
@require_recent_mfa("add_staff")
def staff_invite(request: HttpRequest) -> HttpResponse:
    me = _membership(request)
    services.require(me, Cap.STAFF_MANAGE, action="staff.invited")
    form = InviteForm(request.POST)
    if form.is_valid():
        try:
            with transaction.atomic():
                services.invite(
                    practice=me.practice,
                    inviter=me.user,
                    email=form.cleaned_data["email"],
                    full_name=form.cleaned_data["full_name"],
                    role=form.cleaned_data["role"],
                )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, f"Invitation sent to {form.cleaned_data['full_name']}. It expires in 48 hours.")
    else:
        messages.error(request, "Please check the name, email address and role.")
    return redirect("staff-list")


@require_POST
@require_recent_mfa("change_role")
def staff_change_role(request: HttpRequest, public_id: str) -> HttpResponse:
    me = _membership(request)
    target = get_object_or_404(Membership, public_id=public_id)
    try:
        services.change_role(
            actor=me,
            target=target,
            role=request.POST.get("role", ""),
            manager_can_manage_staff=request.POST.get("manager_can_manage_staff") == "on",
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(request, f"{target.user.full_name}'s role was updated.")
    return redirect("staff-list")


@require_POST
@require_recent_mfa("change_role")
def staff_remove(request: HttpRequest, public_id: str) -> HttpResponse:
    me = _membership(request)
    target = get_object_or_404(Membership, public_id=public_id)
    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, "Please give a reason for removing this person.")
        return redirect("staff-list")
    try:
        services.remove_member(actor=me, target=target, reason=reason[:500])
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(
            request, f"{target.user.full_name} was removed and signed out everywhere. Their history is kept."
        )
    return redirect("staff-list")


@require_POST
def invite_revoke(request: HttpRequest, public_id: str) -> HttpResponse:
    me = _membership(request)
    inv = get_object_or_404(Invitation, public_id=public_id, accepted_at__isnull=True)
    services.revoke_invitation(actor=me, inv=inv)
    messages.success(request, "Invitation cancelled.")
    return redirect("staff-list")


class AcceptForm(forms.Form):
    password1 = forms.CharField(
        label="Create a password", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"})
    )
    password2 = forms.CharField(
        label="Repeat the password", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"})
    )

    def __init__(self, *args: object, user: User | None = None, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.user = user

    def clean(self) -> dict[str, object]:
        data = super().clean() or {}
        p1, p2 = data.get("password1"), data.get("password2")
        if p1 and p2 and p1 != p2:
            raise ValidationError("The passwords don't match.")
        if p1:
            password_validation.validate_password(str(p1), self.user)
        return data


@require_http_methods(["GET", "POST"])
def accept_invitation(request: HttpRequest, token: str) -> HttpResponse:
    """Single-use, 48-hour invitation link. New people set a password; existing accounts sign in first."""
    with transaction.atomic():
        inv = services.find_invitation(token)
    if inv is None:
        return render(request, "staff/invite_invalid.html", status=404)
    existing = User.objects.filter(email=inv.email).first()
    actor = Actor(kind="anonymous", label="invitation")

    if existing is not None:
        if not request.user.is_authenticated or request.user.pk != existing.pk:
            messages.info(request, "You already have a PracticeDesk account. Sign in to accept this invitation.")
            return redirect(f"/accounts/login/?next=/invite/{token}/")
        if request.method == "POST":
            try:
                with tenant_context(inv.practice_id, user_id=existing.pk, actor=actor):
                    services.accept_invitation(inv, existing)
            except ValidationError as exc:
                messages.error(request, " ".join(exc.messages))
                return redirect("/desk/")
            request.session["pd_practice_id"] = inv.practice_id
            messages.success(request, f"You've joined {inv.practice.name}.")
            return redirect("/desk/")
        return render(request, "staff/invite_existing.html", {"inv": inv})

    candidate = User(email=inv.email, full_name=inv.full_name)
    form = AcceptForm(request.POST or None, user=candidate)
    if request.method == "POST" and form.is_valid():
        from allauth.account.models import EmailAddress

        try:
            with transaction.atomic():
                user = User.objects.create_user(inv.email, form.cleaned_data["password1"], full_name=inv.full_name)
                EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
                with tenant_context(inv.practice_id, user_id=user.pk, actor=actor):
                    services.accept_invitation(inv, user)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect(request.path)
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        request.session["pd_practice_id"] = inv.practice_id
        return redirect("mfa-required")
    return render(request, "staff/invite_accept.html", {"inv": inv, "form": form})


def mfa_resets(request: HttpRequest) -> HttpResponse:
    me = _membership(request)
    services.require(me, Cap.STAFF_MANAGE, action="mfa.reset_list")
    resets = MfaReset.objects.filter(practice_id=me.practice_id, status=MfaReset.Status.PENDING).select_related("user")
    return render(request, "staff/mfa_resets.html", {"resets": resets})


@require_POST
@require_recent_mfa("change_role")
def mfa_reset_decide(request: HttpRequest, public_id: str) -> HttpResponse:
    me = _membership(request)
    services.require(me, Cap.STAFF_MANAGE, action="mfa.reset")
    if me.role != Role.OWNER:
        raise PermissionDenied  # spec: a verified owner approves MFA resets
    reset = get_object_or_404(MfaReset, public_id=public_id, practice_id=me.practice_id, status=MfaReset.Status.PENDING)
    if not Membership.objects.filter(user=reset.user, status=Membership.Status.ACTIVE).exists():
        raise PermissionDenied
    if reset.user_id == me.user_id:
        messages.error(request, "You can't approve your own reset. Contact RegC support.")
        return redirect("mfa-resets")
    if request.POST.get("decision") == "approve":
        if request.POST.get("confirmed_identity") != "on":
            messages.error(
                request, "Confirm that you checked the person's identity (for example by phone or in person)."
            )
            return redirect("mfa-resets")
        with transaction.atomic():
            complete_mfa_reset(reset, me.user)
        messages.success(
            request, f"{reset.user.full_name} can now sign in with their password and set up a new authenticator."
        )
    else:
        reset.status = MfaReset.Status.REJECTED
        reset.approved_by = me.user
        reset.save(update_fields=["status", "approved_by"])
        record("mfa.reset_rejected", target_type="user", target_id=reset.user.public_id)
        messages.info(request, "Request rejected.")
    return redirect("mfa-resets")
