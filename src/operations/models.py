"""Tasks, follow-ups, recalls and patient imports."""

from __future__ import annotations

from django.conf import settings
from django.db import models

from core.models import TenantModel


class Task(TenantModel):
    class Priority(models.TextChoices):
        LOW = "low", "Low"
        NORMAL = "normal", "Normal"
        HIGH = "high", "High"
        URGENT = "urgent", "Urgent"

    class Kind(models.TextChoices):
        TASK = "task", "Task"
        FOLLOW_UP = "follow_up", "Follow-up"
        RECALL = "recall", "Recall"
        RESULT = "result", "Result to review"
        INVOICE = "invoice", "Unpaid invoice"

    title = models.CharField(max_length=160, help_text="Keep clinical detail out of the title; it shows in lists.")
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.TASK)
    is_clinical = models.BooleanField(default=False)
    assignee = models.ForeignKey(
        "staff.Membership", on_delete=models.SET_NULL, null=True, blank=True, related_name="tasks"
    )
    assignee_role = models.CharField(max_length=20, blank=True, help_text="Or assign to everyone in a role.")
    backup = models.ForeignKey(
        "staff.Membership", on_delete=models.SET_NULL, null=True, blank=True, related_name="backup_tasks"
    )
    patient = models.ForeignKey(
        "patients.Patient", on_delete=models.CASCADE, null=True, blank=True, related_name="tasks"
    )
    due_on = models.DateField(null=True, blank=True)
    priority = models.CharField(max_length=8, choices=Priority.choices, default=Priority.NORMAL)
    source_type = models.CharField(max_length=30, blank=True)
    source_id = models.CharField(max_length=64, blank=True)
    recall_consent = models.BooleanField(
        default=False, help_text="Recalls only for patients who agreed to be contacted."
    )
    done_at = models.DateTimeField(null=True, blank=True)
    done_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    escalated_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["done_at", "due_on", "-priority"]
        indexes = [models.Index(fields=["practice", "done_at", "due_on"])]

    def __str__(self) -> str:
        return self.title


class ImportBatch(TenantModel):
    class Status(models.TextChoices):
        PREVIEW = "preview", "Preview"
        IMPORTED = "imported", "Imported"
        ROLLED_BACK = "rolled_back", "Rolled back"

    filename = models.CharField(max_length=200)
    mapping = models.JSONField(default=dict)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PREVIEW)
    total_rows = models.PositiveIntegerField(default=0)
    imported_rows = models.PositiveIntegerField(default=0)
    errors = models.JSONField(default=list)
    created_patient_ids = models.JSONField(default=list)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.filename
