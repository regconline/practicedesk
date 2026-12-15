"""Privacy services: request handling, the processing-register check, full export and retention."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from datetime import date, timedelta
from typing import Any

from django.apps import apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from audit.services import record
from patients.models import Patient
from practices.models import Practice
from privacy.models import PrivacyRequest, ProcessingActivity

REQUEST_DAYS = 30
ADULT_RETENTION_YEARS = 6
MINOR_RETENTION_AGE = 21

# Every tenant model that holds personal information must be covered by a register entry.
PERSONAL_MODELS = [
    "patients.Patient",
    "patients.Relationship",
    "patients.ConsentRecord",
    "bookings.Appointment",
    "clinical.Encounter",
    "clinical.ClinicalNote",
    "clinical.ClinicalDocument",
    "clinical.Result",
    "billing.Invoice",
    "billing.Payment",
    "telehealth.VideoSession",
    "portal.DocumentShare",
    "audit.AuditEvent",
    "notifications.OutboxMessage",
]


def open_request(patient: Patient, kind: str, details: str = "") -> PrivacyRequest:
    r: PrivacyRequest = PrivacyRequest.objects.create(
        patient=patient, kind=kind, details=details[:2000], due_on=timezone.localdate() + timedelta(days=REQUEST_DAYS)
    )
    record(
        "privacy.request_opened",
        target_type="privacy_request",
        target_id=r.public_id,
        patient_ref=patient.public_id,
        details={"kind": kind},
    )
    return r


@transaction.atomic
def close_request(r: PrivacyRequest, staff: Any, status: str, outcome: str) -> None:
    if status not in (
        PrivacyRequest.Status.DONE,
        PrivacyRequest.Status.REFUSED,
        PrivacyRequest.Status.IDENTITY_CONFIRMED,
    ):
        raise ValidationError("Unknown status.")
    if status == PrivacyRequest.Status.REFUSED and len(outcome.strip()) < 10:
        raise ValidationError("Give the reasons for refusing, so the patient can be told.")
    r.status, r.outcome, r.handled_by = status, outcome[:4000], staff
    if status != PrivacyRequest.Status.IDENTITY_CONFIRMED:
        r.closed_at = timezone.now()
    r.save()
    record(
        "privacy.request_updated",
        target_type="privacy_request",
        target_id=r.public_id,
        patient_ref=r.patient.public_id,
        details={"status": status},
    )


def register_problems() -> list[str]:
    """Automated check: every personal-data model is registered, and nothing leaves SA without a safeguard."""
    problems = []
    covered = set(ProcessingActivity.objects.values_list("model_label", flat=True))
    for label in PERSONAL_MODELS:
        if label not in covered:
            problems.append(f"No register entry for {label}.")
    for a in ProcessingActivity.objects.all():
        if a.leaves_south_africa and not a.safeguard.strip():
            problems.append(f"{a.name} leaves South Africa without a recorded safeguard.")
        if a.region and a.region != settings.AZURE_REGION:
            problems.append(f"{a.name} is in {a.region}, not {settings.AZURE_REGION}.")
    return problems


def retention_until(patient: Patient, practice: Practice) -> date:
    """HPCSA booklet 9: 6 years after the last entry; minors until 21; plus any extra years the practice sets."""
    last = patient.updated_at.date() if getattr(patient, "updated_at", None) else timezone.localdate()
    until = last.replace(year=last.year + ADULT_RETENTION_YEARS)
    if patient.date_of_birth:
        at21 = patient.date_of_birth.replace(year=patient.date_of_birth.year + MINOR_RETENTION_AGE)
        until = max(until, at21)
    extra = practice.retention_extra_years or 0
    return until.replace(year=until.year + extra)


def due_for_review(practice: Practice) -> list[Patient]:
    today = timezone.localdate()
    return [p for p in Patient.objects.filter(is_archived=True) if retention_until(p, practice) <= today]


def _rows(model_label: str) -> tuple[list[str], list[list[str]]]:
    model = apps.get_model(model_label)
    fields = list(model._meta.concrete_fields)
    names = [f.attname for f in fields]
    rows = []
    for obj in model.objects.all().iterator():
        rows.append([str(getattr(obj, n)) if getattr(obj, n) is not None else "" for n in names])
    return names, rows


def full_export(practice: Practice) -> bytes:
    """Everything the practice holds, as CSV files in a zip, plus stored documents. Available even when paused."""
    buf = io.BytesIO()
    from clinical.models import ClinicalDocument, StoredFile
    from core.files import get_store

    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        manifest: dict[str, Any] = {"practice": practice.name, "exported_at": timezone.now().isoformat(), "files": []}
        for label in [
            *PERSONAL_MODELS,
            "practices.Service",
            "practices.PractitionerProfile",
            "billing.InvoiceLine",
            "billing.CreditNote",
            "clinical.Diagnosis",
            "clinical.Allergy",
            "clinical.Medication",
            "clinical.VitalSet",
            "clinical.NoteAddendum",
        ]:
            if label in ("audit.AuditEvent", "notifications.OutboxMessage"):
                continue
            names, rows = _rows(label)
            out = io.StringIO()
            w = csv.writer(out)
            w.writerow(names)
            w.writerows(rows)
            z.writestr(f"{label}.csv", out.getvalue())
            manifest["files"].append({"name": f"{label}.csv", "rows": len(rows)})
        store = get_store("documents")
        for d in ClinicalDocument.objects.filter(pdf__isnull=False).select_related("pdf"):
            pdf: StoredFile = d.pdf
            try:
                z.writestr(f"documents/{d.public_id}.pdf", store.get(pdf.storage_path))
            except FileNotFoundError:
                manifest.setdefault("missing", []).append(str(d.public_id))
        z.writestr("manifest.json", json.dumps(manifest, indent=2))
    record("practice.exported", details={"bytes": buf.tell()})
    return buf.getvalue()
