"""Billing rules. All amounts are Decimal rounded half-up to the cent."""

from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import secrets
import time
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from accounts.models import User
from audit.services import record
from billing.models import (
    ZERO,
    Allocation,
    CashUp,
    CreditNote,
    GatewayAccount,
    Invoice,
    InvoiceLine,
    NumberSequence,
    OnlinePayment,
    OnlineReference,
    Payment,
)
from bookings.slots import TZ
from practices.models import Practice

CENT = Decimal("0.01")


def money(v: Any) -> Decimal:
    return Decimal(str(v)).quantize(CENT, rounding=ROUND_HALF_UP)


def next_number(kind: str) -> str:
    with transaction.atomic():
        seq, _ = NumberSequence.objects.get_or_create(kind=kind)
        seq = NumberSequence.objects.select_for_update().get(pk=seq.pk)
        n = seq.next_number
        seq.next_number = n + 1
        seq.save(update_fields=["next_number"])
    return f"{kind}{n:06d}"


def recalculate(inv: Invoice) -> None:
    """VAT is worked out on the invoice subtotal, once, so lines and totals always agree to the cent."""
    if inv.is_locked:
        raise ValidationError("Issued invoices are locked. Use a credit note to correct them.")
    subtotal = ZERO
    for line in inv.lines.all():
        line.line_total = money(money(line.quantity) * money(line.unit_price) - money(line.discount))
        if line.line_total < 0:
            raise ValidationError("A discount can't be more than the line amount.")
        line.save(update_fields=["line_total"])
        subtotal += line.line_total
    inv.subtotal = money(subtotal)
    inv.vat = money(inv.subtotal * inv.vat_rate / 100)
    inv.total = money(inv.subtotal + inv.vat)
    inv.save(update_fields=["subtotal", "vat", "total"])


def create_invoice(
    *,
    patient: Any,
    user: User,
    practice: Practice,
    kind: str = Invoice.Kind.INVOICE,
    appointment: Any = None,
    practitioner: Any = None,
    service_date: date | None = None,
) -> Invoice:
    inv: Invoice = Invoice.objects.create(
        kind=kind,
        patient=patient,
        appointment=appointment,
        practitioner=practitioner or (appointment.practitioner if appointment else None),
        service_date=service_date
        or (timezone.localtime(appointment.starts_at, TZ).date() if appointment else timezone.localdate()),
        vat_rate=practice.vat_rate_percent if practice.vat_registered else ZERO,
        created_by=user,
    )
    if appointment is not None and appointment.medical_aid_id:
        aid = appointment.medical_aid
        inv.bill_medical_aid = True
        inv.scheme_name, inv.scheme_plan = aid.scheme_name, aid.plan
        inv.membership_number, inv.dependant_code, inv.main_member_name = (
            aid.membership_number,
            aid.dependant_code,
            aid.main_member_name,
        )
        inv.authorisation_number = appointment.cover_reference
        inv.save()
    if appointment is not None and appointment.service.price is not None:
        add_line(
            inv,
            code=appointment.service.code,
            description=appointment.service.name,
            unit_price=appointment.service.price,
        )
    record("invoice.created", target_type="invoice", target_id=inv.public_id, patient_ref=patient.public_id)
    return inv


def add_line(
    inv: Invoice,
    *,
    description: str,
    unit_price: Any,
    quantity: Any = 1,
    discount: Any = 0,
    code: str = "",
    icd10: str = "",
) -> InvoiceLine:
    if inv.is_locked:
        raise ValidationError("Issued invoices are locked.")
    if money(unit_price) < 0 or money(quantity) <= 0:
        raise ValidationError("Use a positive quantity and price; use a credit note for refunds.")
    line: InvoiceLine = InvoiceLine.objects.create(
        invoice=inv,
        code=code[:20],
        description=description[:200],
        icd10=icd10[:40],
        quantity=money(quantity),
        unit_price=money(unit_price),
        discount=money(discount),
    )
    recalculate(inv)
    return line


def claim_problems(inv: Invoice) -> list[str]:
    """Missing-information check before a claim-ready document is issued. Does not guarantee payment."""
    from practices.models import Practice

    practice = Practice.objects.get(pk=inv.practice_id)
    checks = {
        "practice number": practice.practice_number,
        "practitioner": inv.practitioner_id,
        "practitioner registration number": inv.practitioner.registration_number if inv.practitioner else "",
        "scheme": inv.scheme_name,
        "membership number": inv.membership_number,
        "patient date of birth": inv.patient.date_of_birth,
        "ICD-10 code": inv.icd10_codes,
        "service date": inv.service_date,
    }
    problems = [f"Missing {k}" for k, v in checks.items() if not v]
    if not inv.lines.exists():
        problems.append("No invoice lines")
    if any(not line.code for line in inv.lines.all()):
        problems.append("Every line needs the practice's code")
    return problems


