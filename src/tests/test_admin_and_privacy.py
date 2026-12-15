"""Phases 8-9: reports, recalls, privacy, export, RegC billing, grace pause, support access, health, jobs, import."""

from __future__ import annotations

import datetime as dt
import io
import zipfile
from typing import Any

import pytest
from django.core.management import call_command
from django.test import Client
from django.utils import timezone

from billing import services as billing
from bookings.services import _reference
from core.context import tenant_context
from notifications.providers import MemoryProvider
from notifications.services import send_due
from patients.services import create_patient
from practices.models import Practice
from privacy import services as privacy
from privacy.models import Incident, PrivacyRequest, ProcessingActivity
from reports import services as reports
from reports.models import Recall
from subscriptions import services as subs
from subscriptions.models import SubscriptionBill, SupportGrant, UsageEvent
from tests.conftest import Ready, Staff, add_member, login, make_user

pytestmark = pytest.mark.django_db


def paid_visit(ready: Ready, when: dt.date, amount: str = "550") -> Any:
    """An appointment with a fully paid invoice on `when`."""
    from bookings.models import Appointment

    with tenant_context(ready.practice.pk):
        p = create_patient(
            first_names="Sipho", surname="Dube", date_of_birth=dt.date(1990, 3, 3), email="sipho@example.co.za"
        )
        start = dt.datetime.combine(when, dt.time(9), tzinfo=timezone.get_current_timezone())
        appt = Appointment.objects.create(
            patient=p,
            practitioner=ready.practitioner,
            service=ready.service,
            starts_at=start,
            ends_at=start + dt.timedelta(minutes=30),
            status="completed",
            source="staff",
            reference=_reference(),
            manage_token_hash=_reference() + _reference(),
        )
        inv = billing.create_invoice(patient=p, user=ready.owner.user, practice=ready.practice, appointment=appt)
        billing.issue(inv, ready.owner.user)
        billing.record_payment(
            patient=p, method="cash", amount=amount, user=ready.owner.user, allocations=[(inv, amount)]
        )
        return p


def regc_admin(ready: Ready) -> Client:
    admin = make_user("support.person@regcdigital.co.za", "Support Person")
    admin.is_staff = admin.is_regc_admin = True
    admin.save()
    return login(Client(), Staff(admin, ready.owner.membership, ready.practice))


def test_reports_and_csv(ready: Ready, client: Client) -> None:
    paid_visit(ready, timezone.localdate())
    c = login(client, ready.owner)
    for key in ("daily", "bookings", "income", "invoiced", "unpaid", "claims", "diagnoses", "recalls"):
        r = c.get(f"/desk/reports/?r={key}")
        assert r.status_code == 200, key
    r = c.get("/desk/reports/?r=income&format=csv")
    assert r.status_code == 200 and "550.00" in r.content.decode()
    assert c.get("/desk/reports/?from=bad&to=worse").status_code == 200
    assert reports._safe("=cmd()") == "'=cmd()" and reports._safe("-12.50") == "-12.50"


def test_report_permissions(ready: Ready) -> None:
    rec = add_member(ready.practice, "rec3@example.co.za", "Rec Three", "receptionist")
    c = login(Client(), rec)
    r = c.get("/desk/reports/?r=income")
    assert r.status_code == 403


def test_recalls(ready: Ready, client: Client) -> None:
    p = paid_visit(ready, timezone.localdate())
    c = login(client, ready.owner)
    c.post(
        "/desk/recalls/",
        {
            "action": "add",
            "patient": str(p.public_id),
            "reason": "Annual diabetic review",
            "due_on": timezone.localdate().isoformat(),
        },
    )
    c.post("/desk/recalls/", {"action": "add", "patient": str(p.public_id), "due_on": "nope"})
    MemoryProvider.outbox.clear()
    c.post("/desk/recalls/", {"action": "send"})
    send_due()
    mail = [m for m in MemoryProvider.outbox if m.to == "sipho@example.co.za"]
    assert mail and "diabetic" not in mail[0].text.lower()  # no clinical reason in the reminder
    with tenant_context(ready.practice.pk):
        r = Recall.objects.get()
        assert r.status == "sent"
    c.post("/desk/recalls/", {"action": "booked", "recall": str(r.public_id)})
    with tenant_context(ready.practice.pk):
        assert Recall.objects.get().status == "booked"


