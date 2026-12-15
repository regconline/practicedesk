"""POPIA work: incidents, data-subject requests, processing register and retention rules."""

from __future__ import annotations

from django.db import models

from core.models import TenantModel


class Incident(TenantModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        ASSESSED = "assessed", "Assessed"
        CLOSED = "closed", "Closed"

    kind = models.CharField(max_length=40)
    description = models.TextField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    opened_by = models.ForeignKey("staff.Membership", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    opened_at = models.DateTimeField(auto_now_add=True)
    note = models.TextField(blank=True)
    regulator_notified_at = models.DateTimeField(
        null=True, blank=True, help_text="Information Regulator notice, if the practice decided one was needed."
    )
    patients_notified_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-opened_at"]

    def __str__(self) -> str:
        return f"Incident {self.kind}"


class PrivacyRequest(TenantModel):
    class Kind(models.TextChoices):
        ACCESS = "access", "Access to records"
        CORRECTION = "correction", "Correction"
        DELETION = "deletion", "Deletion or destruction"
        OBJECTION = "objection", "Objection to processing"

    class Status(models.TextChoices):
        RECEIVED = "received", "Received"
        IDENTITY_CONFIRMED = "identity", "Identity confirmed"
        DONE = "done", "Completed"
        REFUSED = "refused", "Refused with reasons"

    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="privacy_requests")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RECEIVED)
    details = models.TextField(blank=True)
    received_at = models.DateTimeField(auto_now_add=True)
    due_on = models.DateField()
    outcome = models.TextField(blank=True)
    handled_by = models.ForeignKey(
        "staff.Membership", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["due_on"]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} request"


class ProcessingActivity(models.Model):
    """Platform-wide register of what PracticeDesk processes, where and why (edited by RegC; checked automatically)."""

    name = models.CharField(max_length=120, unique=True)
    data_categories = models.TextField()
    purpose = models.TextField()
    storage_location = models.CharField(max_length=120)
    region = models.CharField(max_length=40, default="southafricanorth")
    leaves_south_africa = models.BooleanField(default=False)
    safeguard = models.TextField(blank=True, help_text="Required when data leaves South Africa (POPIA s72).")
    retention = models.CharField(max_length=200)
    model_label = models.CharField(max_length=80, blank=True, help_text="app_label.Model this activity covers.")
    reviewed_at = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name
