"""Patient files. Identifiers and contact details that are not needed for search are encrypted per practice."""

from __future__ import annotations

from datetime import date

from django.conf import settings
from django.db import models

from core.crypto import EncryptedTextField
from core.models import TenantModel


class Patient(TenantModel):
    class Sex(models.TextChoices):
        FEMALE = "F", "Female"
        MALE = "M", "Male"
        INTERSEX = "I", "Intersex"
        UNKNOWN = "U", "Not recorded"

    file_number = models.CharField(max_length=20)
    legacy_file_number = models.CharField(max_length=40, blank=True, help_text="Old paper file number.")
    first_names = models.CharField(max_length=120)
    surname = models.CharField(max_length=120)
    date_of_birth = models.DateField()
    sex = models.CharField(max_length=1, choices=Sex.choices, default=Sex.UNKNOWN)
    gender = models.CharField(max_length=60, blank=True)
    id_number = EncryptedTextField(blank=True)
    id_index = models.CharField(max_length=64, blank=True, db_index=True, editable=False)
    passport_number = EncryptedTextField(blank=True)
    mobile = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    address = EncryptedTextField(blank=True)
    language = models.CharField(max_length=40, blank=True)
    access_needs = models.CharField(max_length=200, blank=True)
    emergency_contact = EncryptedTextField(blank=True)
    contact_verified_at = models.DateTimeField(
        null=True, blank=True, help_text="Contact details confirmed at check-in."
    )
    contact_changed_at = models.DateTimeField(null=True, blank=True)
    marketing_opt_in = models.BooleanField(default=False)
    is_archived = models.BooleanField(default=False)
    merged_into = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        constraints = [models.UniqueConstraint(fields=["practice", "file_number"], name="uniq_patient_file_number")]
        indexes = [
            models.Index(fields=["practice", "surname", "first_names"]),
            models.Index(fields=["practice", "date_of_birth"]),
            models.Index(fields=["practice", "mobile"]),
        ]
        ordering = ["surname", "first_names"]

    def __str__(self) -> str:
        return f"{self.first_names} {self.surname}"

    @property
    def full_name(self) -> str:
        return f"{self.first_names} {self.surname}"

    @property
    def initials(self) -> str:
        return "".join(p[0] for p in f"{self.first_names} {self.surname}".split() if p).upper()

    @property
    def age(self) -> int:
        today = date.today()
        dob = self.date_of_birth
        return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))

    @property
    def is_minor(self) -> bool:
        return self.age < 18


class Relationship(TenantModel):
    """A parent, guardian or caregiver linked to a patient, with their authority."""

    class Kind(models.TextChoices):
        PARENT = "parent", "Parent"
        GUARDIAN = "guardian", "Legal guardian"
        CAREGIVER = "caregiver", "Caregiver"
        SPOUSE = "spouse", "Spouse or partner"
        OTHER = "other", "Other"

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="relationships")
    related_patient = models.ForeignKey(
        Patient, on_delete=models.CASCADE, null=True, blank=True, related_name="related_to"
    )
    name = models.CharField(max_length=150, blank=True)
    mobile = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    may_book = models.BooleanField(default=True)
    may_receive_notices = models.BooleanField(default=True)
    portal_access = models.BooleanField(default=False)
    confidentiality_block = models.BooleanField(
        default=False, help_text="Block notices and portal access for this adult (e.g. a minor's confidential care)."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.get_kind_display()} of {self.patient}"


class PatientMedicalAid(TenantModel):
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="medical_aids")
    practice_scheme = models.ForeignKey("practices.PracticeScheme", on_delete=models.PROTECT, null=True, blank=True)
    scheme_name = models.CharField(max_length=120, help_text="As given by the patient if not listed.")
    plan = models.CharField(max_length=120, blank=True)
    membership_number = EncryptedTextField()
    dependant_code = models.CharField(max_length=10, blank=True)
    main_member_name = models.CharField(max_length=150, blank=True)
    main_member_id_number = EncryptedTextField(blank=True)
    main_member_contact = models.CharField(max_length=120, blank=True)
    consent_to_share = models.BooleanField(default=False)
    acknowledged_no_guarantee = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.scheme_name


class ConsentRecord(TenantModel):
    """Exact wording, version, time, method and person. Withdrawal keeps the history."""

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="consents")
    kind = models.CharField(max_length=40)
    version = models.CharField(max_length=20)
    text = models.TextField()
    method = models.CharField(max_length=30, default="online-checkbox")
    given_by = models.CharField(
        max_length=150, help_text="Patient or the person who consented, and their relationship."
    )
    basis = models.CharField(max_length=200, blank=True, help_text="For minors: the basis on which consent was given.")
    given_at = models.DateTimeField(auto_now_add=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdrawn_reason = models.CharField(max_length=200, blank=True)

    def __str__(self) -> str:
        return f"{self.kind} v{self.version}"


class FileNumberCounter(TenantModel):
    next_number = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["practice"], name="uniq_file_counter")]

    def __str__(self) -> str:
        return str(self.next_number)
