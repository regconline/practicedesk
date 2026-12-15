"""Staff rules: capabilities, plan limits, invitations, role changes and removal."""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import cast

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import User
from audit.services import record
from core.context import require_practice_id
from notifications.services import queue_email
from practices.models import Practice
from staff.models import Invitation, Membership
from staff.permissions import (
    MANAGER_GRANTABLE,
    OWNER_ONLY,
    PRACTITIONER_ROLES,
    REGISTERED_PRACTITIONER_ONLY,
    ROLE_CAPS,
    Cap,
    Role,
)

INVITE_TTL = timedelta(hours=48)

GENERIC_LOCAL_PARTS = frozenset(
    {
        "info",
        "admin",
        "reception",
        "frontdesk",
        "front.desk",
        "office",
        "practice",
        "clinic",
        "doctor",
        "dr",
        "accounts",
        "billing",
        "hello",
        "contact",
        "enquiries",
        "bookings",
        "support",
        "staff",
        "team",
        "nurse",
    }
)
GENERIC_NAMES = frozenset(
    {"reception", "receptionist", "admin", "doctor", "nurse", "front desk", "staff", "practice", "manager"}
)


def capabilities(membership: Membership) -> frozenset[Cap]:
    if not membership.is_active:
        return frozenset()
    caps = set(ROLE_CAPS.get(membership.role, frozenset()))
    if membership.role == Role.PRACTICE_MANAGER and membership.manager_can_manage_staff:
        caps |= MANAGER_GRANTABLE
    ps = membership.permission_set
    if ps is not None and membership.practice.plan.custom_permission_sets:
        caps |= {Cap(c) for c in ps.capabilities if Cap(c) not in OWNER_ONLY}
    if not membership.is_registered_practitioner:
        caps -= REGISTERED_PRACTITIONER_ONLY
    return frozenset(caps)


def can(membership: Membership | None, cap: Cap) -> bool:
    return membership is not None and cap in capabilities(membership)


def require(membership: Membership | None, cap: Cap, *, action: str = "") -> None:
    if not can(membership, cap):
        record(action or f"permission.{cap.value}", result="denied", role=getattr(membership, "role", ""))
        raise PermissionDenied


@dataclass
class Seats:
    practitioners: int
    others: int


def seats_in_use(include_pending: bool = True) -> Seats:
    require_practice_id()
    active = Membership.objects.filter(status=Membership.Status.ACTIVE)
    # An owner who also consults (always true on Solo) uses a practitioner seat.
    practitioners = active.filter(Q(role__in=PRACTITIONER_ROLES) | Q(role=Role.OWNER, owner_practises=True)).count()
    others = active.exclude(role__in=PRACTITIONER_ROLES).exclude(role=Role.OWNER).count()
    if include_pending:
        pending = Invitation.objects.filter(
            accepted_at__isnull=True, revoked_at__isnull=True, expires_at__gt=timezone.now()
        )
        practitioners += pending.filter(role__in=PRACTITIONER_ROLES).count()
        others += pending.exclude(role__in=PRACTITIONER_ROLES).exclude(role=Role.OWNER).count()
    return Seats(practitioners, others)


def check_plan_allows(practice: Practice, role: str) -> None:
    plan = practice.plan
    seats = seats_in_use()
    if role in PRACTITIONER_ROLES:
        if plan.max_practitioners is not None and seats.practitioners >= plan.max_practitioners:
            raise ValidationError(
                f"Your {plan.name} plan allows {plan.max_practitioners} practitioner(s). Upgrade to add more."
            )
    elif role != Role.OWNER and plan.max_other_staff is not None and seats.others >= plan.max_other_staff:
        raise ValidationError(f"Your {plan.name} plan allows {plan.max_other_staff} other staff login(s).")


