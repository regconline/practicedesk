"""Creating a practice (RegC admin) and its owner invitation."""

from __future__ import annotations

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from audit.services import record
from core.context import Actor, tenant_context
from practices.models import RESERVED_SLUGS, Practice
from staff.permissions import Role
from staff.services import invite
from subscriptions.models import Plan


@transaction.atomic
def create_practice(
    *,
    name: str,
    slug: str,
    plan: Plan,
    owner_name: str,
    owner_email: str,
    owner_practises: bool,
    created_by: User,
) -> tuple[Practice, str]:
    """Create the practice and email its owner a 48-hour invitation. Returns (practice, raw token)."""
    slug = slug.strip().lower()
    if slug in RESERVED_SLUGS:
        raise ValidationError("That web address is reserved. Choose another.")
    if not plan.is_active:
        raise ValidationError("That plan is not available for new practices.")
    practice = Practice(
        name=name.strip(),
        slug=slug,
        plan=plan,
        status=Practice.Status.TRIAL if plan.trial_days else Practice.Status.ACTIVE,
        trial_ends_on=(timezone.localdate() + timedelta(days=plan.trial_days)) if plan.trial_days else None,
        created_by=created_by,
    )
    practice.full_clean()
    practice.save()
    actor = Actor(kind="support", user_id=created_by.pk, label=f"RegC: {created_by.full_name}")
    with tenant_context(practice.pk, user_id=created_by.pk, actor=actor):
        record("practice.created", target_type="practice", target_id=practice.public_id, details={"plan": plan.code})
        _, token = invite(
            practice=practice,
            inviter=created_by,
            email=owner_email,
            full_name=owner_name,
            role=Role.OWNER,
            allow_owner=True,
            owner_practises=owner_practises or plan.max_practitioners == 1,
        )
    return practice, token
