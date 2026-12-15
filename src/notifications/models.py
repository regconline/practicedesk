"""Outgoing message outbox for staff and platform email (invitations, sign-in alerts, password resets).

Rows are written in the same transaction as the change that caused them. Urgent messages are tried
straight after commit; the scheduled job retries failures every 5 minutes with row locks, so two
workers never send the same message. Patient messages arrive in Phase 3 with a practice-scoped outbox.
"""

from __future__ import annotations

import uuid

from django.db import models


class OutboxMessage(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Waiting to send"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed, will retry"
        DEAD = "dead", "Gave up"

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    practice_id = models.BigIntegerField(null=True, blank=True)
    channel = models.CharField(max_length=10, default="email")
    to = models.EmailField()
    subject = models.CharField(max_length=200)
    body_text = models.TextField()
    body_html = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField()
    last_error = models.CharField(max_length=300, blank=True)
    provider_message_id = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "next_attempt_at"])]

    def __str__(self) -> str:
        return f"{self.channel} {self.status}"