@transaction.atomic
def issue(inv: Invoice, user: User) -> None:
    inv = Invoice.objects.select_for_update().get(pk=inv.pk)
    if inv.is_locked:
        raise ValidationError("Already issued.")
    recalculate(inv)
    if inv.total <= 0:
        raise ValidationError("An invoice needs at least one line with an amount.")
    if inv.bill_medical_aid:
        problems = claim_problems(inv)
        if problems:
            raise ValidationError(problems)
    practice = Practice.objects.get(pk=inv.practice_id)
    inv.number = next_number("QUO" if inv.kind == Invoice.Kind.QUOTE else "INV")
    inv.status = Invoice.Status.ISSUED
    inv.issued_at = timezone.now()
    inv.due_on = inv.service_date + timedelta(days=practice.invoice_due_days)
    inv.save()
    record(
        "invoice.issued",
        target_type="invoice",
        target_id=inv.public_id,
        patient_ref=inv.patient.public_id,
        details={"total": str(inv.total)},
    )


def _refresh_status(inv: Invoice) -> None:
    if inv.kind == Invoice.Kind.QUOTE:
        return
    if inv.credited >= inv.total and inv.total > 0:
        inv.status = Invoice.Status.CREDITED
    elif inv.balance <= 0:
        inv.status = Invoice.Status.PAID
    elif inv.paid > 0 or inv.credited > 0:
        inv.status = Invoice.Status.PART_PAID
    else:
        inv.status = Invoice.Status.ISSUED
    inv.save(update_fields=["status"])


@transaction.atomic
def record_payment(
    *,
    patient: Any,
    method: str,
    amount: Any,
    user: User | None,
    allocations: list[tuple[Invoice, Any]] | None = None,
    reference: str = "",
    provider_reference: str | None = None,
    is_deposit: bool = False,
    received_at: datetime | None = None,
) -> Payment:
    """Record money received and allocate it to invoices (part, split and over-payments as a credit on account)."""
    amount = money(amount)
    if amount <= 0:
        raise ValidationError("Payments must be more than zero. Use a refund for money paid back.")
    if provider_reference and Payment.objects.filter(provider_reference=provider_reference).exists():
        result: Payment = Payment.objects.get(
            provider_reference=provider_reference
        )  # repeated webhook: no double count
        return result
    pay: Payment = Payment.objects.create(
        patient=patient,
        method=method,
        amount=amount,
        reference=reference[:80],
        provider_reference=provider_reference,
        receipt_number=next_number("RCT"),
        received_at=received_at or timezone.now(),
        received_by=user,
        is_deposit=is_deposit,
    )
    allocated = ZERO
    for inv, part in allocations or []:
        part = money(part)
        inv = Invoice.objects.select_for_update().get(pk=inv.pk)
        if inv.kind != Invoice.Kind.INVOICE or not inv.is_locked:
            raise ValidationError("Payments can only go to issued invoices.")
        if part <= 0 or part > inv.balance:
            raise ValidationError(f"Allocation to {inv.number} must be between R0.01 and its balance R{inv.balance}.")
        allocated += part
        if allocated > amount:
            raise ValidationError("You allocated more than was paid.")
        Allocation.objects.create(payment=pay, invoice=inv, amount=part)
        inv.paid = money(inv.paid + part)
        inv.save(update_fields=["paid"])
        _refresh_status(inv)
    record(
        "payment.recorded",
        target_type="payment",
        target_id=pay.public_id,
        patient_ref=patient.public_id,
        details={"method": method, "amount": str(amount), "allocated": str(allocated)},
    )
    return pay


def unallocated_credit(patient: Any) -> Decimal:
    paid = Payment.objects.filter(patient=patient).aggregate(s=Sum("amount"))["s"] or ZERO
    alloc = Allocation.objects.filter(payment__patient=patient).aggregate(s=Sum("amount"))["s"] or ZERO
    return money(paid - alloc)


