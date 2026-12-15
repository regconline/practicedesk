"""Billing screens, claim exports, cash-up, ageing, banking details, payment accounts and webhooks."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from accounts.services import require_recent_mfa
from audit.services import record
from billing import services
from billing.models import BillingItem, CashUp, GatewayAccount, Invoice, OnlineReference, Payment, PracticeBanking
from bookings.models import Appointment
from core.access import member_with
from core.context import Actor, tenant_context
from notifications.services import queue_email
from patients.models import Patient
from practices.models import Practice
from staff.models import Membership
from staff.permissions import Cap, Role
from staff.services import can


def _billing_member(request: HttpRequest, action: str) -> Membership:
    m = getattr(request, "membership", None)
    if isinstance(m, Membership) and (
        can(m, Cap.INVOICES_ALL) or can(m, Cap.PAYMENTS_RECORD) or can(m, Cap.INVOICES_OWN)
    ):
        return m
    record(action, result="denied", role=getattr(m, "role", ""))
    raise PermissionDenied


def _visible(m: Membership) -> Any:
    qs = Invoice.objects.select_related("patient", "practitioner")
    if not (can(m, Cap.INVOICES_ALL) or can(m, Cap.PAYMENTS_RECORD)):
        qs = qs.filter(practitioner__membership=m)  # practitioners see their own
    return qs


def _amount(raw: str | None) -> Decimal:
    try:
        return services.money(Decimal(raw or ""))
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError("Enter an amount like 550.00") from exc


def invoices(request: HttpRequest) -> HttpResponse:
    m = _billing_member(request, "invoice.list")
    qs = _visible(m)
    status = request.GET.get("status")
    if status:
        qs = qs.filter(status=status)
    if request.GET.get("claims"):
        qs = qs.filter(bill_medical_aid=True)
    return render(
        request,
        "billing/list.html",
        {"invoices": qs[:200], "statuses": Invoice.Status.choices, "claims": Invoice.Claim.choices},
    )


@require_POST
def invoice_new(request: HttpRequest) -> HttpResponse:
    m = _billing_member(request, "invoice.create")
    practice = Practice.objects.get(pk=m.practice_id)
    appt = Appointment.objects.filter(public_id=request.POST.get("appointment") or None).first()
    patient = appt.patient if appt else get_object_or_404(Patient, public_id=request.POST.get("patient"))
    inv = services.create_invoice(
        patient=patient,
        user=m.user,
        practice=practice,
        appointment=appt,
        kind=request.POST.get("kind", Invoice.Kind.INVOICE),
    )
    return redirect("invoice-detail", public_id=inv.public_id)


@require_http_methods(["GET", "POST"])
def invoice_detail(request: HttpRequest, public_id: str) -> HttpResponse:
    m = _billing_member(request, "invoice.viewed")
    inv = get_object_or_404(_visible(m), public_id=public_id)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            with transaction.atomic():
                if action == "line":
                    item = BillingItem.objects.filter(public_id=request.POST.get("item") or None).first()
                    services.add_line(
                        inv,
                        code=item.code if item else request.POST.get("code", ""),
                        description=item.description if item else request.POST.get("description", ""),
                        unit_price=item.price if item else _amount(request.POST.get("unit_price")),
                        quantity=request.POST.get("quantity") or 1,
                        discount=request.POST.get("discount") or 0,
                        icd10=request.POST.get("icd10", ""),
                    )
                elif action == "medical_aid":
                    if inv.is_locked:
                        raise ValidationError("Issued invoices are locked.")
                    for f in (
                        "scheme_name",
                        "scheme_plan",
                        "dependant_code",
                        "main_member_name",
                        "authorisation_number",
                        "icd10_codes",
                    ):
                        setattr(inv, f, request.POST.get(f, "")[:120])
                    inv.membership_number = request.POST.get("membership_number", "")[:40]
                    inv.bill_medical_aid = request.POST.get("bill_medical_aid") == "on"
                    inv.medical_aid_portion = _amount(request.POST.get("medical_aid_portion") or "0")
                    inv.save()
                elif action == "issue":
                    services.issue(inv, m.user)
                elif action == "pay":
                    services.record_payment(
                        patient=inv.patient,
                        method=request.POST.get("method", "cash"),
                        amount=_amount(request.POST.get("amount")),
                        user=m.user,
                        allocations=[(inv, min(_amount(request.POST.get("amount")), inv.balance))],
                        reference=request.POST.get("reference", ""),
                    )
                elif action == "credit":
                    services.credit(inv, _amount(request.POST.get("amount")), request.POST.get("reason", ""), m.user)
                elif action == "claim":
                    paid = request.POST.get("scheme_paid")
                    services.update_claim(
                        inv,
                        request.POST.get("claim_status", ""),
                        reference=request.POST.get("claim_reference", ""),
                        notes=request.POST.get("claim_notes", ""),
                        scheme_paid=_amount(paid) if paid else None,
                        user=m.user,
                    )
                elif action == "move_to_patient":
                    services.move_balance_to_patient(inv, m.user)
                else:
                    raise ValidationError("Unknown action")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, "Saved.")
        return redirect("invoice-detail", public_id=inv.public_id)
    inv.refresh_from_db()
    return render(
        request,
        "billing/detail.html",
        {
            "inv": inv,
            "lines": inv.lines.all(),
            "items": BillingItem.objects.filter(is_active=True),
            "allocations": inv.allocations.select_related("payment"),
            "credits": inv.credit_notes.all(),
            "problems": services.claim_problems(inv) if inv.bill_medical_aid and not inv.is_locked else [],
            "methods": Payment.Method.choices,
            "claim_statuses": Invoice.Claim.choices,
            "online": GatewayAccount.objects.filter(is_active=True).exists(),
        },
    )


def _pdf(html: str) -> bytes:
    import weasyprint

    def no_fetch(url: str, timeout: int = 10, ssl_context: Any = None) -> dict[str, Any]:
        raise ValueError("No external resources")

    return bytes(weasyprint.HTML(string=html, url_fetcher=no_fetch).write_pdf())


def invoice_pdf(request: HttpRequest, public_id: str) -> HttpResponse:
    m = _billing_member(request, "invoice.downloaded")
    inv = get_object_or_404(_visible(m), public_id=public_id)
    if not inv.is_locked:
        raise Http404
    kind = request.GET.get("kind", "invoice")
    practice = Practice.objects.get(pk=inv.practice_id)
    banking = PracticeBanking.objects.first()
    record(f"{kind}.downloaded", target_type="invoice", target_id=inv.public_id, patient_ref=inv.patient.public_id)
    html = render_to_string(
        "billing/pdf.html",
        {
            "inv": inv,
            "lines": inv.lines.all(),
            "practice": practice,
            "banking": banking,
            "kind": kind,
            "allocations": inv.allocations.select_related("payment"),
            "problems": services.claim_problems(inv),
        },
    )
    resp = HttpResponse(_pdf(html), content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="{kind}-{inv.number}.pdf"'
    resp["Cache-Control"] = "no-store"
    return resp


def claims_csv(request: HttpRequest) -> HttpResponse:
    m = member_with(request, Cap.INVOICES_ALL, action="claims.exported")
    ids = request.GET.getlist("id")
    qs = Invoice.objects.filter(bill_medical_aid=True).exclude(status="draft")
    if ids:
        qs = qs.filter(public_id__in=ids)
    rows = list(qs.select_related("patient", "practitioner"))
    record("claims.exported", details={"count": len(rows)}, role=m.role)
    resp = HttpResponse(services.claim_csv(rows), content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="claims-{timezone.localdate()}.csv"'
    return resp


@require_http_methods(["GET", "POST"])
def statement(request: HttpRequest, patient_id: str) -> HttpResponse:
    _billing_member(request, "statement.viewed")
    patient = get_object_or_404(Patient, public_id=patient_id)
    data = services.statement(patient)
    if request.method == "POST" and request.POST.get("action") == "refund":
        m = member_with(request, Cap.INVOICES_ALL, action="payment.refunded")
        try:
            services.refund(
                patient=patient,
                method=request.POST.get("method", "eft"),
                amount=_amount(request.POST.get("amount")),
                user=m.user,
                reason=request.POST.get("reason", "Refund"),
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("statement", patient_id=patient.public_id)
    record("statement.viewed", target_type="patient", target_id=patient.public_id, patient_ref=patient.public_id)
    return render(request, "billing/statement.html", {"patient": patient, **data, "methods": Payment.Method.choices})


@require_http_methods(["GET", "POST"])
def cash_up(request: HttpRequest) -> HttpResponse:
    m = member_with(request, Cap.PAYMENTS_RECORD, action="cashup.open")
    try:
        day = date.fromisoformat(request.GET.get("date") or request.POST.get("date") or "")
    except ValueError:
        day = timezone.localdate()
    if request.method == "POST":
        try:
            services.close_cash_up(
                day,
                m,
                request.POST.get("method", "cash"),
                _amount(request.POST.get("declared")),
                request.POST.get("reason", ""),
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, "Cash-up recorded.")
        return redirect(f"/desk/billing/cash-up/?date={day}")
    expected = services.cash_up_expected(day)
    names = dict(Membership.objects.select_related("user").values_list("user_id", "user__full_name"))
    rows = [
        {
            "staff": names.get(uid, "Online / system"),
            "method": dict(Payment.Method.choices).get(meth, meth),
            "amount": amt,
            "mine": uid == m.user_id,
            "code": meth,
        }
        for (uid, meth), amt in sorted(expected.items(), key=lambda kv: (str(kv[0][0]), kv[0][1]))
    ]
    return render(
        request,
        "billing/cash_up.html",
        {
            "day": day,
            "rows": rows,
            "closed": CashUp.objects.filter(day=day).select_related("staff__user"),
            "total": services.income_received(day, day),
        },
    )


@require_http_methods(["GET", "POST"])
def ageing(request: HttpRequest) -> HttpResponse:
    m = member_with(request, Cap.INVOICES_ALL, action="ageing.open")
    if request.method == "POST":
        practice = Practice.objects.get(pk=m.practice_id)
        sent = 0
        for inv in Invoice.objects.filter(public_id__in=request.POST.getlist("invoice")).select_related("patient"):
            if inv.patient.email and inv.balance > 0:
                queue_email(
                    to=inv.patient.email,
                    subject=f"{practice.name}: account reminder",
                    text=f"Hello {inv.patient.first_names.split()[0]},\n\n"
                    f"This is a friendly reminder that R{inv.balance} "
                    f"is outstanding on invoice {inv.number} "
                    f"at {practice.name}. Please contact the practice on {practice.phone} "
                    "if you have already paid or would like to arrange payment.",
                    practice_id=practice.pk,
                )
                sent += 1
        record("billing.reminders_sent", details={"sent": sent})
        messages.success(request, f"{sent} reminder(s) sent.")
        return redirect("ageing")
    return render(request, "billing/ageing.html", services.ageing())


@require_http_methods(["GET", "POST"])
def items(request: HttpRequest) -> HttpResponse:
    member_with(request, Cap.INVOICES_ALL, action="billing.items")
    if request.method == "POST":
        try:
            BillingItem.objects.update_or_create(
                code=request.POST["code"].strip()[:20],
                defaults={
                    "description": request.POST.get("description", "")[:200],
                    "price": _amount(request.POST.get("price")),
                    "kind": request.POST.get("kind", "service"),
                    "is_active": request.POST.get("is_active") == "on",
                },
            )
        except (KeyError, ValidationError) as exc:
            messages.error(
                request, "Check the code and price." if isinstance(exc, KeyError) else " ".join(exc.messages)
            )
        return redirect("billing-items")
    return render(request, "billing/items.html", {"items": BillingItem.objects.all()})


@require_http_methods(["GET", "POST"])
@require_recent_mfa("banking")
def banking(request: HttpRequest) -> HttpResponse:
    m = member_with(request, Cap.SUBSCRIPTION, action="banking.open")
    current = PracticeBanking.objects.first()
    if request.method == "POST":
        fields = {
            f: request.POST.get(f, "").strip() for f in ("bank_name", "account_holder", "account_number", "branch_code")
        }
        if not all(fields.values()):
            messages.error(request, "Fill in every field.")
        else:
            PracticeBanking.objects.update_or_create(defaults=fields)
            record("banking.changed", role=m.role)
            for owner in Membership.objects.filter(role=Role.OWNER, status="active").select_related("user"):
                queue_email(
                    to=owner.user.email,
                    subject="Your practice's banking details were changed",
                    text=f"{m.user.full_name} changed the banking details shown on invoices "
                    f"at {timezone.localtime():%d %b %Y %H:%M}. "
                    "If you didn't expect this, sign in and check them now.",
                    practice_id=m.practice_id,
                )
            messages.success(request, "Banking details saved. The owner has been alerted.")
            return redirect("banking")
    return render(request, "billing/banking.html", {"current": current})


@require_http_methods(["GET", "POST"])
@require_recent_mfa("banking")
def gateways(request: HttpRequest) -> HttpResponse:
    m = member_with(request, Cap.SUBSCRIPTION, action="gateway.open")
    if request.method == "POST":
        provider = request.POST.get("provider", "")
        if provider not in GatewayAccount.Provider.values or not request.POST.get("secret_key"):
            messages.error(request, "Choose a provider and paste its secret key.")
        else:
            GatewayAccount.objects.update_or_create(
                provider=provider,
                defaults={
                    "secret_key": request.POST["secret_key"].strip(),
                    "webhook_secret": request.POST.get("webhook_secret", "").strip(),
                    "is_active": True,
                },
            )
            record("gateway.connected", details={"provider": provider}, role=m.role)
            messages.success(request, "Connected. Card payments go straight to your own account.")
        return redirect("gateways")
    return render(request, "billing/gateways.html", {"accounts": GatewayAccount.objects.all()})


# ---------- Webhooks (no sign-in; verified by signature, routed by our own reference) ----------


def _route(reference: str) -> OnlineReference | None:
    return OnlineReference.objects.filter(reference=reference).first()


@csrf_exempt
@require_POST
def paystack_webhook(request: HttpRequest) -> HttpResponse:
    raw = request.body
    try:
        event = json.loads(raw)
        reference = str(event.get("data", {}).get("reference", ""))
    except (json.JSONDecodeError, AttributeError):
        return HttpResponse(status=400)
    route = _route(reference)
    if route is None:
        return HttpResponse(status=200)  # not ours; acknowledge without detail
    with tenant_context(route.practice_id, actor=Actor(kind="system", label="paystack-webhook")):
        acct = GatewayAccount.objects.filter(provider="paystack", is_active=True).first()
        if acct is None or not services.paystack_signature_ok(
            acct.secret_key, raw, request.headers.get("x-paystack-signature", "")
        ):
            record("payment.webhook", result="denied", details={"provider": "paystack"})
            return HttpResponse(status=401)
        if event.get("event") == "charge.success":
            ok, cents = services.paystack_verify(acct, reference)  # confirm with the provider, not just the webhook
            services.confirm_online_payment(reference, amount_cents=cents, verified_by_api=ok)
    return HttpResponse(status=200)


@csrf_exempt
@require_POST
def yoco_webhook(request: HttpRequest) -> HttpResponse:
    raw = request.body
    try:
        event = json.loads(raw)
        payload = event.get("payload", {})
        reference = str(payload.get("metadata", {}).get("reference", ""))
    except (json.JSONDecodeError, AttributeError):
        return HttpResponse(status=400)
    route = _route(reference)
    if route is None:
        return HttpResponse(status=200)
    with tenant_context(route.practice_id, actor=Actor(kind="system", label="yoco-webhook")):
        acct = GatewayAccount.objects.filter(provider="yoco", is_active=True).first()
        headers = {k.lower(): v for k, v in request.headers.items()}
        if acct is None or not services.yoco_signature_ok(acct.webhook_secret, headers, raw):
            record("payment.webhook", result="denied", details={"provider": "yoco"})
            return HttpResponse(status=401)
        if event.get("type") == "payment.succeeded":
            services.confirm_online_payment(
                reference,
                amount_cents=int(payload.get("amount", 0)),
                verified_by_api=payload.get("status") == "succeeded",
            )
    return HttpResponse(status=200)