def validate_named_person(email: str, full_name: str) -> None:
    """One named account per person: no shared or generic accounts (spec Part 10, control 2)."""
    local = email.split("@", 1)[0].lower()
    if local in GENERIC_LOCAL_PARTS or re.sub(r"[\d._-]+$", "", local) in GENERIC_LOCAL_PARTS:
        raise ValidationError("Use the person's own email address, not a shared one like reception@ or info@.")
    name = " ".join(full_name.lower().split())
    if name in GENERIC_NAMES or len(name.split()) < 2:
        raise ValidationError("Enter the person's full name (first name and surname).")


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@transaction.atomic
def invite(
    *,
    practice: Practice,
    inviter: User,
    email: str,
    full_name: str,
    role: str,
    allow_owner: bool = False,
    owner_practises: bool = False,
) -> tuple[Invitation, str]:
    """Create an invitation and email the single-use link. Returns (invitation, raw token)."""
    email = email.strip().lower()
    full_name = " ".join(full_name.split())
    if role not in Role.values:
        raise ValidationError("Unknown role.")
    if role == Role.OWNER and not allow_owner:
        raise ValidationError("Ownership is transferred by RegC support, not by invitation.")
    validate_named_person(email, full_name)
    if Membership.objects.filter(user__email=email, status=Membership.Status.ACTIVE).exists():
        raise ValidationError("This person already works at this practice.")
    Invitation.objects.filter(email=email, accepted_at__isnull=True, revoked_at__isnull=True).update(
        revoked_at=timezone.now()
    )
    check_plan_allows(practice, role)
    token = secrets.token_urlsafe(32)  # 256 bits
    inv = Invitation.objects.create(
        email=email,
        full_name=full_name,
        role=role,
        token_hash=_hash_token(token),
        owner_practises=owner_practises and role == Role.OWNER,
        expires_at=timezone.now() + INVITE_TTL,
        invited_by=inviter,
    )
    record("staff.invited", target_type="invitation", target_id=inv.public_id, details={"role": role})
    queue_email(
        to=email,
        subject=f"You're invited to {practice.name} on PracticeDesk",
        template="emails/invitation",
        context={
            "name": full_name,
            "practice": practice.name,
            "role": inv.get_role_display(),
            "token": token,
            "inviter": inviter.full_name,
            "expires": timezone.localtime(inv.expires_at),
        },
        practice_id=practice.pk,
    )
    return inv, token


def find_invitation(token: str) -> Invitation | None:
    """Look up an invitation by token, before any practice context exists.

    The token's hash is placed in the transaction setting app.invite_token_hash; the RLS policy on
    invitations lets exactly that row be read. Must run inside a transaction.
    """
    from django.db import connection

    token_hash = _hash_token(token)
    with connection.cursor() as cur:
        cur.execute("SELECT set_config('app.invite_token_hash', %s, true)", [token_hash])
    inv = Invitation.unscoped.select_related("practice", "practice__plan").filter(token_hash=token_hash).first()
    with connection.cursor() as cur:
        cur.execute("SELECT set_config('app.invite_token_hash', '', true)")
    if inv is None or inv.accepted_at or inv.revoked_at or inv.expires_at <= timezone.now():
        return None
    return cast(Invitation, inv)


@transaction.atomic
def accept_invitation(inv: Invitation, user: User) -> Membership:
    """Must run inside tenant_context(inv.practice_id)."""
    if require_practice_id() != inv.practice_id:
        raise PermissionDenied
    inv = Invitation.objects.select_for_update().get(pk=inv.pk)
    if inv.accepted_at or inv.revoked_at or inv.expires_at <= timezone.now():
        raise ValidationError("This invitation has expired or was already used.")
    if user.email != inv.email:
        raise ValidationError("This invitation was sent to a different email address.")
    existing = Membership.objects.filter(user=user).first()
    if existing and existing.is_active:
        raise ValidationError("You already work at this practice.")
    if existing:
        existing.status = Membership.Status.ACTIVE
        existing.role = inv.role
        existing.removed_at = None
        existing.removed_by = None
        existing.save()
        membership = existing
    else:
        membership = Membership.objects.create(user=user, role=inv.role, owner_practises=inv.owner_practises)
    inv.accepted_at = timezone.now()
    inv.accepted_by = user
    inv.save(update_fields=["accepted_at", "accepted_by"])
    record("staff.joined", target_type="membership", target_id=membership.public_id, role=membership.role)
    return cast(Membership, membership)


