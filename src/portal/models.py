"""Patient portal sign-in codes and secure document delivery (spec Part 10, control 8)."""

from __future__ import annotations

from django.db import models

from core.models import TenantModel


class PortalCode(TenantModel):
    """A one-time sign-in code. Only its hash is stored; 10 minutes, 5 tries."""

    patient = models.ForeignKey("patients.Patient", on_delete=models.CASCADE, null=True, blank=True)
    relationship = models.ForeignKey("patients.Relationship", on_delete=models.CASCADE, null=True, blank=True)
    code_hash = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return "Portal code"


class DocumentShare(TenantModel):
    class Status(models.TextChoices):
        SENT = "sent", "Sent"
        OPENED = "opened", "Opened"
        DOWNLOADED = "downloaded", "Downloaded"
        EXPIRED = "expired", "Expired"
        STOPPED = "stopped", "Access stopped"

    class Recipient(models.TextChoices):
        PATIENT = "patient", "Patient"
        PHARMACY = "pharmacy", "Pharmacy"
        EMPLOYER = "employer", "Employer"
        SCHEME = "scheme", "Medical scheme"
        FAMILY = "family", "Family member"

    document = models.ForeignKey("clinical.ClinicalDocument", on_delete=models.PROTECT, related_name="shares")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="document_shares")
    recipient_type = models.CharField(max_length=10, choices=Recipient.choices, default=Recipient.PATIENT)
    recipient_name = models.CharField(max_length=150)
    recipient_email = models.EmailField()
    consent = models.ForeignKey("patients.ConsentRecord", on_delete=models.PROTECT, null=True, blank=True)
    access_code_hash = models.CharField(
        max_length=64, blank=True, help_text="Third parties: code given by another channel."
    )
    token_hash = models.CharField(max_length=64, unique=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.SENT)
    expires_at = models.DateTimeField()
    sent_by = models.ForeignKey("staff.Membership", on_delete=models.PROTECT)
    sent_at = models.DateTimeField(auto_now_add=True)
    opened_at = models.DateTimeField(null=True, blank=True)
    downloaded_at = models.DateTimeField(null=True, blank=True)
    stopped_at = models.DateTimeField(null=True, blank=True)
    stopped_reason = models.CharField(max_length=300, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)

    def __str__(self) -> str:
        return f"Share {self.get_status_display()}"
