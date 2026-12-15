"""Portal sign-in and secure delivery: a notice, never the document; one-time codes; 5-minute file links."""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta
from typing import Any

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from audit.services import record
from clinical.models import ClinicalDocument
from notifications.services import queue_email
from patients.models import ConsentRecord, Patient, Relationship
from portal.models import DocumentShare, PortalCode
from practices.models import Practice
from staff.models import Membership

CODE_TTL = timedelta(minutes=10)
SHARE_TTL = timedelta(hours=72)
FILE_LINK_SECONDS = 300
MAX_ATTEMPTS = 5


def _h(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def booking_host(practice: Practice) -> str:
    host = practice.hosts.filter(verified_at__isnull=False).first()
    return f"https://{host.hostname}" if host else ""


def request_code(identifier: str, date_of_birth: Any) -> None:
    """Always behaves the same, whether or not a match exists (no account enumeration)."""
    identifier = identifier.strip().lower()
    patient = Patient.objects.filter(
        email__iexact=identifier, date_of_birth=date_of_birth, merged_into__isnull=True, is_archived=False
    ).first()
    rel = None
    if patient is None:
        rel = (
            Relationship.objects.filter(
                email__iexact=identifier,
                portal_access=True,
                confidentiality_block=False,
                patient__date_of_birth=date_of_birth,
            )
            .select_related("patient")
            .first()
        )
    target_email = patient.email if patient else (rel.email if rel else "")
    if not target_email:
        record("portal.code_requested", result="denied")
        return
    code = f"{secrets.randbelow(1_000_000):06d}"
    PortalCode.objects.create(
        patient=patient, relationship=rel, code_hash=_h(code), expires_at=timezone.now() + CODE_TTL
    )
    practice = Practice.objects.get(pk=(patient or rel.patient).practice_id)  # type: ignore[union-attr]
    queue_email(
        to=target_email,
        subject=f"{practice.name}: your sign-in code",
        practice_id=practice.pk,
        text=f"Your PracticeDesk sign-in code for {practice.name} is {code}. It expires in 10 minutes. Never share it.",
    )
    record("portal.code_requested")


@transaction.atomic
def verify_code(identifier: str, code: str) -> tuple[Patient, Relationship | None] | None:
    identifier = identifier.strip().lower()
    candidates = (
        PortalCode.objects.select_for_update(of=("self",))
        .filter(used_at__isnull=True, expires_at__gt=timezone.now())
        .select_related("patient", "relationship__patient")
        .order_by("-created_at")
    )
    for pc in candidates:
        email = pc.patient.email if pc.patient else (pc.relationship.email if pc.relationship else "")
        if email.lower() != identifier:
            continue
        if pc.attempts >= MAX_ATTEMPTS:
            return None
        if secrets.compare_digest(pc.code_hash, _h(code.strip())):
            pc.used_at = timezone.now()
            pc.save(update_fields=["used_at"])
            patient = pc.patient or pc.relationship.patient
            record("portal.signed_in", patient_ref=patient.public_id, details={"carer": pc.relationship_id is not None})
            return patient, pc.relationship
        pc.attempts += 1
        pc.save(update_fields=["attempts"])
        record("portal.sign_in", result="denied")
        return None
    return None


def portal_patients(patient: Patient, relationship: Relationship | None) -> list[Patient]:
    """The signed-in patient, plus anyone they're an authorised carer for (never where confidentiality blocks it)."""
    if relationship is not None:
        return [relationship.patient] if relationship.portal_access and not relationship.confidentiality_block else []
    linked = Relationship.objects.filter(
        related_patient=patient, portal_access=True, confidentiality_block=False
    ).select_related("patient")
    return [patient, *[r.patient for r in linked]]


@transaction.atomic
def share(
    document: ClinicalDocument,
    staff: Membership,
    *,
    recipient_type: str = DocumentShare.Recipient.PATIENT,
    recipient_name: str = "",
    recipient_email: str = "",
    consent: ConsentRecord | None = None,
    staff_confirmed: bool,
) -> tuple[DocumentShare, str, str]:
    """Send a notice (not the document). Returns (share, link token, access code for third parties)."""
    if not staff_confirmed:
        raise ValidationError(
            "Check the patient's name, date of birth, file number, recipient and document before sending."
        )
    if document.status != ClinicalDocument.Status.ISSUED:
        raise ValidationError("Only issued documents can be shared.")
    patient = document.patient
    if recipient_type == DocumentShare.Recipient.PATIENT:
        if not patient.email:
            raise ValidationError("The patient has no email address. Offer a printed copy at reception.")
        if patient.contact_changed_at and (
            patient.contact_verified_at is None or patient.contact_verified_at < patient.contact_changed_at
        ):
            raise ValidationError(
                "The patient's contact details changed. Confirm their identity at check-in before sending documents."
            )
        recipient_email, recipient_name = patient.email, patient.full_name
    else:
        if consent is None or consent.withdrawn_at is not None or consent.patient_id != patient.pk:
            raise ValidationError("Sending to someone else needs the patient's recorded consent.")
        if not recipient_email or not recipient_name:
            raise ValidationError("Enter the verified recipient's name and email.")
    token = secrets.token_urlsafe(32)
    access_code = f"{secrets.randbelow(1_000_000):06d}" if recipient_type != DocumentShare.Recipient.PATIENT else ""
    s = DocumentShare.objects.create(
        document=document,
        patient=patient,
        recipient_type=recipient_type,
        recipient_name=recipient_name[:150],
        recipient_email=recipient_email,
        consent=consent,
        token_hash=_h(token),
        access_code_hash=_h(access_code) if access_code else "",
        expires_at=timezone.now() + SHARE_TTL,
        sent_by=staff,
    )
    practice = Practice.objects.get(pk=document.practice_id)
    queue_email(
        to=recipient_email,
        subject=f"{practice.name} has shared a document with you",
        practice_id=practice.pk,
        text=f"Hello {recipient_name.split()[0] if recipient_name else ''},\n\n"
        f"{practice.name} has shared a document with you. "
        f"Open it here within 72 hours: {booking_host(practice)}/portal/document/{token}/\n"
        + (
            "You will need the access code the practice gives you separately."
            if access_code
            else "You will be asked for a one-time code."
        ),
    )
    record(
        "document.shared",
        target_type="document",
        target_id=document.public_id,
        patient_ref=patient.public_id,
        document_version=document.version,
        details={"recipient_type": recipient_type},
    )
    return s, token, access_code


def share_for(token: str) -> DocumentShare:
    s: DocumentShare | None = (
        DocumentShare.objects.select_related("document", "patient").filter(token_hash=_h(token)).first()
    )
    if s is None:
        raise PermissionDenied
    if s.status == DocumentShare.Status.STOPPED:
        raise PermissionDenied
    if s.expires_at <= timezone.now():
        if s.status != DocumentShare.Status.EXPIRED:
            s.status = DocumentShare.Status.EXPIRED
            s.save(update_fields=["status"])
        raise PermissionDenied
    return s


def file_link(share_obj: DocumentShare, patient_id: int) -> str:
    """A link that works for 5 minutes, for this patient and this document version only."""
    return signing.dumps({"s": share_obj.pk, "p": patient_id, "v": share_obj.document.version}, salt="pd-file-link")


def open_file_link(token: str, patient_id: int) -> DocumentShare:
    try:
        data = signing.loads(token, salt="pd-file-link", max_age=FILE_LINK_SECONDS)
    except signing.BadSignature as exc:
        raise PermissionDenied from exc
    s: DocumentShare | None = DocumentShare.objects.select_related("document", "patient").filter(pk=data["s"]).first()
    if (
        s is None
        or data["p"] != patient_id
        or s.document.version != data["v"]
        or s.status in (DocumentShare.Status.STOPPED, DocumentShare.Status.EXPIRED)
    ):
        raise PermissionDenied
    return s


@transaction.atomic
def stop(share_obj: DocumentShare, staff: Membership, reason: str) -> None:
    share_obj.status, share_obj.stopped_at, share_obj.stopped_reason = (
        DocumentShare.Status.STOPPED,
        timezone.now(),
        reason[:300],
    )
    share_obj.save()
    from privacy.models import Incident

    Incident.objects.create(
        kind="document_sent_in_error",
        description=f"Access stopped: {reason}"[:500],
        opened_by=staff,
        note="A completed download cannot be recalled." if share_obj.downloaded_at else "",
    )
    record("document.share_stopped", target_type="document", target_id=share_obj.document.public_id, reason=reason)
