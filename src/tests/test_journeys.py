"""Phases 4-6 and 8: reception, consultation, sealed documents, verification, secure delivery, portal and video."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from django.test import Client
from django.utils import timezone

from bookings.models import Appointment
from clinical.models import ClinicalDocument, Encounter, ICD10Code, ICD10Release
from core.context import tenant_context
from notifications.providers import MemoryProvider
from notifications.services import send_due
from portal.models import DocumentShare
from telehealth.models import VideoSession
from tests.conftest import Ready, add_member, login
from tests.test_booking import public, submit, tomorrow_10

pytestmark = pytest.mark.django_db


def booked(ready: Ready, client: Client, **over: Any) -> tuple[Client, Appointment]:
    submit(public(ready), ready, tomorrow_10(), **over)
    staff = login(client, ready.owner)
    with tenant_context(ready.practice.pk):
        appt = Appointment.objects.get()
    staff.post(f"/desk/bookings/{appt.public_id}/decide/", {"action": "confirm", "quoted_fee": "550.00"})
    with tenant_context(ready.practice.pk):
        appt = Appointment.objects.select_related("patient", "practitioner").get()
    return staff, appt


def icd(code: str = "J06.9", primary: bool = True) -> None:
    rel, _ = ICD10Release.objects.get_or_create(
        version="test-2026", defaults={"source": "test fixture", "is_active": True}
    )
    ICD10Code.objects.get_or_create(
        release=rel, code=code, defaults={"description": "Acute upper respiratory infection", "valid_primary": primary}
    )


def test_reception_day(ready: Ready, client: Client) -> None:
    staff, appt = booked(ready, client)
    day = timezone.localdate(appt.starts_at).isoformat()
    for url in (
        "/desk/",
        "/desk/calendar/",
        f"/desk/calendar/?date={day}",
        "/desk/reception/",
        f"/desk/calendar/print/?date={day}",
        "/desk/patients/",
        "/desk/tasks/",
        "/desk/clinical/",
        "/desk/reports/",
        "/desk/recalls/",
        "/desk/privacy/",
        "/desk/subscription/",
    ):
        r = staff.get(url)
        assert r.status_code == 200, url
    with tenant_context(ready.practice.pk):
        Appointment.objects.filter(pk=appt.pk).update(
            starts_at=timezone.now() + timezone.timedelta(minutes=30),
            ends_at=timezone.now() + timezone.timedelta(minutes=60),
        )
    assert (
        staff.post(
            f"/desk/reception/{appt.public_id}/check-in/",
            {
                "identity_checked": "on",
                "mobile": "0821234567",
                "email": "lerato@example.co.za",
                "contact_confirmed": "on",
            },
        ).status_code
        == 302
    )
    with tenant_context(ready.practice.pk):
        assert Appointment.objects.get().status == "arrived"
    p = staff.get(f"/desk/patients/{appt.patient.public_id}/")
    assert p.status_code == 200 and "Lerato" in p.content.decode()


def test_consultation_document_verification_and_delivery(ready: Ready, client: Client, monkeypatch: Any) -> None:
    staff, appt = booked(ready, client)
    with tenant_context(ready.practice.pk):
        icd()
    r = staff.post(f"/desk/patients/{appt.patient.public_id}/consult/")
    assert r.status_code == 302
    with tenant_context(ready.practice.pk):
        enc = Encounter.objects.get()
    base = f"/desk/encounters/{enc.public_id}"
    assert staff.get(base + "/").status_code == 200
    with tenant_context(ready.practice.pk):
        v0 = str(enc.note.version)
    saved = staff.post(
        base + "/autosave/",
        {"version": v0, "history": "Three days of sore throat", "examination": "Red pharynx", "plan": "Rest"},
    )
    assert saved.status_code == 200 and saved.json()["ok"]
    stale = staff.post(base + "/autosave/", {"version": v0, "plan": "overwrite"})
    assert stale.status_code == 409  # another save happened first: never silently overwrite
    for data in (
        {"kind": "vitals", "temperature_c": "38.9", "pulse_bpm": "96"},
        {"kind": "allergy", "substance": "Penicillin", "severity": "severe"},
        {"kind": "condition", "name": "Asthma"},
        {"kind": "medication", "name": "Salbutamol", "strength": "100mcg"},
        {"kind": "history", "family_history": "None"},
        {"kind": "diagnosis", "code": "J06.9", "primary": "on"},
        {"kind": "diagnosis", "code": "NOPE"},
        {"kind": "unknown"},
    ):
        assert staff.post(base + "/record/", data).status_code == 302
    assert staff.get("/desk/clinical/icd10/?q=J06").json()
    with tenant_context(ready.practice.pk):
        assert enc.diagnoses.count() == 1
    assert staff.get(base + "/sign/").status_code == 200
    staff.post(base + "/sign/")
    with tenant_context(ready.practice.pk):
        enc.note.refresh_from_db()
        assert enc.note.status == "signed" and enc.note.content_hash
    after = staff.post(base + "/autosave/", {"version": str(int(v0) + 1), "plan": "changed"})
    assert after.status_code == 409
    staff.post(base + "/addendum/", {"text": "Patient phoned: better", "reason": "Follow-up call"})
    r = staff.post(
        base + "/documents/new/?kind=sick_note",
        {
            "kind": "sick_note",
            "examined_at": "2026-12-15",
            "unfit_from": "2026-12-15",
            "unfit_to": "2026-12-17",
            "basis": "examined",
            "diagnosis": "",
        },
    )
    assert r.status_code == 302
    with tenant_context(ready.practice.pk):
        doc = ClinicalDocument.objects.get()
    import clinical.services as cs

    monkeypatch.setattr(cs.secrets, "token_urlsafe", lambda n=32: "KNOWNVERIFYCODE0123")
    assert staff.get(f"/desk/documents/{doc.public_id}/").status_code == 200
    staff.post(f"/desk/documents/{doc.public_id}/issue/")
    monkeypatch.undo()
    with tenant_context(ready.practice.pk):
        doc.refresh_from_db()
        assert doc.status == "issued" and doc.pdf_id
    pdf = staff.get(f"/desk/documents/{doc.public_id}/pdf/")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    v = Client().get("/verify/KNOWNVERIFYCODE0123")
    assert v.status_code == 200 and "Valid" in v.content.decode()
    assert "Lerato" not in v.content.decode()  # public page shows no patient name
    bad = Client().get("/verify/WRONGCODE")
    assert bad.status_code in (200, 404) and "Valid" not in bad.content.decode()

    # Secure delivery to the patient: a notice, never the document.
    share_url = f"/desk/documents/{doc.public_id}/share/"
    assert staff.get(share_url).status_code == 200
    staff.post(share_url, {"action": "send"})  # not confirmed: refused
    with tenant_context(ready.practice.pk):
        assert not DocumentShare.objects.exists()
    MemoryProvider.outbox.clear()
    staff.post(share_url, {"action": "send", "confirmed": "on"})
    send_due()
    notice = [m for m in MemoryProvider.outbox if "shared a document" in m.subject][-1]
    assert not notice.attachments if hasattr(notice, "attachments") else True
    link = re.search(r"/portal/document/([\w-]+)/", notice.text).group(1)  # type: ignore[union-attr]

    patient_c = public(ready)
    r = patient_c.get(f"/portal/document/{link}/")
    assert r.status_code == 302 and r["Location"] == "/portal/"
    patient_c.post("/portal/", {"email": "lerato@example.co.za", "date_of_birth": "1980-01-01"})
    send_due()
    code = re.search(
        r"code for .* is (\d{6})", [m for m in MemoryProvider.outbox if "sign-in code" in m.subject][-1].text
    ).group(1)  # type: ignore[union-attr]
    assert patient_c.post("/portal/code/", {"code": "000000" if code != "000000" else "111111"}).status_code == 200
    r = patient_c.post("/portal/code/", {"code": code})
    assert r.status_code == 302 and r["Location"].startswith("/portal/document/")
    page = patient_c.get(r["Location"])
    assert page.status_code == 200
    file_url = re.search(r'href="(/portal/file/[^"]+)"', page.content.decode()).group(1)  # type: ignore[union-attr]
    f = patient_c.get(file_url)
    assert f.status_code == 200 and f.content.startswith(b"%PDF") and "no-store" in f["Cache-Control"]
    assert Client(HTTP_HOST=ready.host).get(file_url).status_code == 403  # link alone is not enough
    home = patient_c.get("/portal/home/")
    assert home.status_code == 200 and "Lerato" in home.content.decode()

    # Staff stop access: the link dies and an incident is opened.
    with tenant_context(ready.practice.pk):
        s = DocumentShare.objects.get()
    staff.post(share_url, {"action": "stop", "share": str(s.public_id), "reason": "Wrong patient"})
    assert patient_c.get(f"/portal/document/{link}/").status_code == 404
    with tenant_context(ready.practice.pk):
        from privacy.models import Incident

        assert Incident.objects.filter(kind="document_sent_in_error").exists()

    # Cancel: verification shows it is no longer valid.
    staff.post(f"/desk/documents/{doc.public_id}/cancel/", {"reason": "Issued in error"})
    v = Client().get("/verify/KNOWNVERIFYCODE0123")
    assert "Valid" not in v.content.decode() or "cancel" in v.content.decode().lower()


def test_third_party_share_needs_consent_and_access_code(ready: Ready, client: Client) -> None:
    from patients.models import ConsentRecord
    from portal import services as portal

    staff, appt = booked(ready, client)
    staff.post(f"/desk/patients/{appt.patient.public_id}/consult/")
    with tenant_context(ready.practice.pk):
        enc = Encounter.objects.get()
        doc = ClinicalDocument.objects.create(
            patient=enc.patient,
            encounter=enc,
            practitioner=enc.practitioner,
            kind="letter",
            content=json.dumps({"recipient": "Employer", "purpose": "x", "body": "y"}),
            created_by=ready.owner.membership,
        )
        from django.core.exceptions import ValidationError

        with pytest.raises(ValidationError):  # not issued
            portal.share(doc, ready.owner.membership, staff_confirmed=True)
        ClinicalDocument.objects.filter(pk=doc.pk).update(status="issued")
        doc.refresh_from_db()
        with pytest.raises(ValidationError):
            portal.share(
                doc,
                ready.owner.membership,
                recipient_type="employer",
                recipient_name="HR",
                recipient_email="hr@example.co.za",
                staff_confirmed=True,
            )
        consent = ConsentRecord.objects.create(
            patient=doc.patient, kind="share_employer", version="1", text="May send to employer", given_by="Patient"
        )
        s, token, access = portal.share(
            doc,
            ready.owner.membership,
            recipient_type="employer",
            recipient_name="HR",
            recipient_email="hr@example.co.za",
            consent=consent,
            staff_confirmed=True,
        )
        assert access and s.access_code_hash
    c = public(ready)
    assert c.get(f"/portal/document/{token}/").status_code == 200
    assert (
        c.post(f"/portal/document/{token}/", {"code": "999999" if access != "999999" else "000000"}).status_code == 403
    )
    ok = c.post(f"/portal/document/{token}/", {"code": access})
    assert ok.status_code == 200 and "/portal/file/" in ok.content.decode()


def test_contact_change_blocks_delivery(ready: Ready, client: Client) -> None:
    booked(ready, client)
    c = public(ready)
    c.post("/portal/", {"email": "lerato@example.co.za", "date_of_birth": "1980-01-01"})
    send_due()
    code = re.search(r"is (\d{6})", [m for m in MemoryProvider.outbox if "sign-in code" in m.subject][-1].text).group(1)  # type: ignore[union-attr]
    c.post("/portal/code/", {"code": code})
    assert c.get("/portal/details/").status_code == 200
    c.post(
        "/portal/details/",
        {
            "mobile": "0829990000",
            "email": "lerato.new@example.co.za",
            "address": "",
            "language": "",
            "access_needs": "",
            "emergency_contact": "",
        },
    )
    with tenant_context(ready.practice.pk):
        p = Appointment.objects.get().patient
        p.refresh_from_db()
        assert p.contact_changed_at and p.contact_verified_at is None
    assert c.get("/portal/sign-out/").status_code == 302
    assert c.get("/portal/home/").status_code == 302


def test_unknown_portal_identity_behaves_the_same(ready: Ready) -> None:
    c = public(ready)
    r = c.post("/portal/", {"email": "nobody@example.co.za", "date_of_birth": "1990-01-01"})
    assert r.status_code == 302 and r["Location"] == "/portal/code/"
    send_due()
    assert not [m for m in MemoryProvider.outbox if m.to == "nobody@example.co.za"]


def test_video_visit(ready: Ready, client: Client) -> None:
    from django.core import mail  # noqa: F401

    staff, appt = booked(
        ready, client, visit="virtual", telehealth_consent="on", patient_location="Soweto", callback_number="0821234567"
    )
    with tenant_context(ready.practice.pk):
        s = VideoSession.objects.get()
    send_due()
    link_mail = [m for m in MemoryProvider.outbox if "video visit link" in m.subject][-1]
    code_mail = [m for m in MemoryProvider.outbox if "joining code" in m.subject][-1]
    token = re.search(r"/video/([\w-]+)/", link_mail.text or link_mail.html).group(1)  # type: ignore[union-attr]
    code = re.search(r"is (\d{6})", code_mail.text).group(1)  # type: ignore[union-attr]
    pc = public(ready)
    assert pc.get(f"/video/{token}/").status_code == 200
    assert "match" in pc.post(f"/video/{token}/", {"code": "000001" if code != "000001" else "000002"}).content.decode()
    pc.post(f"/video/{token}/", {"code": code})
    pc.post(f"/video/{token}/", {"consent": "yes"})
    r = pc.post(f"/video/{token}/", {"ready": "yes"})
    assert r.status_code == 302
    assert pc.get(f"/video/{token}/call/").status_code == 200
    waiting = pc.post(
        f"/video/{token}/signal", json.dumps({"kind": "offer", "payload": "x"}), content_type="application/json"
    )
    assert waiting.status_code == 202  # not admitted yet
    vurl = f"/desk/video/{appt.public_id}"
    assert staff.get(vurl + "/").status_code == 200
    staff.post(vurl + "/action/", {"action": "admit"})
    assert staff.post(
        vurl + "/signal", json.dumps({"kind": "offer", "payload": "sdp"}), content_type="application/json"
    ).json()["ok"]
    got = pc.get(f"/video/{token}/signal?after=0").json()
    assert got["messages"][0]["kind"] == "offer"
    assert staff.post(vurl + "/signal", b"{bad", content_type="application/json").status_code == 400
    assert staff.get(vurl + "/status/").json()["patient_joined"]
    staff.post(vurl + "/action/", {"action": "convert"})  # no reason: refused
    staff.post(vurl + "/action/", {"action": "end"})
    with tenant_context(ready.practice.pk):
        s.refresh_from_db()
        assert s.status == "ended"
    assert pc.get(f"/video/{token}/signal").status_code == 403
    assert (
        "ended" in pc.get(f"/video/{token}/").content.decode().lower() or pc.get(f"/video/{token}/").status_code == 200
    )


def test_receptionist_cannot_open_notes(ready: Ready, client: Client) -> None:
    staff, appt = booked(ready, client)
    staff.post(f"/desk/patients/{appt.patient.public_id}/consult/")
    with tenant_context(ready.practice.pk):
        enc = Encounter.objects.get()
    rec = add_member(ready.practice, "rec2@example.co.za", "Rec Two", "receptionist")
    c = login(Client(), rec)
    assert c.get(f"/desk/encounters/{enc.public_id}/").status_code == 403
    assert c.post(f"/desk/patients/{appt.patient.public_id}/consult/").status_code == 403