def change_role(*, actor: Membership, target: Membership, role: str, manager_can_manage_staff: bool = False) -> None:
    # Permission checks run before the transaction so a denied attempt stays in the audit log.
    require(actor, Cap.STAFF_MANAGE, action="staff.role_changed")
    with transaction.atomic():
        _change_role(actor, target, role, manager_can_manage_staff)


def _change_role(actor: Membership, target: Membership, role: str, manager_can_manage_staff: bool) -> None:
    if role not in Role.values or role == Role.OWNER or target.role == Role.OWNER:
        raise ValidationError("The owner role cannot be changed here.")
    if target.pk == actor.pk:
        raise ValidationError("You cannot change your own role.")
    if role != target.role:
        check_plan_allows(target.practice, role)
    old = target.role
    target.role = role
    target.manager_can_manage_staff = manager_can_manage_staff and role == Role.PRACTICE_MANAGER
    target.save(update_fields=["role", "manager_can_manage_staff"])
    record(
        "staff.role_changed",
        target_type="membership",
        target_id=target.public_id,
        details={"from": old, "to": role, "manager_can_manage_staff": target.manager_can_manage_staff},
    )


def remove_member(*, actor: Membership, target: Membership, reason: str) -> None:
    """Ends access at once (every session) and keeps the person's history."""
    require(actor, Cap.STAFF_MANAGE, action="staff.removed")
    with transaction.atomic():
        _remove_member(actor, target, reason)


def _remove_member(actor: Membership, target: Membership, reason: str) -> None:
    from accounts.services import end_all_sessions

    if target.role == Role.OWNER:
        raise ValidationError("The owner cannot be removed. Contact RegC support to transfer ownership.")
    if target.pk == actor.pk:
        raise ValidationError("You cannot remove yourself.")
    target.status = Membership.Status.REMOVED
    target.removed_at = timezone.now()
    target.removed_by = actor.user
    target.save(update_fields=["status", "removed_at", "removed_by"])
    ended = end_all_sessions(target.user)
    record(
        "staff.removed",
        target_type="membership",
        target_id=target.public_id,
        reason=reason,
        details={"sessions_ended": ended},
    )


def revoke_invitation(*, actor: Membership, inv: Invitation) -> None:
    require(actor, Cap.STAFF_MANAGE, action="staff.invite_revoked")
    inv.revoked_at = timezone.now()
    inv.save(update_fields=["revoked_at"])
    record("staff.invite_revoked", target_type="invitation", target_id=inv.public_id)


def notify_owners_of_mfa_request(user: User, reason: str) -> int:
    """A person lost their second factors: create a pending reset for each practice and tell its owners."""
    from accounts.models import MfaReset
    from accounts.views import send_mfa_reset_notice
    from core.context import Actor, tenant_context

    actor = Actor(kind="anonymous", label="lost-authenticator request")
    with tenant_context(None, user_id=user.pk, actor=actor):
        practice_ids = list(
            Membership.unscoped.filter(user=user, status=Membership.Status.ACTIVE).values_list("practice_id", flat=True)
        )
    notified = 0
    for pid in practice_ids:
        with tenant_context(pid, user_id=None, actor=actor):
            practice = Practice.objects.get(pk=pid)
            MfaReset.objects.create(user=user, practice=practice, reason=reason[:500], requested_by=user)
            record("mfa.reset_requested", target_type="user", target_id=user.public_id)
            for owner in Membership.objects.filter(role=Role.OWNER, status=Membership.Status.ACTIVE).select_related(
                "user"
            ):
                if owner.user_id != user.pk:
                    send_mfa_reset_notice(owner.user.email, owner.user.full_name, user.full_name, practice.name)
                    notified += 1
    return notified
