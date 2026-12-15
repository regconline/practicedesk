"""Phase 7: invoices, VAT to the cent, payments, credits, claims, cash-up, statements, online payments."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import time
from decimal import Decimal
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.test import Client
from django.utils import timezone

from billing import services
from billing.models import BillingItem, CashUp, GatewayAccount, Invoice, OnlinePayment, Payment, PracticeBanking
from core.context import tenant_context
from patients.services import create_patient
from tests.conftest import Ready, login

pytestmark = pytest.mark.django_db


def patient(ready: Ready, **kw: Any) -> Any:
    return create_patient(
        first_names=kw.get("first", "Thabo"),
        surname="Nkosi",
        date_of_birth=dt.date(1985, 5, 5),
        email=kw.get("email", "thabo@example.co.za"),
        mobile="0821110000",
    )


def draft(ready: Ready, p: Any, *lines: tuple[str, str, str]) -> Invoice:
    inv = services.create_invoice(
        patient=p, user=ready.owner.user, practice=ready.practice, practitioner=ready.practitioner
    )
    for desc, price, qty in lines:
        services.add_line(inv, description=desc, unit_price=price, quantity=qty)
    return inv


def test_vat_totals_to_the_cent(ready: Ready) -> None:
    ready.practice.vat_registered, ready.practice.vat_rate_percent, ready.practice.vat_number = (
        True,
        Decimal("15.00"),
        "4123456789",
    )
    ready.practice.save()
    with tenant_context(ready.practice.pk):
        p = patient(ready)
        inv = draft(ready, p, ("Consultation", "333.33", "1"), ("Dressing", "12.345", "3"))
        services.recalculate(inv)
        inv.refresh_from_db()
        # 333.33 + 3 x 12.35 (half-up per unit) = 370.38; VAT 55.557 -> 55.56
        assert inv.subtotal == Decimal("370.38")
        assert inv.vat == Decimal("55.56")
        assert inv.total == Decimal("425.94")
        t = services.Totals(inv.subtotal, inv.vat, inv.total)
        assert t.total == t.subtotal + t.vat


def test_issue_locks_and_numbers(ready: Ready) -> None:
    with tenant_context(ready.practice.pk):
        p = patient(ready)
        empty = draft(ready, p)
        with pytest.raises(ValidationError):
            services.issue(empty, ready.owner.user)
        inv = draft(ready, p, ("Consultation", "550", "1"))
        services.issue(inv, ready.owner.user)
        inv.refresh_from_db()
        assert inv.is_locked and inv.number.startswith("INV")
        with pytest.raises(ValidationError):
            services.issue(inv, ready.owner.user)
        second = draft(ready, p, ("Follow-up", "300", "1"))
        services.issue(second, ready.owner.user)
        second.refresh_from_db()
        assert second.number != inv.number


def test_payments_partial_over_credit_and_refund(ready: Ready) -> None:
    with tenant_context(ready.practice.pk):
        p = patient(ready)
        inv = draft(ready, p, ("Consultation", "500", "1"))
        services.issue(inv, ready.owner.user)
        services.record_payment(
            patient=p, method="cash", amount="200", user=ready.owner.user, allocations=[(inv, "200")]
        )
        inv.refresh_from_db()
        assert inv.balance == Decimal("300.00") and inv.status == "part_paid"
        with pytest.raises(ValidationError):
            services.record_payment(patient=p, method="cash", amount="0", user=ready.owner.user)
        with pytest.raises(ValidationError):
            services.record_payment(
                patient=p, method="card", amount="400", user=ready.owner.user, allocations=[(inv, "400")]
            )
        services.record_payment(
            patient=p, method="card", amount="350", user=ready.owner.user, allocations=[(inv, "300")]
        )
        inv.refresh_from_db()
        assert inv.balance == 0 and inv.status == "paid"
        assert services.unallocated_credit(p) == Decimal("50.00")
        with pytest.raises(ValidationError):
            services.refund(patient=p, method="eft", amount="60", user=ready.owner.user, reason="too much")
        services.refund(patient=p, method="eft", amount="50", user=ready.owner.user, reason="Overpaid")
        assert services.unallocated_credit(p) == 0
        st = services.statement(p)
        assert st["owed"] == 0 and len(st["payments"]) == 3


def test_credit_note_returns_overpayment_to_credit(ready: Ready) -> None:
    with tenant_context(ready.practice.pk):
        p = patient(ready)
        inv = draft(ready, p, ("Consultation", "500", "1"))
        with pytest.raises(ValidationError):
            services.credit(inv, "10", "draft", ready.owner.user)
        services.issue(inv, ready.owner.user)
        services.record_payment(
            patient=p, method="cash", amount="500", user=ready.owner.user, allocations=[(inv, "500")]
        )
        with pytest.raises(ValidationError):
            services.credit(inv, "100", " ", ready.owner.user)
        with pytest.raises(ValidationError):
            services.credit(inv, "600", "too much", ready.owner.user)
        note = services.credit(inv, "100", "Discount agreed", ready.owner.user)
        assert note.number.startswith("CRN")
        inv.refresh_from_db()
        assert inv.balance == 0
        assert services.unallocated_credit(p) == Decimal("100.00")


def test_claim_flow_and_csv(ready: Ready) -> None:
    ready.practice.practice_number = "0123456"
    ready.practice.save()
    with tenant_context(ready.practice.pk):
        p = patient(ready)
        inv = draft(ready, p, ("Consultation", "600", "1"))
        inv.bill_medical_aid = True
        inv.save()
        problems = services.claim_problems(inv)
        assert problems
        with pytest.raises(ValidationError):
            services.issue(inv, ready.owner.user)
        inv.scheme_name, inv.scheme_plan, inv.membership_number, inv.dependant_code = (
            "Example Scheme",
            "Core",
            "123456",
            "00",
        )
        inv.main_member_name, inv.icd10_codes = "Thabo Nkosi", "J06.9"
        inv.save()
        from billing.models import InvoiceLine

        InvoiceLine.objects.filter(invoice=inv).update(code="0190", icd10="J06.9")
        assert services.claim_problems(inv) == []
        services.issue(inv, ready.owner.user)
        inv.refresh_from_db()
        services.update_claim(inv, "submitted", reference="CLM1", user=ready.owner.user)
        services.update_claim(inv, "part_paid", reference="CLM1", scheme_paid="450", user=ready.owner.user)
        inv.refresh_from_db()
        assert inv.balance == Decimal("150.00")
        assert services.move_balance_to_patient(inv, ready.owner.user) == Decimal("150.00")
        with pytest.raises(ValidationError):
            services.update_claim(inv, "nonsense")
        csv_text = services.claim_csv([inv])
        assert "J06.9" in csv_text and "123456" in csv_text


def test_ageing_cash_up_and_income(ready: Ready) -> None:
    with tenant_context(ready.practice.pk):
        p = patient(ready)
        inv = draft(ready, p, ("Consultation", "500", "1"))
        services.issue(inv, ready.owner.user)
        Invoice.objects.filter(pk=inv.pk).update(due_on=timezone.localdate() - dt.timedelta(days=45))
        a = services.ageing()
        assert a["total"] == Decimal("500.00")
        services.record_payment(
            patient=p, method="cash", amount="120", user=ready.owner.user, allocations=[(inv, "120")]
        )
        today = timezone.localdate()
        assert services.income_received(today, today) == Decimal("120.00")
        assert services.unpaid_total() == Decimal("380.00")
        with pytest.raises(ValidationError):
            services.close_cash_up(today, ready.owner.membership, "cash", "100")
        c = services.close_cash_up(today, ready.owner.membership, "cash", "100", "R20 short, float used")
        assert c.difference == Decimal("-20.00")
        assert CashUp.objects.count() == 1


def test_billing_screens(ready: Ready, client: Client) -> None:
    c = login(client, ready.owner)
    with tenant_context(ready.practice.pk):
        p = patient(ready)
    r = c.post("/desk/billing/new/", {"patient": str(p.public_id)})
    assert r.status_code == 302
    url = r["Location"]
    assert (
        c.post(
            "/desk/billing/codes/",
            {"code": "0190", "description": "Consult", "price": "550", "kind": "service", "is_active": "on"},
        ).status_code
        == 302
    )
    with tenant_context(ready.practice.pk):
        item = BillingItem.objects.get()
    c.post(url, {"action": "line", "item": str(item.public_id)})
    c.post(url, {"action": "line", "description": "Dressing", "unit_price": "45.50", "quantity": "2"})
    page = c.get(url)
    assert "641.00" in page.content.decode()
    c.post(url, {"action": "issue"})
    c.post(url, {"action": "pay", "method": "card", "amount": "41"})
    c.post(url, {"action": "credit", "amount": "100", "reason": "Goodwill"})
    with tenant_context(ready.practice.pk):
        inv = Invoice.objects.get()
    assert inv.is_locked and inv.balance == Decimal("500.00")
    pdf = c.get(f"/desk/billing/{inv.public_id}/pdf/")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert c.get(f"/desk/billing/{inv.public_id}/pdf/?kind=receipt").status_code == 200
    assert c.get("/desk/billing/").status_code == 200
    assert c.get("/desk/billing/?status=issued&claims=1").status_code == 200
    assert c.get(f"/desk/patients/{p.public_id}/statement/").status_code == 200
    assert c.get("/desk/billing/ageing/").status_code == 200
    assert c.post("/desk/billing/ageing/", {"invoice": [str(inv.public_id)]}).status_code == 302
    day = timezone.localdate().isoformat()
    assert "41.00" in c.get(f"/desk/billing/cash-up/?date={day}").content.decode()
    assert c.post("/desk/billing/cash-up/", {"date": day, "method": "card", "declared": "41"}).status_code == 302
    r = c.get("/desk/billing/claims.csv")
    assert r.status_code == 200 and r["Content-Type"].startswith("text/csv")


def test_banking_needs_fresh_mfa_and_alerts_owner(ready: Ready, client: Client) -> None:
    c = login(client, ready.owner, fresh_mfa=False)
    r = c.get("/desk/billing/banking/")
    assert r.status_code == 302 and "reauthenticate" in r["Location"]
    c = login(client, ready.owner)
    assert c.get("/desk/billing/banking/").status_code == 200
    r = c.post(
        "/desk/billing/banking/",
        {
            "bank_name": "Example Bank",
            "account_holder": "Practice",
            "account_number": "1234567890",
            "branch_code": "250655",
        },
    )
    assert r.status_code == 302
    with tenant_context(ready.practice.pk):
        b = PracticeBanking.objects.get()
        assert b.account_number == "1234567890"
    from django.db import connection

    with tenant_context(ready.practice.pk), connection.cursor() as cur:
        cur.execute("SELECT account_number FROM billing_practicebanking")
        assert "1234567890" not in str(cur.fetchone()[0])  # encrypted at rest


def _gateway(ready: Ready, provider: str, secret: str = "sk_test_x", webhook: str = "") -> Invoice:  # noqa: S107
    with tenant_context(ready.practice.pk):
        GatewayAccount.objects.create(provider=provider, secret_key=secret, webhook_secret=webhook, is_active=True)
        p = patient(ready)
        inv = draft(ready, p, ("Consultation", "250", "1"))
        services.issue(inv, ready.owner.user)
        result: Invoice = Invoice.objects.get(pk=inv.pk)
        return result


def test_paystack_webhook_verifies_and_is_idempotent(ready: Ready, monkeypatch: Any) -> None:
    inv = _gateway(ready, "paystack")
    monkeypatch.setattr(
        services, "_http", lambda *a, **k: {"data": {"authorization_url": "https://checkout.example/x"}}
    )
    with tenant_context(ready.practice.pk):
        url = services.start_online_payment(inv, email="p@example.co.za", return_url="https://x/")
        ref = OnlinePayment.objects.get().reference
    assert url == "https://checkout.example/x"
    body = json.dumps({"event": "charge.success", "data": {"reference": ref}}).encode()
    c = Client()
    bad = c.post("/webhooks/paystack/", body, content_type="application/json", HTTP_X_PAYSTACK_SIGNATURE="nope")
    assert bad.status_code == 401
    sig = hmac.new(b"sk_test_x", body, hashlib.sha512).hexdigest()
    monkeypatch.setattr(services, "paystack_verify", lambda acct, r: (True, 25000))
    for _ in range(2):
        ok = c.post("/webhooks/paystack/", body, content_type="application/json", HTTP_X_PAYSTACK_SIGNATURE=sig)
        assert ok.status_code == 200
    with tenant_context(ready.practice.pk):
        assert Payment.objects.filter(method="online").count() == 1
        inv.refresh_from_db()
        assert inv.balance == 0
    assert c.post("/webhooks/paystack/", b"not json", content_type="application/json").status_code == 400
    unknown = json.dumps({"event": "charge.success", "data": {"reference": "nope"}}).encode()
    assert c.post("/webhooks/paystack/", unknown, content_type="application/json").status_code == 200


def test_paystack_amount_mismatch_records_nothing(ready: Ready, monkeypatch: Any) -> None:
    inv = _gateway(ready, "paystack")
    monkeypatch.setattr(
        services, "_http", lambda *a, **k: {"data": {"authorization_url": "https://checkout.example/x"}}
    )
    with tenant_context(ready.practice.pk):
        services.start_online_payment(inv, email="p@example.co.za", return_url="https://x/")
        ref = OnlinePayment.objects.get().reference
        assert services.confirm_online_payment(ref, amount_cents=100, verified_by_api=True) is None
        assert OnlinePayment.objects.get().status == "mismatch"
        assert not Payment.objects.exists()


def test_yoco_webhook_signature(ready: Ready, monkeypatch: Any) -> None:
    key = b"0123456789abcdef0123456789abcdef"
    secret = "whsec_" + base64.b64encode(key).decode()
    inv = _gateway(ready, "yoco", webhook=secret)
    monkeypatch.setattr(services, "_http", lambda *a, **k: {"redirectUrl": "https://pay.example/y"})
    with tenant_context(ready.practice.pk):
        services.start_online_payment(inv, email="p@example.co.za", return_url="https://x/")
        ref = OnlinePayment.objects.get().reference
    body = json.dumps(
        {
            "type": "payment.succeeded",
            "payload": {"amount": 25000, "status": "succeeded", "metadata": {"reference": ref}},
        }
    ).encode()
    ts = str(int(time.time()))
    sig = base64.b64encode(hmac.new(key, f"msg_1.{ts}.".encode() + body, hashlib.sha256).digest()).decode()
    c = Client()
    assert (
        c.post(
            "/webhooks/yoco/",
            body,
            content_type="application/json",
            HTTP_WEBHOOK_ID="msg_1",
            HTTP_WEBHOOK_TIMESTAMP=ts,
            HTTP_WEBHOOK_SIGNATURE="v1,bad",
        ).status_code
        == 401
    )
    old = str(int(time.time()) - 3600)
    assert not services.yoco_signature_ok(
        secret, {"webhook-id": "msg_1", "webhook-timestamp": old, "webhook-signature": f"v1,{sig}"}, body
    )
    r = c.post(
        "/webhooks/yoco/",
        body,
        content_type="application/json",
        HTTP_WEBHOOK_ID="msg_1",
        HTTP_WEBHOOK_TIMESTAMP=ts,
        HTTP_WEBHOOK_SIGNATURE=f"v1,{sig}",
    )
    assert r.status_code == 200
    with tenant_context(ready.practice.pk):
        assert Payment.objects.filter(method="online").count() == 1


def test_gateway_settings_and_not_connected(ready: Ready, client: Client) -> None:
    with tenant_context(ready.practice.pk):
        p = patient(ready)
        inv = draft(ready, p, ("Consultation", "100", "1"))
        services.issue(inv, ready.owner.user)
        with pytest.raises(services.GatewayError):
            services.start_online_payment(
                Invoice.objects.get(pk=inv.pk), email="x@example.co.za", return_url="https://x/"
            )
    c = login(client, ready.owner)
    assert "Not connected" in c.get("/desk/billing/online/").content.decode()
    c.post("/desk/billing/online/", {"provider": "paystack", "secret_key": "sk_live_secret"})
    with tenant_context(ready.practice.pk):
        assert GatewayAccount.objects.get().provider == "paystack"


def test_receptionist_cannot_open_banking(ready: Ready, client: Client) -> None:
    from tests.conftest import add_member

    rec = add_member(ready.practice, "rec@example.co.za", "Rec Eption", "receptionist")
    c = login(client, rec)
    assert c.get("/desk/billing/banking/").status_code == 403
    assert c.get("/desk/billing/online/").status_code == 403