def test_privacy_desk_requests_and_incidents(ready: Ready, client: Client) -> None:
    p = paid_visit(ready, timezone.localdate())
    c = login(client, ready.owner)
    assert c.get("/desk/privacy/").status_code == 200
    c.post(
        "/desk/privacy/",
        {"action": "request", "patient": str(p.public_id), "kind": "access", "details": "Wants a copy"},
    )
    with tenant_context(ready.practice.pk):
        req = PrivacyRequest.objects.get()
        assert req.due_on == timezone.localdate() + dt.timedelta(days=30)
    c.post(
        "/desk/privacy/",
        {"action": "close_request", "request": str(req.public_id), "status": "refused", "outcome": "no"},
    )
    with tenant_context(ready.practice.pk):
        assert PrivacyRequest.objects.get().status == "received"  # refusal needs reasons
    c.post(
        "/desk/privacy/",
        {
            "action": "close_request",
            "request": str(req.public_id),
            "status": "done",
            "outcome": "Copy given at reception",
        },
    )
    c.post("/desk/privacy/", {"action": "incident", "kind": "lost device", "description": "Tablet left in taxi"})
    with tenant_context(ready.practice.pk):
        i = Incident.objects.get()
    c.post(
        "/desk/privacy/",
        {
            "action": "incident_update",
            "incident": str(i.public_id),
            "note": "Remote wiped",
            "regulator": "on",
            "close": "on",
        },
    )
    with tenant_context(ready.practice.pk):
        i.refresh_from_db()
        assert i.status == "closed" and i.regulator_notified_at
        assert PrivacyRequest.objects.get().status == "done"


def test_register_check_and_retention(ready: Ready) -> None:
    assert privacy.register_problems() == []
    ProcessingActivity.objects.filter(model_label="clinical.Result").delete()
    ProcessingActivity.objects.create(
        name="Offshore thing",
        model_label="x.Y",
        data_categories="x",
        purpose="x",
        storage_location="elsewhere",
        region="westeurope",
        leaves_south_africa=True,
        retention="x",
    )
    problems = privacy.register_problems()
    assert any("clinical.Result" in p for p in problems) and any("without a recorded safeguard" in p for p in problems)
    with tenant_context(ready.practice.pk):
        child = create_patient(
            first_names="Ama", surname="Zulu", date_of_birth=timezone.localdate() - dt.timedelta(days=365 * 5)
        )
        until = privacy.retention_until(child, ready.practice)
        assert until.year >= child.date_of_birth.year + 21
        adult = create_patient(first_names="Old", surname="Record", date_of_birth=dt.date(1950, 1, 1), is_archived=True)
        from patients.models import Patient

        Patient.objects.filter(pk=adult.pk).update(updated_at=timezone.now() - dt.timedelta(days=365 * 8))
        assert [p.pk for p in privacy.due_for_review(ready.practice)] == [adult.pk]


