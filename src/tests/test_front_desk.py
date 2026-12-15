"""Phase 4 front desk and Phase 5 extras.

Patient files, staff bookings, time blocks, moves, queue, prescriptions, results and the ICD-10 import.
"""

from __future__ import annotations

import datetime as dt
import io
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client
from django.utils import timezone

from bookings.models import Appointment
from bookings.slots import TZ
from clinical.models import ClinicalDocument, Encounter, ICD10Code, ICD10Release, Result
from core.context import tenant_context
from patients.models import Patient
from tests.conftest import Ready, login

pytestmark = pytest.mark.django_db


def new_patient(c: Client, **over: Any) -> Patient:
    data = {
        "first_names": "Zanele",
        "surname": "Khumalo",
        "date_of_birth": "1980-01-01",
        "sex": "F",
        "id_number": "8001015009087",
        "mobile": "0827770000",
        "email": "zanele@example.co.za",
    }
    data.update(over)
    r = c.post("/desk/patients/new/", data)
    assert r.status_code in (200, 302), r.content.decode()[-500:]
    return Patient.objects.filter(surname=data["surname"]).order_by("-id").first()  # type: ignore[return-value]


def test_patient_files(ready: Ready, client: Client) -> None:
    c = login(client, ready.owner)
    assert c.get("/desk/patients/new/").status_code == 200
    bad = c.post(
        "/desk/patients/new/",
        {"first_names": "X", "surname": "Y", "date_of_birth": "1990-01-01", "sex": "F", "id_number": "123"},
    )
    assert bad.status_code == 200
    with tenant_context(ready.practice.pk):
        pass
    c.post(
        "/desk/patients/new/",
        {
            "first_names": "Zanele",
            "surname": "Khumalo",
            "date_of_birth": "1980-01-01",
            "sex": "F",
            "mobile": "0827770000",
        },
    )
    dup = c.post(
        "/desk/patients/new/",
        {
            "first_names": "Zanele",
            "surname": "Khumalo",
            "date_of_birth": "1980-01-01",
            "sex": "F",
            "mobile": "0827770000",
        },
    )
    assert dup.status_code == 200  # possible duplicate shown first
    c.post(
        "/desk/patients/new/",
        {
            "first_names": "Zanele",
            "surname": "Khumalo",
            "date_of_birth": "1980-01-01",
            "sex": "F",
            "create_anyway": "yes",
        },
    )
    with tenant_context(ready.practice.pk):
        keep, other = list(Patient.objects.filter(surname="Khumalo").order_by("id"))[:2]
    assert c.get("/desk/patients/?q=Khumalo").status_code == 200
    assert c.get(f"/desk/patients/{keep.public_id}/edit/").status_code == 200
    c.post(
        f"/desk/patients/{keep.public_id}/edit/",
        {
            "first_names": "Zanele",
            "surname": "Khumalo",
            "date_of_birth": "1980-01-01",
            "sex": "F",
            "mobile": "0827770001",
            "email": "zk@example.co.za",
        },
    )
    assert c.get(f"/desk/patients/{keep.public_id}/link/").status_code == 200
    c.post(
        f"/desk/patients/{keep.public_id}/link/",
        {"name": "Mother Khumalo", "kind": "parent", "mobile": "0820000000", "may_book": "on"},
    )
    assert c.get(f"/desk/patients/{keep.public_id}/merge/?other={other.public_id}").status_code == 200
    c.post(f"/desk/patients/{keep.public_id}/merge/", {"other": str(other.public_id), "reason": "Same person"})
    with tenant_context(ready.practice.pk):
        other.refresh_from_db()
        assert other.merged_into_id == keep.pk
    c.post(f"/desk/patients/{other.public_id}/unmerge/", {"reason": "Wrong merge"})
    with tenant_context(ready.practice.pk):
        other.refresh_from_db()
        assert other.merged_into_id is None
        from patients.models import ConsentRecord

        consent = ConsentRecord.objects.create(
            patient=keep, kind="marketing", version="1", text="x", given_by="Patient"
        )
    c.post(f"/desk/consents/{consent.public_id}/withdraw/", {"reason": "Asked to stop"})
    with tenant_context(ready.practice.pk):
        consent.refresh_from_db()
        assert consent.withdrawn_at