@transaction.atomic
def refund(*, patient: Any, method: str, amount: Any, user: User, reason: str) -> Payment:
    amount = money(amount)
    if amount <= 0:
        raise ValidationError("Refund amount must be more than zero.")
    if amount > unallocated_credit(patient):
        raise ValidationError("You can only refund money held as credit. Credit the invoice first.")
    pay: Payment = Payment.objects.create(
        patient=patient,
        method=method,
        amount=-amount,
        is_refund=True,
        reference=reason[:80],
        receipt_number=next_number("RCT"),
        received_at=timezone.now(),
        received_by=user,
    )
    record(
        "payment.refunded",
        target_type="payment",
        target_id=pay.public_id,
        patient_ref=patient.public_id,
        details={"amount": str(amount)},
    )
    return pay


@transaction.atomic
def credit(inv: Invoice, amount: Any, reason: str, user: User) -> CreditNote:
    amount = money(amount)
    inv = Invoice.objects.select_for_update().get(pk=inv.pk)
    if not inv.is_locked or inv.kind != Invoice.Kind.INVOICE:
        raise ValidationError("Only issued invoices can be credited. Edit the draft instead.")
    if amount <= 0 or amount > inv.total - inv.credited:
        raise ValidationError(f"The credit must be between R0.01 and R{money(inv.total - inv.credited)}.")
    if not reason.strip():
        raise ValidationError("Give a reason for the credit note.")
    note: CreditNote = CreditNote.objects.create(
        invoice=inv, number=next_number("CRN"), amount=amount, reason=reason[:300], issued_by=user
    )
    inv.credited = money(inv.credited + amount)
    # A credit below what was already paid leaves money on account; un-allocate the excess.
    overpaid = money(inv.paid + inv.credited - inv.total)
    if overpaid > 0:
        for alloc in Allocation.objects.filter(invoice=inv).order_by("-id"):
            take = min(alloc.amount, overpaid)
            alloc.amount = money(alloc.amount - take)
            alloc.save(update_fields=["amount"])
            inv.paid = money(inv.paid - take)
            overpaid = money(overpaid - take)
            if overpaid <= 0:
                break
    inv.save(update_fields=["credited", "paid"])
    _refresh_status(inv)
    record(
        "invoice.credited",
        target_type="invoice",
        target_id=inv.public_id,
        reason=reason,
        details={"amount": str(amount)},
    )
    return note


@transaction.atomic
def update_claim(
    inv: Invoice,
    status: str,
    *,
    reference: str = "",
    notes: str = "",
    scheme_paid: Any = None,
    user: User | None = None,
) -> None:
    """Track the claim the practice submitted elsewhere. A scheme payment is recorded as a medical aid payment."""
    if not inv.bill_medical_aid:
        raise ValidationError("This invoice isn't billed to a medical aid.")
    if status not in Invoice.Claim.values:
        raise ValidationError("Unknown claim status.")
    inv.claim_status = status
    inv.claim_reference = reference[:60] or inv.claim_reference
    inv.claim_notes = notes[:300]
    inv.claim_updated_on = timezone.localdate()
    inv.save()
    if scheme_paid is not None and money(scheme_paid) > 0:
        record_payment(
            patient=inv.patient,
            method=Payment.Method.MEDICAL_AID,
            amount=scheme_paid,
            user=user,
            allocations=[(inv, scheme_paid)],
            reference=f"Scheme {reference}"[:80],
        )
    record("claim.updated", target_type="invoice", target_id=inv.public_id, details={"status": status})


@transaction.atomic
def move_balance_to_patient(inv: Invoice, user: User) -> Decimal:
    """After the scheme paid part, the patient owes the rest. The invoice is now the patient's to settle."""
    inv = Invoice.objects.select_for_update().get(pk=inv.pk)
    balance = inv.balance
    if balance <= 0:
        raise ValidationError("Nothing left to move.")
    inv.moved_to_patient = balance
    inv.claim_status = Invoice.Claim.PATIENT_TO_PAY
    inv.claim_updated_on = timezone.localdate()
    inv.save()
    record("claim.moved_to_patient", target_type="invoice", target_id=inv.public_id, details={"amount": str(balance)})
    return balance


