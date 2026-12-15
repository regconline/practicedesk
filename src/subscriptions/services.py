"""RegC billing to practices: monthly count, bill, grace period and pause. Pausing never blocks records or export."""

from __future__ import annotations

import os
import secrets
from datetime import date, timedelta
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from audit.services import record
from core.context import platform_audit_context, tenant_context
from practices.models import Practice
from subscriptions.models import SubscriptionBill, SupportGrant
from subscriptions.pricing import monthly_fee_cents, with_vat_cents

GRACE_DAYS = 14
BILL_DUE_DAYS = 7
MAX_SUPPORT_MINUTES = 60


def month_start(d: date) -> date:
    return d.replace(day=1)


def next_month(d: date) -> date:
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1)


def paid_consultations(practice: Practice, month: date) -> int:
    """Fully paid visit invoices with the service in the month. Quotes, drafts and cancelled ones don't count."""
    from billing.models import Invoice

    with tenant_context(practice.pk):
        qs = Invoice.objects.filter(
            kind="invoice",
            status="paid",
            appointment__isnull=False,
            service_date__gte=month,
            service_date__lt=next_month(month),
        )
        return qs.values("appointment").distinct().count()


@transaction.atomic
def bill_month(practice: Practice, month: date) -> SubscriptionBill | None:
    month = month_start(month)
    existing = SubscriptionBill.objects.filter(practice=practice, month=month).first()
    if existing or practice.plan.is_custom_quote:
        return existing
    if (
        practice.status == Practice.Status.TRIAL
        and practice.trial_ends_on
        and practice.trial_ends_on >= next_month(month)
    ):
        return None
    n = paid_consultations(practice, month)
    fee = monthly_fee_cents(practice.plan, n)
    total = with_vat_cents(practice.plan, fee)
    bill = SubscriptionBill.objects.create(
        practice=practice,
        month=month,
        plan_code=practice.plan.code,
        paid_consultations=n,
        amount_cents=fee,
        vat_cents=total - fee,
        total_cents=total,
        due_on=timezone.localdate() + timedelta(days=BILL_DUE_DAYS),
        status=SubscriptionBill.Status.WAIVED if total == 0 else SubscriptionBill.Status.OPEN,
    )
    with platform_audit_context():
        record(
            "subscription.billed",
            target_type="practice",
            target_id=practice.public_id,
            details={"month": str(month), "count": n, "cents": total},
        )
    return bill


def apply_grace(today: date | None = None) -> list[Practice]:
    """Pause new bookings when a bill is unpaid past grace; resume when settled. Records and export are untouched."""
    today = today or timezone.localdate()
    changed = []
    for practice in Practice.objects.exclude(status=Practice.Status.CANCELLED):
        overdue = SubscriptionBill.objects.filter(
            practice=practice, status=SubscriptionBill.Status.OPEN, due_on__lt=today - timedelta(days=GRACE_DAYS)
        ).exists()
        if overdue and practice.status != Practice.Status.PAUSED:
            practice.status = Practice.Status.PAUSED
            practice.save(update_fields=["status"])
            changed.append(practice)
            with platform_audit_context():
                record("subscription.paused", target_type="practice", target_id=practice.public_id)
        elif not overdue and practice.status == Practice.Status.PAUSED:
            practice.status = Practice.Status.ACTIVE
            practice.save(update_fields=["status"])
            changed.append(practice)
            with platform_audit_context():
                record("subscription.resumed", target_type="practice", target_id=practice.public_id)
    return changed


def regc_paystack_secret() -> str:
    return os.environ.get("REGC_PAYSTACK_SECRET_KEY", "")


def start_bill_payment(bill: SubscriptionBill, email: str, return_url: str) -> str:
    """Pay RegC's bill on RegC's own Paystack account. 'Not connected' until the key is set."""
    secret = regc_paystack_secret()
    if not secret:
        raise ValidationError(
            "Online payment to RegC is not connected yet. Pay by EFT using the reference on your bill."
        )
    from billing.services import _http

    ref = bill.gateway_reference or f"regc-{bill.pk}-{secrets.token_hex(6)}"
    data = _http(
        "POST",
        "https://api.paystack.co/transaction/initialize",
        secret,
        {"email": email, "amount": bill.total_cents, "currency": "ZAR", "reference": ref, "callback_url": return_url},
    )
    bill.gateway_reference = ref
    bill.save(update_fields=["gateway_reference"])
    return str(data["data"]["authorization_url"])


@transaction.atomic
def mark_bill_paid(reference: str, amount_cents: int) -> SubscriptionBill | None:
    bill = SubscriptionBill.objects.select_for_update().filter(gateway_reference=reference).first()
    if bill is None or bill.status == SubscriptionBill.Status.PAID or amount_cents < bill.total_cents:
        return None
    bill.status, bill.paid_at = SubscriptionBill.Status.PAID, timezone.now()
    bill.save(update_fields=["status", "paid_at"])
    with platform_audit_context():
        record("subscription.paid", target_type="practice", target_id=bill.practice.public_id)
    apply_grace()
    return bill


# --- support access -------------------------------------------------------


def request_support(practice: Practice, user: Any, reason: str) -> SupportGrant:
    if not reason.strip():
        raise ValidationError("Say why support needs access.")
    g = SupportGrant.objects.create(practice=practice, requested_by=user, reason=reason[:300])
    from notifications.services import queue_email
    from staff.models import Membership

    with tenant_context(practice.pk):
        owners = list(Membership.objects.filter(role="owner", status="active").select_related("user"))
        for o in owners:
            queue_email(
                to=o.user.email,
                practice_id=practice.pk,
                subject="RegC support is asking for access",
                text=f"RegC support asked to see your practice setup for up to {MAX_SUPPORT_MINUTES} minutes.\n"
                f"Reason: {reason}\n"
                "Approve or ignore it under Settings > Support access. Support never sees patient records.",
            )
        record("support.requested", target_type="support", details={"reason": reason[:300]})
    return g


def approve_support(grant: SupportGrant, owner: Any, minutes: int) -> None:
    if owner.role != "owner":
        raise ValidationError("Only an owner can approve support access.")
    minutes = max(5, min(MAX_SUPPORT_MINUTES, int(minutes)))
    grant.approved_by, grant.approved_at = owner, timezone.now()
    grant.expires_at = grant.approved_at + timedelta(minutes=minutes)
    grant.save(update_fields=["approved_by", "approved_at", "expires_at"])
    record("support.approved", target_type="support", details={"minutes": minutes})


def revoke_support(grant: SupportGrant) -> None:
    grant.revoked_at = timezone.now()
    grant.save(update_fields=["revoked_at"])
    record("support.revoked", target_type="support")


def active_grant(practice_id: int) -> SupportGrant | None:
    for g in SupportGrant.objects.filter(
        practice_id=practice_id, revoked_at__isnull=True, approved_at__isnull=False
    ).order_by("-approved_at")[:3]:
        if g.is_active:
            return g
    return None