def test_staff_booking_block_move_queue_and_tablet(ready: Ready, client: Client) -> None:
    c = login(client, ready.owner)
    with tenant_context(ready.practice.pk):
        from patients.services import create_patient

        p = create_patient(
            first_names="Musa",
            surname="Ndlovu",
            date_of_birth=dt.date(1975, 6, 6),
            mobile="0825550000",
            email="musa@example.co.za",
        )
    day = timezone.localdate() + dt.timedelta(days=2)
    start = dt.datetime.combine(day, dt.time(11), tzinfo=TZ)
    assert c.get(f"/desk/calendar/new/?patient={p.public_id}").status_code == 200
    r = c.post(
        "/desk/calendar/new/",
        {
            "patient": str(p.public_id),
            "service": ready.service.pk,
            "practitioner": ready.practitioner.pk,
            "starts_at": start.strftime("%Y-%m-%dT%H:%M"),
            "visit_type": "in_person",
            "source": "phone",
            "payment_choice": "cash",
            "quoted_fee": "550.00",
            "repeat_weeks": "1",
        },
    )
    assert r.status_code == 302, r.content.decode()[-800:]
    with tenant_context(ready.practice.pk):
        appts = list(Appointment.objects.order_by("starts_at"))
    assert len(appts) == 2 and appts[0].status == "confirmed"
    clash = c.post(
        "/desk/calendar/new/",
        {
            "patient": str(p.public_id),
            "service": ready.service.pk,
            "practitioner": ready.practitioner.pk,
            "starts_at": start.strftime("%Y-%m-%dT%H:%M"),
            "visit_type": "in_person",
            "source": "phone",
            "payment_choice": "cash",
            "quoted_fee": "550.00",
        },
    )
    assert clash.status_code == 200  # no double booking
    assert c.get("/desk/calendar/block/").status_code == 200
    blk = c.post(
        "/desk/calendar/block/",
        {
            "practitioner": ready.practitioner.pk,
            "starts_at": f"{day}T14:00",
            "ends_at": f"{day}T15:00",
            "reason": "Meeting",
        },
    )
    assert blk.status_code == 302, blk.content.decode()[-1500:]
    a = appts[0]
    assert c.get(f"/desk/bookings/{a.public_id}/move/").status_code == 200
    c.post(
        f"/desk/bookings/{a.public_id}/move/",
        {
            "starts_at": f"{day}T12:00",
            "confirmed": "yes",
            "practitioner": str(ready.practitioner.public_id),
            "notify": "on",
        },
    )
    with tenant_context(ready.practice.pk):
        a.refresh_from_db()
        assert timezone.localtime(a.starts_at, TZ).hour == 12
    c.post(
        f"/desk/bookings/{a.public_id}/move/", {"starts_at": f"{day}T14:15", "confirmed": "yes"}
    )  # inside the block: refused
    with tenant_context(ready.practice.pk):
        a.refresh_from_db()
        assert timezone.localtime(a.starts_at, TZ).hour == 12
    c.post(f"/desk/reception/{a.public_id}/queue/", {"queue": "ready"})
    assert c.post(f"/desk/reception/{a.public_id}/queue/", {"queue": "nonsense"}).status_code == 400
    c.post("/desk/reception/running-late/", {"practitioner": str(ready.practitioner.public_id), "minutes": "20"})
    assert c.get(f"/desk/reception/{a.public_id}/tablet/").status_code == 200
    c.post(
        f"/desk/reception/{a.public_id}/tablet/",
        {"mobile": "0825550001", "email": "musa2@example.co.za", "address": "2 Side St", "emergency_contact": "Wife"},
    )
    with tenant_context(ready.practice.pk):
        p.refresh_from_db()
        assert p.mobile == "0825550001"
    locked = c.get(f"/desk/calendar/?date={day}&view=week")
    assert locked.status_code == 302 and locked["Location"].startswith(
        "/session/unlock/"
    )  # the tablet hand-off locks the staff screen


