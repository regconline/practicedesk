"""Recalls: reminders to come back (e.g. annual check-up). Staff approve; the email holds no clinical details."""

from __future__ import annotations

from django.db import models

from core.models import TenantModel


class Recall(TenantModel):
    class Status(models.TextChoices):
        DUE = "due", "Due"
        SENT = "sent", "Reminder sent"
        BOOKED = "booked", "Booked"
        CLOSED = "closed", "Closed"

    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="recalls")
    reason = models.CharField(max_length=120, help_text="Staff-only. Never included in the reminder.")
    due_on = models.DateField()
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.DUE)
    created_by = models.ForeignKey("staff.Membership", on_delete=models.PROTECT, related_name="+")
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["due_on"]

    def __str__(self) -> str:
        return f"Recall {self.due_on}"
