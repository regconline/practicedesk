"""Clinical records, signed notes, documents and verification codes.

Clinical text is encrypted per practice. Signed notes and issued documents never change: corrections are
addenda, and documents are cancelled or replaced by a new version.
"""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.db import models

from core.crypto import EncryptedTextField
from core.models import TenantModel


class ICD10Release(models.Model):
    """A versioned official ICD-10 file. Its licence must be confirmed before it is activated."""

    version = models.CharField(max_length=40, unique=True)
    source = models.CharField(max_length=300, help_text="Where the file came from (official SA MIT release).")
    licence_confirmed_by = models.CharField(max_length=150, blank=True)
    licence_confirmed_on = models.DateField(null=True, blank=True)
    loaded_at = models.DateTimeField(auto_now_add=True)
    is_active = models.BooleanField(default=False)
    code_count = models.PositiveIntegerField(default=0)

    def __str__(self) -> str:
        return self.version


class ICD10Code(models.Model):
    release = models.ForeignKey(ICD10Release, on_delete=models.CASCADE, related_name="codes")
    code = models.CharField(max_length=10)
    description = models.CharField(max_length=300)
    valid_clinical = models.BooleanField(default=True)
    valid_primary = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["release", "code"], name="uniq_icd_code")]
        indexes = [models.Index(fields=["release", "code"])]

    def __str__(self) -> str:
        return f"{self.code} {self.description}"


class Encounter(TenantModel):
    class Mode(models.TextChoices):
        IN_PERSON = "in_person", "In person"
        VIRTUAL = "virtual", "Video"
        PHONE = "phone", "Phone"

    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="encounters")
    practitioner = models.ForeignKey(
        "practices.PractitionerProfile", on_delete=models.PROTECT, related_name="encounters"
    )
    appointment = models.OneToOneField(
        "bookings.Appointment", on_delete=models.SET_NULL, null=True, blank=True, related_name="encounter"
    )
    mode = models.CharField(max_length=10, choices=Mode.choices, default=Mode.IN_PERSON)
    started_at = models.DateTimeField(auto_now_add=True)
    remote_suitability = models.TextField(blank=True, help_text="Why remote care is suitable (virtual and phone).")
    identity_confirmed = models.BooleanField(default=False)
    location_confirmed = models.CharField(max_length=200, blank=True)
    mode_change_reason = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self) -> str:
        return f"Encounter {self.started_at:%Y-%m-%d}"

    @property
    def note_status(self) -> str:
        note = getattr(self, "note", None)
        return note.get_status_display() if note else "No note"