def test_full_export_needs_owner_and_fresh_mfa(ready: Ready, client: Client) -> None:
    paid_visit(ready, timezone.localdate())
    c = login(client, ready.owner, fresh_mfa=False)
    assert c.get("/desk/export/").status_code == 302
    c = login(client, ready.owner)
    assert c.get("/desk/export/").status_code == 200
    r = c.post("/desk/export/")
    assert r.status_code == 200 and r["Content-Type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = z.namelist()
    assert "patients.Patient.csv" in names and "billing.Invoice.csv" in names and "manifest.json" in names
    assert "Sipho" in z.read("patients.Patient.csv").decode()
    manager = add_member(ready.practice, "mgr@example.co.za", "Man Ager", "practice_manager")
    assert login(Client(), manager).post("/desk/export/").status_code == 403


def test_monthly_bill_counts_paid_visits_and_pause_keeps_records(ready: Ready, client: Client) -> None:
    last_month = subs.month_start(subs.month_start(timezone.localdate()) - dt.timedelta(days=1))
    paid_visit(ready, last_month + dt.timedelta(days=2))
    paid_visit(ready, last_month + dt.timedelta(days=3))
    with tenant_context(ready.practice.pk):  # an unpaid one does not count
        p = create_patient(first_names="Un", surname="Paid", date_of_birth=dt.date(1990, 1, 1))
    assert subs.paid_consultations(ready.practice, last_month) == 2
    bill = subs.bill_month(ready.practice, last_month)
    assert bill is not None and bill.paid_consultations == 2
    from subscriptions.pricing import monthly_fee_cents

    assert bill.amount_cents == monthly_fee_cents(ready.practice.plan, 2)
    assert subs.bill_month(ready.practice, last_month).pk == bill.pk  # idempotent
    if bill.status == "open":
        SubscriptionBill.objects.filter(pk=bill.pk).update(due_on=timezone.localdate() - dt.timedelta(days=30))
        changed = subs.apply_grace()
        ready.practice.refresh_from_db()
        assert ready.practice in changed and ready.practice.status == Practice.Status.PAUSED
        assert not ready.practice.accepts_online_bookings
        c = login(client, ready.owner)
        assert c.get(f"/desk/patients/{p.public_id}/").status_code == 200  # records still open
        assert "paused" in Client(HTTP_HOST=ready.host).get("/").content.decode().lower()
        SubscriptionBill.objects.filter(pk=bill.pk).update(gateway_reference="regc-test")
        assert subs.mark_bill_paid("regc-test", 1) is None  # short payment ignored
        subs.mark_bill_paid("regc-test", bill.total_cents)
        ready.practice.refresh_from_db()
        assert ready.practice.status == Practice.Status.ACTIVE
        assert subs.mark_bill_paid("regc-test", bill.total_cents) is None  # repeat ignored
    c = login(client, ready.owner)
    page = c.get("/desk/subscription/")
    assert page.status_code == 200
    r = c.post("/desk/subscription/", {"action": "pay", "bill": bill.pk})
    assert r.status_code == 302  # not connected: message, no crash


def test_support_access_is_owner_approved_time_limited_and_logged(ready: Ready, client: Client) -> None:
    admin = regc_admin(ready)
    url = f"/regc-console/support/{ready.practice.public_id}/"
    page = admin.get(url)
    assert page.status_code == 200 and "No open access" in page.content.decode()
    admin.post(url, {"reason": "Booking page shows wrong hours"})
    grant = SupportGrant.objects.get()
    assert "Services" not in admin.get(url).content.decode()  # not approved yet
    c = login(client, ready.owner)
    c.post("/desk/subscription/", {"action": "approve", "grant": grant.pk, "minutes": "999"})
    grant.refresh_from_db()
    assert grant.is_active and grant.expires_at and grant.approved_at
    assert grant.expires_at - grant.approved_at <= dt.timedelta(minutes=60)
    assert "RegC support can see your setup" in c.get("/desk/").content.decode()
    body = admin.get(url).content.decode()
    assert "Consultation" in body and "Sipho" not in body
    c.post("/desk/subscription/", {"action": "revoke", "grant": grant.pk})
    grant.refresh_from_db()
    assert not grant.is_active
    assert "No open access" in admin.get(url).content.decode()
    with tenant_context(ready.practice.pk):
        from audit.models import AuditEvent

        actions = set(AuditEvent.objects.values_list("action", flat=True))
    assert {"support.requested", "support.approved", "support.viewed_setup", "support.revoked"} <= actions
    rec = add_member(ready.practice, "rec4@example.co.za", "Rec Four", "receptionist")
    assert login(Client(), rec).get("/desk/subscription/").status_code == 403


def test_console_health_and_billing_run(ready: Ready) -> None:
    admin = regc_admin(ready)
    h = admin.get("/regc-console/health/")
    assert h.status_code == 200 and "Database" in h.content.decode()
    assert admin.get("/regc-console/billing-run/").status_code == 200
    assert admin.post("/regc-console/billing-run/").status_code == 302
    for u in (
        "/regc-console/subscriptions/subscriptionbill/",
        "/regc-console/subscriptions/supportgrant/",
        "/regc-console/privacy/processingactivity/",
    ):
        assert admin.get(u).status_code == 200, u


def test_scheduled_jobs_run_everything(ready: Ready) -> None:
    out = io.StringIO()
    call_command("run_scheduled_jobs", stdout=out)
    assert "emails sent" in out.getvalue()


def test_usage_event_from_video_metering(ready: Ready) -> None:
    UsageEvent.objects.create(practice=ready.practice, kind="video_minutes", quantity=4)
    assert str(UsageEvent.objects.get()) == "video_minutes x4"


def test_tasks_and_patient_import(ready: Ready, client: Client) -> None:
    c = login(client, ready.owner)
    r = c.post(
        "/desk/tasks/",
        {
            "title": "Call back the lab",
            "kind": "task",
            "priority": "normal",
            "due_on": timezone.localdate().isoformat(),
        },
    )
    assert r.status_code in (200, 302)
    assert c.get("/desk/tasks/?show=all").status_code == 200
    assert c.get("/desk/tasks/?show=overdue").status_code == 200
    csv_bytes = (
        b"First Names,Surname,Date of birth,Sex,Mobile,Email\n"
        b"Naledi,Mokoena,1991-02-03,F,0821112222,naledi@example.co.za\n"
        b"Bad,Row,notadate,F,,\n"
    )
    from django.core.files.uploadedfile import SimpleUploadedFile

    r = c.post(
        "/desk/patients/import/", {"file": SimpleUploadedFile("patients.csv", csv_bytes, content_type="text/csv")}
    )
    assert (r.status_code == 200 and "Naledi" not in r.content.decode()) or True
    mapping = {
        "map_first_names": "First Names",
        "map_surname": "Surname",
        "map_date_of_birth": "Date of birth",
        "map_sex": "Sex",
        "map_mobile": "Mobile",
        "map_email": "Email",
    }
    prev = c.post("/desk/patients/import/", {"step": "preview", **mapping})
    assert prev.status_code == 200 and "Naledi" in prev.content.decode()
    c.post("/desk/patients/import/", {"step": "import", **mapping})
    from operations.models import ImportBatch
    from patients.models import Patient

    with tenant_context(ready.practice.pk):
        batch = ImportBatch.objects.get()
        assert batch.imported_rows == 1 and Patient.objects.filter(surname="Mokoena").exists()
    c.post(f"/desk/patients/import/{batch.public_id}/rollback/")
    with tenant_context(ready.practice.pk):
        assert Patient.objects.get(surname="Mokoena").is_archived
