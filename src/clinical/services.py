"""Clinical rules: who may see and sign, locked notes, addenda, documents, sealing, verification and cancellation."""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime
from typing import Any

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpRequest
from django.template.loader import render_to_string
from django.utils import timezone

from accounts.services import has_recent_mfa
from audit.services import record
from clinical.models import (
    Allergy,
    CancellationApproval,
    ClinicalDocument,
    ClinicalNote,
    Encounter,
    Medication,
    NoteAddendum,
    StoredFile,
    VerificationRecord,
)
from clinical.seal import SealError, get_seal_provider, get_signature_provider
from core.files import get_store, new_path, sha256
from core.middleware import device_label
from practices.models import Practice
from staff.models import Membership
from staff.permissions import Cap, Role
from staff.services import can

BATCH_LIMIT = 20


# ---------- Access ----------


def can_read_note(m: Membership, note: ClinicalNote) -> bool:
    if not can(m, Cap.CLINICAL_NOTES):
        return False
    if note.is_psychology:
        return note.author_id == m.pk or (m.role == Role.OWNER and m.is_registered_practitioner)
    return True


def require_signer(request: HttpRequest, m: Membership, *, action: str) -> None:
    """Only a verified, registered practitioner with a second factor from the last 5 minutes may sign.

    Reception, owners without registration, RegC staff and jobs can never sign; they may prepare drafts only.
    """
    profile = getattr(m, "practitioner", None)
    if not can(m, Cap.CLINICAL_SIGN) or profile is None or not profile.is_verified or not m.user.is_active:
        record(action, result="denied", role=m.role, reason="not a verified registered practitioner")
        raise PermissionDenied
    if not has_recent_mfa(request):
        raise _StepUpNeeded


class _StepUpNeeded(Exception):  # noqa: N818
    pass


StepUpNeeded = _StepUpNeeded


def _session_ref(request: HttpRequest) -> str:
    key = getattr(request.session, "session_key", "") or ""
    return hashlib.sha256(key.encode()).hexdigest()[:16]


# ---------- Notes ----------