class ClinicalNote(TenantModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SIGNED = "signed", "Signed"

    class Template(models.TextChoices):
        SOAP = "soap", "SOAP"
        FREE = "free", "Free text"

    encounter = models.OneToOneField(Encounter, on_delete=models.PROTECT, related_name="note")
    author = models.ForeignKey("staff.Membership", on_delete=models.PROTECT, related_name="notes")
    template = models.CharField(max_length=6, choices=Template.choices, default=Template.SOAP)
    is_psychology = models.BooleanField(
        default=False, help_text="Stricter access: only the author and owner-practitioners."
    )
    presenting_complaint = EncryptedTextField(blank=True)
    history = EncryptedTextField(blank=True)
    examination = EncryptedTextField(blank=True)
    assessment = EncryptedTextField(blank=True)
    plan = EncryptedTextField(blank=True)
    follow_up = EncryptedTextField(blank=True)
    free_text = EncryptedTextField(blank=True)
    status = models.CharField(max_length=6, choices=Status.choices, default=Status.DRAFT)
    version = models.PositiveIntegerField(
        default=1, help_text="Bumped on every save; stops two people overwriting each other."
    )
    saved_at = models.DateTimeField(auto_now=True)
    signed_at = models.DateTimeField(null=True, blank=True)
    signed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    sign_method = models.CharField(max_length=40, blank=True)
    sign_device = models.CharField(max_length=200, blank=True)
    sign_session_ref = models.CharField(max_length=16, blank=True)
    content_hash = models.CharField(max_length=64, blank=True)

    TEXT_FIELDS = ("presenting_complaint", "history", "examination", "assessment", "plan", "follow_up", "free_text")

    def __str__(self) -> str:
        return f"Note ({self.get_status_display()})"


class NoteAddendum(TenantModel):
    note = models.ForeignKey(ClinicalNote, on_delete=models.PROTECT, related_name="addenda")
    author = models.ForeignKey("staff.Membership", on_delete=models.PROTECT)
    reason = models.CharField(max_length=300)
    text = EncryptedTextField()
    created_at = models.DateTimeField(auto_now_add=True)
    signed_at = models.DateTimeField()
    sign_method = models.CharField(max_length=40)

    class Meta:
        ordering = ["created_at"]

    def __str__(self) -> str:
        return f"Addendum {self.created_at:%Y-%m-%d}"


class VitalSet(TenantModel):
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="vitals")
    encounter = models.ForeignKey(Encounter, on_delete=models.SET_NULL, null=True, blank=True, related_name="vitals")
    bp_systolic = models.PositiveSmallIntegerField(null=True, blank=True)
    bp_diastolic = models.PositiveSmallIntegerField(null=True, blank=True)
    pulse = models.PositiveSmallIntegerField(null=True, blank=True)
    temperature = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    respiratory_rate = models.PositiveSmallIntegerField(null=True, blank=True)
    spo2 = models.PositiveSmallIntegerField(null=True, blank=True)
    weight_kg = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    height_cm = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    glucose = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    taken_by = models.ForeignKey("staff.Membership", on_delete=models.PROTECT)
    taken_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-taken_at"]

    def __str__(self) -> str:
        return f"Vitals {self.taken_at:%Y-%m-%d}"

    @property
    def bmi(self) -> Decimal | None:
        if self.weight_kg and self.height_cm:
            m = Decimal(self.height_cm) / 100
            return (Decimal(self.weight_kg) / (m * m)).quantize(Decimal("0.1"))
        return None

    # Prompts to check, not diagnoses. Ranges are adult screening prompts the practice can review.
    CHECK_RANGES = {
        "bp_systolic": (90, 140),
        "bp_diastolic": (60, 90),
        "pulse": (50, 100),
        "temperature": (Decimal("35.5"), Decimal("37.5")),
        "respiratory_rate": (12, 20),
        "spo2": (94, 100),
    }

    def flags(self) -> list[str]:
        out = []
        for field, (lo, hi) in self.CHECK_RANGES.items():
            v = getattr(self, field)
            if v is not None and not (lo <= v <= hi):
                out.append(f"Check {field.replace('_', ' ')}: {v}")
        return out


class Allergy(TenantModel):
    patient = models.ForeignKey("patients.Patient", on_delete=models.CASCADE, related_name="allergies")
    substance = models.CharField(max_length=120)
    reaction = models.CharField(max_length=200, blank=True)
    severity = models.CharField(max_length=20, blank=True)
    is_active = models.BooleanField(default=True)
    recorded_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.substance


class Condition(TenantModel):
    patient = models.ForeignKey("patients.Patient", on_delete=models.CASCADE, related_name="conditions")
    name = EncryptedTextField()
    icd10 = models.CharField(max_length=10, blank=True)
    is_active = models.BooleanField(default=True)
    is_critical_alert = models.BooleanField(default=False)
    recorded_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return "Condition"


class Medication(TenantModel):
    patient = models.ForeignKey("patients.Patient", on_delete=models.CASCADE, related_name="medications")
    name = models.CharField(max_length=150)
    strength = models.CharField(max_length=60, blank=True)
    directions = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True)
    recorded_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.name


class Immunisation(TenantModel):
    patient = models.ForeignKey("patients.Patient", on_delete=models.CASCADE, related_name="immunisations")
    vaccine = models.CharField(max_length=120)
    given_on = models.DateField()
    batch = models.CharField(max_length=40, blank=True)

    def __str__(self) -> str:
        return self.vaccine


class ClinicalHistory(TenantModel):
    patient = models.OneToOneField("patients.Patient", on_delete=models.CASCADE, related_name="clinical_history")
    procedures = EncryptedTextField(blank=True)
    family_history = EncryptedTextField(blank=True)
    social_history = EncryptedTextField(blank=True)

    def __str__(self) -> str:
        return "History"


class Diagnosis(TenantModel):
    encounter = models.ForeignKey(Encounter, on_delete=models.CASCADE, related_name="diagnoses")
    code = models.CharField(max_length=10)
    description = models.CharField(max_length=300)
    is_primary = models.BooleanField(default=False)
    release_version = models.CharField(max_length=40)

    def __str__(self) -> str:
        return self.code