def claim_csv(invoices: list[Invoice]) -> str:
    from audit.views import safe_cell
    from practices.models import Practice

    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(
        [
            "invoice",
            "service_date",
            "practice_number",
            "practitioner",
            "registration",
            "patient",
            "date_of_birth",
            "scheme",
            "plan",
            "membership_number",
            "dependant_code",
            "main_member",
            "authorisation",
            "icd10",
            "code",
            "description",
            "quantity",
            "amount",
            "total",
        ]
    )
    for inv in invoices:
        pn = Practice.objects.get(pk=inv.practice_id).practice_number
        for line in inv.lines.all():
            w.writerow(
                [
                    safe_cell(x)
                    for x in (
                        inv.number,
                        inv.service_date,
                        pn,
                        inv.practitioner,
                        inv.practitioner.registration_number if inv.practitioner else "",
                        inv.patient.full_name,
                        inv.patient.date_of_birth,
                        inv.scheme_name,
                        inv.scheme_plan,
                        inv.membership_number,
                        inv.dependant_code,
                        inv.main_member_name,
                        inv.authorisation_number,
                        line.icd10 or inv.icd10_codes,
                        line.code,
                        line.description,
                        line.quantity,
                        line.line_total,
                        inv.total,
                    )
                ]
            )
    return out.getvalue()


# ---------- Reporting helpers ----------


def income_received(start: date, end: date) -> Decimal:
    lo = datetime.combine(start, datetime.min.time(), tzinfo=TZ)
    hi = datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=TZ)
    return money(
        Payment.objects.filter(received_at__gte=lo, received_at__lt=hi).aggregate(s=Sum("amount"))["s"] or ZERO
    )


def unpaid_total() -> Decimal:
    return money(
        sum((i.balance for i in Invoice.objects.filter(kind="invoice", status__in=["issued", "part_paid"])), ZERO)
    )


AGE_BUCKETS = (("current", 0, 29), ("30", 30, 59), ("60", 60, 89), ("90", 90, 119), ("120+", 120, 10**6))


def ageing(today: date | None = None) -> dict[str, Any]:
    today = today or timezone.localdate()
    buckets: dict[str, Decimal] = {b[0]: ZERO for b in AGE_BUCKETS}
    rows = []
    for inv in Invoice.objects.filter(kind="invoice", status__in=["issued", "part_paid"]).select_related("patient"):
        age = (today - (inv.due_on or inv.service_date)).days
        name = next(b[0] for b in AGE_BUCKETS if b[1] <= max(age, 0) <= b[2])
        buckets[name] = money(buckets[name] + inv.balance)
        rows.append((inv, name, age))
    return {"buckets": buckets, "rows": rows, "total": money(sum(buckets.values(), ZERO))}


def cash_up_expected(day: date) -> dict[tuple[int | None, str], Decimal]:
    lo = datetime.combine(day, datetime.min.time(), tzinfo=TZ)
    totals: dict[tuple[int | None, str], Decimal] = defaultdict(lambda: ZERO)
    for p in Payment.objects.filter(received_at__gte=lo, received_at__lt=lo + timedelta(days=1)):
        totals[(p.received_by_id, p.method)] = money(totals[(p.received_by_id, p.method)] + p.amount)
    return dict(totals)


@transaction.atomic
def close_cash_up(day: date, staff: Any, method: str, declared: Any, reason: str = "") -> CashUp:
    expected = cash_up_expected(day).get((staff.user_id, method), ZERO)
    declared = money(declared)
    if declared != expected and not reason.strip():
        raise ValidationError(f"Expected R{expected}, declared R{declared}. Explain the difference.")
    c: CashUp = CashUp.objects.create(
        day=day, staff=staff, method=method, expected=expected, declared=declared, difference_reason=reason[:300]
    )
    record(
        "cashup.closed",
        target_type="cashup",
        target_id=c.public_id,
        details={"method": method, "difference": str(c.difference)},
    )
    return c


def statement(patient: Any) -> dict[str, Any]:
    invoices = list(
        Invoice.objects.filter(patient=patient, kind="invoice").exclude(status="draft").order_by("issued_at")
    )
    payments = list(Payment.objects.filter(patient=patient).order_by("received_at"))
    owed = money(sum((i.balance for i in invoices), ZERO))
    return {"invoices": invoices, "payments": payments, "owed": owed, "credit": unallocated_credit(patient)}


# ---------- Online payments (the practice's own account) ----------


class GatewayError(Exception):
    pass