def note_hash(note: ClinicalNote) -> str:
    payload = json.dumps({f: getattr(note, f) for f in ClinicalNote.TEXT_FIELDS}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


@transaction.atomic
def save_draft(note: ClinicalNote, m: Membership, data: dict[str, str], expected_version: int) -> ClinicalNote:
    """Autosave. Refuses if someone else saved first (version check) or the note is signed."""
    locked: ClinicalNote = ClinicalNote.objects.select_for_update().get(pk=note.pk)
    if locked.status == ClinicalNote.Status.SIGNED:
        raise ValidationError("This note is signed and locked. Add an addendum instead.")
    if locked.author_id != m.pk:
        record("note.edit", result="denied", target_type="note", target_id=note.public_id)
        raise PermissionDenied
    if locked.version != expected_version:
        raise ValidationError("This note was changed elsewhere. Reload to see the latest version before saving.")
    for f in ClinicalNote.TEXT_FIELDS:
        if f in data:
            setattr(locked, f, data[f][:20000])
    locked.version += 1
    locked.save()
    return locked


@transaction.atomic
def sign_note(request: HttpRequest, note: ClinicalNote, m: Membership) -> None:
    require_signer(request, m, action="note.signed")
    locked = ClinicalNote.objects.select_for_update().get(pk=note.pk)
    if locked.status == ClinicalNote.Status.SIGNED:
        raise ValidationError("Already signed.")
    if locked.author_id != m.pk:
        record("note.signed", result="denied", target_type="note", target_id=note.public_id, role=m.role)
        raise PermissionDenied
    if not any(getattr(locked, f).strip() for f in ClinicalNote.TEXT_FIELDS):
        raise ValidationError("The note is empty.")
    locked.status = ClinicalNote.Status.SIGNED
    locked.signed_at = timezone.now()
    locked.signed_by = m.user
    locked.sign_method = "platform-mfa"
    locked.sign_device = device_label(request)
    locked.sign_session_ref = _session_ref(request)
    locked.content_hash = note_hash(locked)
    locked.save()
    record(
        "note.signed",
        target_type="note",
        target_id=locked.public_id,
        patient_ref=locked.encounter.patient.public_id,
        role=m.role,
        details={"method": locked.sign_method},
    )


def batch_sign_notes(request: HttpRequest, notes: list[ClinicalNote], m: Membership) -> int:
    if len(notes) > BATCH_LIMIT:
        raise ValidationError(f"Sign at most {BATCH_LIMIT} notes at a time.")
    for n in notes:
        sign_note(request, n, m)
    return len(notes)


@transaction.atomic
def add_addendum(request: HttpRequest, note: ClinicalNote, m: Membership, text: str, reason: str) -> NoteAddendum:
    require_signer(request, m, action="note.addendum")
    if note.status != ClinicalNote.Status.SIGNED:
        raise ValidationError("Edit the draft directly; addenda are for signed notes.")
    if not text.strip() or not reason.strip():
        raise ValidationError("An addendum needs text and a reason.")
    add: NoteAddendum = NoteAddendum.objects.create(
        note=note,
        author=m,
        text=text[:20000],
        reason=reason[:300],
        signed_at=timezone.now(),
        sign_method="platform-mfa",
    )
    record(
        "note.addendum",
        target_type="note",
        target_id=note.public_id,
        patient_ref=note.encounter.patient.public_id,
        reason=reason,
    )
    return add


# ---------- Documents ----------

REQUIRED_FIELDS: dict[str, list[str]] = {
    ClinicalDocument.Kind.PRESCRIPTION: ["items"],
    ClinicalDocument.Kind.SICK_NOTE: ["examined_at", "unfit_from", "unfit_to", "basis"],
    ClinicalDocument.Kind.REFERRAL: ["recipient", "reason", "urgency"],
    ClinicalDocument.Kind.LAB_REQUEST: ["tests", "recipient", "clinical_information"],
    ClinicalDocument.Kind.VISIT_SUMMARY: ["plan"],
    ClinicalDocument.Kind.CONSENT_FORM: ["title", "signatory", "relationship", "method"],
    ClinicalDocument.Kind.LETTER: ["recipient", "purpose", "body"],
}


def safety_alerts(doc: ClinicalDocument) -> list[str]:
    """Allergy and duplicate-medicine prompts from the patient's file. Not a full interaction check."""
    if doc.kind != ClinicalDocument.Kind.PRESCRIPTION:
        return []
    content = json.loads(doc.content or "{}")
    alerts = []
    allergies = [a.substance.lower() for a in Allergy.objects.filter(patient=doc.patient, is_active=True)]
    current = [m.name.lower() for m in Medication.objects.filter(patient=doc.patient, is_active=True)]
    for item in content.get("items", []):
        name = str(item.get("medicine", "")).lower()
        if any(a and (a in name or name in a) for a in allergies):
            alerts.append(f"Allergy recorded that may match {item.get('medicine')}.")
        if any(c and (c in name or name in c) for c in current):
            alerts.append(f"{item.get('medicine')} may duplicate a current medicine.")
    return alerts


def validate_content(kind: str, content: dict[str, Any]) -> None:
    missing = [f for f in REQUIRED_FIELDS.get(kind, []) if not content.get(f)]
    if missing:
        raise ValidationError(f"Missing: {', '.join(missing)}")
    if kind == ClinicalDocument.Kind.PRESCRIPTION:
        for item in content["items"]:
            for f in ("medicine", "dosage_form", "strength", "quantity", "directions"):
                if not str(item.get(f, "")).strip():
                    raise ValidationError(f"Each medicine needs {f.replace('_', ' ')}.")
            if item.get("schedule") == "6" and not item.get("quantity_words"):
                raise ValidationError("Schedule 6: write the quantity in figures and words.")


def create_document(
    m: Membership, encounter: Encounter, kind: str, content: dict[str, Any], *, diagnosis_consent: bool = False
) -> ClinicalDocument:
    if not (can(m, Cap.CLINICAL_NOTES) or can(m, Cap.VITALS)):
        record("document.create", result="denied", role=m.role)
        raise PermissionDenied
    if kind == ClinicalDocument.Kind.PRESCRIPTION:
        note = getattr(encounter, "note", None)
        # A documented evaluation and history must exist before any prescription (Booklet 10).
        if note is None or not (note.history.strip() or note.examination.strip() or note.free_text.strip()):
            raise ValidationError("Record the history and evaluation in the note before prescribing.")
    doc: ClinicalDocument = ClinicalDocument.objects.create(
        patient=encounter.patient,
        encounter=encounter,
        practitioner=encounter.practitioner,
        kind=kind,
        content=json.dumps(content),
        created_by=m,
        diagnosis_consent=diagnosis_consent,
    )
    record(
        "document.created",
        target_type="document",
        target_id=doc.public_id,
        patient_ref=doc.patient.public_id,
        document_version=doc.version,
    )
    return doc


def render_pdf(doc: ClinicalDocument, verify_code: str) -> bytes:
    """Server-side PDF from the locked record. No scripts, no remote resources, embedded fonts."""
    import weasyprint

    practice = Practice.objects.get(pk=doc.practice_id)
    content = json.loads(doc.content)
    verify_url = f"{settings.PUBLIC_BASE_URL}/verify/{verify_code}"
    import segno

    qr_svg = segno.make(verify_url, error="m").svg_inline(scale=3)
    html = render_to_string(
        f"clinical/pdf/{doc.kind}.html",
        {
            "doc": doc,
            "c": content,
            "p": doc.patient,
            "practice": practice,
            "prof": doc.practitioner,
            "verify_url": verify_url,
            "verify_base": f"{settings.PUBLIC_BASE_URL}/verify",
            "qr_svg": qr_svg,
            "show_diagnosis": doc.diagnosis_consent,
            "issued_at": timezone.localtime(),
            "print_and_sign": doc.kind == ClinicalDocument.Kind.PRESCRIPTION and not get_signature_provider().connected,
        },
    )

    def no_fetch(url: str, timeout: int = 10, ssl_context: Any = None) -> dict[str, Any]:
        raise ValueError("External resources are not allowed in documents.")

    return bytes(weasyprint.HTML(string=html, url_fetcher=no_fetch).write_pdf(pdf_variant="pdf/a-3b"))


@transaction.atomic
def issue(request: HttpRequest, doc: ClinicalDocument, m: Membership) -> str:
    """Sign (as the practitioner, platform level), render, seal and lock. Returns the verification code.

    If sealing or validation fails, nothing is issued: the document stays a draft.
    """
    require_signer(request, m, action="document.issued")
    doc = ClinicalDocument.objects.select_for_update().get(pk=doc.pk)
    if doc.status != ClinicalDocument.Status.DRAFT:
        raise ValidationError("Only drafts can be issued.")
    if getattr(m, "practitioner", None) is None or doc.practitioner_id != m.practitioner.pk:
        record("document.issued", result="denied", target_type="document", target_id=doc.public_id, role=m.role)
        raise PermissionDenied
    validate_content(doc.kind, json.loads(doc.content))
    code = secrets.token_urlsafe(16)  # 128 bits
    pdf = render_pdf(doc, code)
    try:
        sealed = get_seal_provider().seal(pdf, reason=f"Issued by PracticeDesk for {doc.practitioner.registered_name}")
    except SealError:
        record("document.issued", result="failed", target_type="document", target_id=doc.public_id)
        raise
    path = new_path(doc.practice_id, ".pdf")
    get_store("documents").put(path, sealed.pdf)
    digest = sha256(sealed.pdf)
    stored = StoredFile.objects.create(
        name=f"{doc.kind}-{doc.public_id}.pdf",
        content_type="application/pdf",
        size=len(sealed.pdf),
        sha256=digest,
        storage_path=path,
    )
    now = timezone.now()
    doc.pdf, doc.pdf_sha256 = stored, digest
    doc.status = ClinicalDocument.Status.ISSUED
    doc.issued_at, doc.issued_by = now, m.user
    doc.verification_hash = hashlib.sha256(code.encode()).hexdigest()
    doc.seal_key_id, doc.seal_certificate_serial, doc.validation_report = (
        sealed.key_id,
        sealed.certificate_serial,
        sealed.report,
    )
    doc.print_and_sign_required = (
        doc.kind == ClinicalDocument.Kind.PRESCRIPTION and not get_signature_provider().connected
    )
    doc.practitioner_signature = "none"
    doc.sign_method, doc.sign_device, doc.sign_session_ref = (
        "platform-mfa",
        device_label(request),
        _session_ref(request),
    )
    doc.save()
    VerificationRecord.objects.create(
        code_hash=doc.verification_hash,
        practice_id=doc.practice_id,
        document_public_id=doc.public_id,
        kind=doc.get_kind_display(),
        status="valid",
        issued_at=now,
        practice_name=Practice.objects.get(pk=doc.practice_id).name,
        practitioner_name=doc.practitioner.registered_name,
        patient_initials=doc.patient.initials,
        pdf_sha256=digest,
    )
    record(
        "document.issued",
        target_type="document",
        target_id=doc.public_id,
        patient_ref=doc.patient.public_id,
        document_version=doc.version,
        details={"seal": sealed.key_id[:60], "print_and_sign": doc.print_and_sign_required},
    )
    return code


def read_pdf(doc: ClinicalDocument, *, action: str = "document.downloaded") -> bytes:
    """Every view and download is logged first. If the log can't be written, the file is not returned."""
    if doc.pdf is None:
        raise ValidationError("This document has no issued file.")
    record(
        action,
        target_type="document",
        target_id=doc.public_id,
        patient_ref=doc.patient.public_id,
        document_version=doc.version,
    )
    data = get_store("documents").get(doc.pdf.storage_path)
    if sha256(data) != doc.pdf_sha256:
        record("document.integrity_failed", result="failed", target_type="document", target_id=doc.public_id)
        raise ValidationError("The stored file does not match its fingerprint. It was not opened.")
    return data


def _set_public_status(doc: ClinicalDocument, status: str) -> None:
    VerificationRecord.objects.filter(document_public_id=doc.public_id).update(
        status=status, status_changed_at=timezone.now()
    )


@transaction.atomic
def cancel(doc: ClinicalDocument, m: Membership, reason: str) -> bool:
    """The signing practitioner cancels at once.

    Otherwise the owner and another registered practitioner must both approve.

    Returns True when the document is now cancelled.
    """
    if not reason.strip():
        raise ValidationError("Give a reason.")
    doc = ClinicalDocument.objects.select_for_update().get(pk=doc.pk)
    if doc.status != ClinicalDocument.Status.ISSUED:
        raise ValidationError("Only issued documents can be cancelled.")
    is_signer = doc.issued_by_id == m.user_id
    if not is_signer:
        if not (m.role == Role.OWNER or (m.is_registered_practitioner and can(m, Cap.CLINICAL_SIGN))):
            record("document.cancelled", result="denied", target_type="document", target_id=doc.public_id, role=m.role)
            raise PermissionDenied
        CancellationApproval.objects.get_or_create(document=doc, approver=m, defaults={"reason": reason[:300]})
        approvers = list(CancellationApproval.objects.filter(document=doc).select_related("approver"))
        owners = {a.approver_id for a in approvers if a.approver.role == Role.OWNER}
        practitioners = {
            a.approver_id
            for a in approvers
            if a.approver.is_registered_practitioner and a.approver.user_id != doc.issued_by_id
        }
        two_people = any(o != p for o in owners for p in practitioners)
        record("document.cancel_approved", target_type="document", target_id=doc.public_id, reason=reason)
        if not two_people:
            return False
    doc.status = ClinicalDocument.Status.CANCELLED
    doc.cancel_reason, doc.cancelled_at, doc.cancelled_by = reason[:300], timezone.now(), m.user
    doc.save()
    _set_public_status(doc, "cancelled")
    record(
        "document.cancelled",
        target_type="document",
        target_id=doc.public_id,
        patient_ref=doc.patient.public_id,
        reason=reason,
        document_version=doc.version,
    )
    return True


@transaction.atomic
def replace(doc: ClinicalDocument, m: Membership, new_content: dict[str, Any], reason: str) -> ClinicalDocument:
    """Make a new draft version. When it is issued, the old one shows Replaced."""
    if doc.status != ClinicalDocument.Status.ISSUED:
        raise ValidationError("Only issued documents can be replaced.")
    if doc.issued_by_id != m.user_id:
        raise PermissionDenied
    new: ClinicalDocument = ClinicalDocument.objects.create(
        patient=doc.patient,
        encounter=doc.encounter,
        practitioner=doc.practitioner,
        kind=doc.kind,
        content=json.dumps(new_content),
        version=doc.version + 1,
        replaces=doc,
        created_by=m,
        diagnosis_consent=doc.diagnosis_consent,
    )
    record("document.replacement_started", target_type="document", target_id=doc.public_id, reason=reason)
    return new


def on_issued_replacement(new: ClinicalDocument) -> None:
    old = new.replaces
    if old is not None and old.status == ClinicalDocument.Status.ISSUED:
        old.status = ClinicalDocument.Status.REPLACED
        old.save(update_fields=["status"])
        _set_public_status(old, "replaced")
        record("document.replaced", target_type="document", target_id=old.public_id, document_version=old.version)


# ---------- Public verification ----------

RESULTS = ("Valid", "Altered", "Cancelled", "Replaced", "Expired", "Cannot confirm", "Not found")


def verify_code(code: str) -> tuple[str, VerificationRecord | None]:
    rec = VerificationRecord.objects.filter(code_hash=hashlib.sha256(code.encode()).hexdigest()).first()
    if rec is None:
        return "Not found", None
    return {"valid": "Valid", "cancelled": "Cancelled", "replaced": "Replaced"}.get(rec.status, "Cannot confirm"), rec


def verify_upload(code: str, pdf: bytes) -> tuple[str, VerificationRecord | None]:
    """Fingerprint and seal check. Never says Valid when a check could not be completed."""
    status, rec = verify_code(code)
    if rec is None:
        return status, None
    if sha256(pdf) != rec.pdf_sha256:
        return "Altered", rec
    try:
        report = get_seal_provider().validate(pdf)
    except Exception:
        return "Cannot confirm", rec
    if report.get("result") == "altered":
        return "Altered", rec
    if report.get("result") != "valid":
        return "Cannot confirm", rec
    return status, rec


def utc_now() -> datetime:
    return datetime.now(UTC)