class StoredFile(TenantModel):
    """An uploaded or generated file. Bytes live in the storage adapter; the hash is kept for integrity."""

    name = models.CharField(max_length=200)
    content_type = models.CharField(max_length=80)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    storage_path = models.CharField(max_length=300, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.name


class Result(TenantModel):
    patient = models.ForeignKey("patients.Patient", on_delete=models.CASCADE, related_name="results")
    encounter = models.ForeignKey(Encounter, on_delete=models.SET_NULL, null=True, blank=True)
    title = models.CharField(max_length=150)
    file = models.ForeignKey(StoredFile, on_delete=models.PROTECT, null=True, blank=True)
    uploaded_by_patient = models.BooleanField(default=False)
    received_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey("staff.Membership", on_delete=models.PROTECT, null=True, blank=True)
    review_comment = EncryptedTextField(blank=True)

    def __str__(self) -> str:
        return self.title


class ClinicalDocument(TenantModel):
    class Kind(models.TextChoices):
        PRESCRIPTION = "prescription", "Prescription"
        SICK_NOTE = "sick_note", "Medical certificate"
        REFERRAL = "referral", "Referral letter"
        LAB_REQUEST = "lab_request", "Laboratory or radiology request"
        VISIT_SUMMARY = "visit_summary", "Visit summary"
        CONSENT_FORM = "consent_form", "Consent form"
        LETTER = "letter", "Motivation or general letter"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ISSUED = "issued", "Issued"
        CANCELLED = "cancelled", "Cancelled"
        REPLACED = "replaced", "Replaced"

    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="documents")
    encounter = models.ForeignKey(Encounter, on_delete=models.PROTECT, null=True, blank=True, related_name="documents")
    practitioner = models.ForeignKey(
        "practices.PractitionerProfile", on_delete=models.PROTECT, related_name="documents"
    )
    kind = models.CharField(max_length=16, choices=Kind.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    content = EncryptedTextField(help_text="Structured content (JSON).")
    version = models.PositiveIntegerField(default=1)
    replaces = models.OneToOneField("self", on_delete=models.PROTECT, null=True, blank=True, related_name="replaced_by")
    created_by = models.ForeignKey("staff.Membership", on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    issued_at = models.DateTimeField(null=True, blank=True)
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    pdf = models.ForeignKey(StoredFile, on_delete=models.PROTECT, null=True, blank=True)
    pdf_sha256 = models.CharField(max_length=64, blank=True, db_index=True)
    verification_hash = models.CharField(max_length=64, blank=True, unique=True, null=True)
    seal_key_id = models.CharField(max_length=300, blank=True)
    seal_certificate_serial = models.CharField(max_length=80, blank=True)
    validation_report = models.JSONField(default=dict, blank=True)
    practitioner_signature = models.CharField(
        max_length=30, default="none", help_text="'accredited' only when an accredited provider signed it."
    )
    print_and_sign_required = models.BooleanField(default=False)
    diagnosis_consent = models.BooleanField(
        default=False, help_text="Medical certificate: patient consented to showing a diagnosis."
    )
    sign_method = models.CharField(max_length=40, blank=True)
    sign_device = models.CharField(max_length=200, blank=True)
    sign_session_ref = models.CharField(max_length=16, blank=True)
    cancel_reason = models.CharField(max_length=300, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    released_to_patient = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} v{self.version}"


class CancellationApproval(TenantModel):
    """When the signing practitioner is unavailable: the owner and another registered practitioner must both approve."""

    document = models.ForeignKey(ClinicalDocument, on_delete=models.CASCADE, related_name="cancellation_approvals")
    approver = models.ForeignKey("staff.Membership", on_delete=models.PROTECT)
    reason = models.CharField(max_length=300)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["document", "approver"], name="uniq_cancel_approval")]

    def __str__(self) -> str:
        return f"Approval by {self.approver_id}"


class SuspiciousReport(TenantModel):
    document = models.ForeignKey(ClinicalDocument, on_delete=models.CASCADE, related_name="reports")
    reporter = models.CharField(max_length=150)
    contact = models.CharField(max_length=150)
    details = models.TextField(max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"Report on {self.document_id}"


class VerificationRecord(models.Model):
    """Public-safe facts about an issued document, looked up by the hash of its verification code.

    Kept outside the practice tables on purpose: the public verification page never reads patient data.
    """

    code_hash = models.CharField(max_length=64, unique=True)
    practice_id = models.BigIntegerField()
    document_public_id = models.UUIDField(unique=True)
    kind = models.CharField(max_length=40)
    status = models.CharField(max_length=10)
    issued_at = models.DateTimeField()
    practice_name = models.CharField(max_length=120)
    practitioner_name = models.CharField(max_length=150)
    patient_initials = models.CharField(max_length=10)
    pdf_sha256 = models.CharField(max_length=64)
    status_changed_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.kind} {self.status}"