def _http(method: str, url: str, secret: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    if not url.startswith("https://"):
        raise GatewayError("Insecure URL")
    req = urllib.request.Request(  # noqa: S310 - https only, checked above
        url,
        data=json.dumps(body).encode() if body else None,
        method=method,
        headers={"Authorization": f"Bearer {secret}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310  # nosec B310
            return dict(json.loads(r.read() or b"{}"))
    except OSError as exc:
        raise GatewayError("Could not reach the payment provider.") from exc


def start_online_payment(inv: Invoice, *, email: str, return_url: str) -> str:
    """Returns the provider's hosted payment page URL."""
    acct = GatewayAccount.objects.filter(is_active=True).first()
    if acct is None:
        raise GatewayError("Online payments are not connected for this practice.")
    if inv.balance <= 0 or not inv.is_locked:
        raise GatewayError("Nothing to pay.")
    reference = f"PD{inv.practice_id}-{secrets.token_hex(8)}"
    cents = int(inv.balance * 100)
    if acct.provider == GatewayAccount.Provider.PAYSTACK:
        data = _http(
            "POST",
            "https://api.paystack.co/transaction/initialize",
            acct.secret_key,
            {"email": email, "amount": cents, "currency": "ZAR", "reference": reference, "callback_url": return_url},
        )
        url = str(data.get("data", {}).get("authorization_url", ""))
    else:
        data = _http(
            "POST",
            "https://payments.yoco.com/api/checkouts",
            acct.secret_key,
            {
                "amount": cents,
                "currency": "ZAR",
                "successUrl": return_url,
                "cancelUrl": return_url,
                "failureUrl": return_url,
                "externalId": reference,
                "metadata": {"reference": reference},
            },
        )
        url = str(data.get("redirectUrl", ""))
    if not url:
        raise GatewayError("The provider did not return a payment page.")
    OnlinePayment.objects.create(invoice=inv, provider=acct.provider, reference=reference, amount=inv.balance)
    OnlineReference.objects.create(reference=reference, practice_id=inv.practice_id, provider=acct.provider)
    record(
        "payment.online_started", target_type="invoice", target_id=inv.public_id, details={"provider": acct.provider}
    )
    return url


def paystack_signature_ok(secret: str, raw: bytes, signature: str) -> bool:
    return hmac.compare_digest(hmac.new(secret.encode(), raw, hashlib.sha512).hexdigest(), signature or "")


def yoco_signature_ok(secret: str, headers: dict[str, str], raw: bytes, tolerance: int = 300) -> bool:
    wid, ts, sig = headers.get("webhook-id"), headers.get("webhook-timestamp"), headers.get("webhook-signature")
    if not (secret and wid and ts and sig):
        return False
    try:
        if abs(time.time() - int(ts)) > tolerance:
            return False
        key = base64.b64decode(secret.split("_", 1)[1] if secret.startswith("whsec_") else secret)
    except (ValueError, TypeError):
        return False
    expected = base64.b64encode(hmac.new(key, f"{wid}.{ts}.".encode() + raw, hashlib.sha256).digest()).decode()
    return any(
        part.partition(",")[0] == "v1" and hmac.compare_digest(part.partition(",")[2], expected) for part in sig.split()
    )


@transaction.atomic
def confirm_online_payment(reference: str, *, amount_cents: int, verified_by_api: bool) -> Payment | None:
    """Idempotent. Confirms the amount against what we asked for before recording anything."""
    op = OnlinePayment.objects.select_for_update().filter(reference=reference).first()
    if op is None:
        return None
    if op.status == "paid":
        return Payment.objects.filter(provider_reference=reference).first()
    if not verified_by_api or amount_cents != int(op.amount * 100):
        op.status = "mismatch"
        op.save(update_fields=["status"])
        record("payment.online_mismatch", result="failed", target_type="invoice", target_id=op.invoice.public_id)
        return None
    inv = op.invoice
    part = min(op.amount, inv.balance)
    pay = record_payment(
        patient=inv.patient,
        method=Payment.Method.ONLINE,
        amount=op.amount,
        user=None,
        allocations=[(inv, part)] if part > 0 else [],
        reference=f"{op.provider} {reference}",
        provider_reference=reference,
    )
    op.status, op.verified_at = "paid", timezone.now()
    op.save(update_fields=["status", "verified_at"])
    return pay


def paystack_verify(acct: GatewayAccount, reference: str) -> tuple[bool, int]:
    data = _http("GET", f"https://api.paystack.co/transaction/verify/{reference}", acct.secret_key)
    d = data.get("data", {})
    return d.get("status") == "success" and d.get("currency") == "ZAR", int(d.get("amount", 0))


@dataclass
class Totals:
    subtotal: Decimal
    vat: Decimal
    total: Decimal