def test_prescription_results_and_batch_sign(ready: Ready, client: Client, settings: Any) -> None:
    c = login(client, ready.owner)
    with tenant_context(ready.practice.pk):
        from patients.services import create_patient

        p = create_patient(first_names="Ayanda", surname="Mthembu", date_of_birth=dt.date(1988, 8, 8))
    c.post(f"/desk/patients/{p.public_id}/consult/")
    with tenant_context(ready.practice.pk):
        enc = Encounter.objects.get()
    base = f"/desk/encounters/{enc.public_id}"
    rx = {
        "kind": "prescription",
        "medicine_0": "Amoxicillin",
        "dosage_form_0": "capsule",
        "strength_0": "500 mg",
        "quantity_0": "15",
        "directions_0": "One three times a day for 5 days",
    }
    c.post(base + "/documents/new/?kind=prescription", rx)
    with tenant_context(ready.practice.pk):
        assert not ClinicalDocument.objects.exists()  # no evaluation recorded yet
        v = str(enc.note.version)
    c.post(base + "/autosave/", {"version": v, "history": "Cough", "examination": "Crackles"})
    assert c.get(base + "/documents/new/?kind=prescription").status_code == 200
    c.post(base + "/documents/new/?kind=prescription", {**rx, "schedule_0": "6"})  # S6 needs words
    c.post(base + "/documents/new/?kind=prescription", rx)
    with tenant_context(ready.practice.pk):
        doc = ClinicalDocument.objects.get()
    assert "Print and sign in ink" in c.get(f"/desk/documents/{doc.public_id}/").content.decode()
    pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
    c.post(
        base + "/results/", {"title": "FBC", "file": SimpleUploadedFile("fbc.pdf", pdf, content_type="application/pdf")}
    )
    c.post(
        base + "/results/",
        {"title": "bad", "file": SimpleUploadedFile("x.exe", b"MZ....", content_type="application/pdf")},
    )
    with tenant_context(ready.practice.pk):
        r = Result.objects.get()
    f = c.get(f"/desk/results/{r.public_id}/file/")
    assert f.status_code == 200 and f.content == pdf
    c.post(f"/desk/results/{r.public_id}/review/", {"comment": "Normal"})
    with tenant_context(ready.practice.pk):
        r.refresh_from_db()
        assert r.reviewed_at
    assert c.get("/desk/clinical/sign-batch/").status_code == 200
    c.post("/desk/clinical/sign-batch/", {"notes": [str(enc.note.public_id)]})
    with tenant_context(ready.practice.pk):
        enc.note.refresh_from_db()
        assert enc.note.status == "signed"
    c.post(base + "/record/", {"kind": "mode", "mode": "phone"})  # needs a reason
    c.post(base + "/record/", {"kind": "mode", "mode": "phone", "reason": "Patient could not travel"})
    c.post(
        base + "/record/",
        {"kind": "remote", "remote_suitability": "Suitable", "identity_confirmed": "on", "location_confirmed": "Home"},
    )
    c.post(
        base + "/record/",
        {"kind": "immunisation", "vaccine": "Influenza", "given_on": timezone.localdate().isoformat()},
    )
    with tenant_context(ready.practice.pk):
        enc.refresh_from_db()
        assert enc.mode == "phone" and enc.identity_confirmed


def test_icd10_import_command(tmp_path: Any, db: Any) -> None:
    path = tmp_path / "icd.csv"
    path.write_text(
        "ICD10_Code,WHO_Full_Desc,Valid_Clinical_Use,Valid_Primary\n"
        "J06.9,Acute URTI,Y,Y\nR69,Illness unspecified,Y,N\n,,,\n"
    )
    out = io.StringIO()
    call_command(
        "import_icd10",
        str(path),
        "--release",
        "SA-MIT-test",
        "--source",
        "test file",
        "--licence-confirmed-by",
        "Test Attorney",
        "--activate",
        stdout=out,
    )
    rel = ICD10Release.objects.get(version="SA-MIT-test")
    assert rel.is_active and ICD10Code.objects.filter(release=rel).count() == 2
    assert not ICD10Code.objects.get(code="R69").valid_primary


def test_create_regc_admin_command(db: Any, monkeypatch: Any) -> None:
    import getpass

    answers = iter(["a long enough password 1", "a long enough password 1"])
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": next(answers))
    out = io.StringIO()
    call_command("create_regc_admin", "--email", "boss@regcdigital.co.za", "--name", "Boss Person", stdout=out)
    from accounts.models import User

    u = User.objects.get(email="boss@regcdigital.co.za")
    assert u.is_regc_admin and u.is_staff
