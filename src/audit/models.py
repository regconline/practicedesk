"""Append-only, hash-chained audit trail (spec Part 3 'Audit trail' and Part 10 control 6).

- Each practice has its own chain; platform events (no practice) use chain 0.
- The app's database role may only INSERT and SELECT here; a trigger also blocks UPDATE and DELETE
  for every role, so changing history needs a superuser and still breaks the hash chain.
- Clinical text is never copied in. ``details`` holds only identifiers and setting names.
"""

from __future__ import annotations

from django.db import models


class AuditEvent(models.Model):
    class Result(models.TextChoices):
        SUCCESS = "success", "Success"
        DENIED = "denied", "Denied"
        FAILED = "failed", "Failed"

    id = models.BigAutoField(primary_key=True)
    practice_id = models.BigIntegerField(null=True, db_index=True)
    chain_key = models.BigIntegerField()
    seq = models.BigIntegerField()
    occurred_at = models.DateTimeField()
    actor_kind = models.CharField(max_length=12)  # user | job | support | system | anonymous
    actor_user_id = models.BigIntegerField(null=True)
    actor_label = models.CharField(max_length=150, blank=True)
    role = models.CharField(max_length=20, blank=True)
    action = models.CharField(max_length=60)
    result = models.CharField(max_length=10, choices=Result.choices)
    target_type = models.CharField(max_length=60, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    patient_ref = models.UUIDField(null=True, blank=True)
    document_version = models.PositiveIntegerField(null=True, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    device = models.CharField(max_length=200, blank=True)
    session_ref = models.CharField(max_length=16, blank=True, help_text="Short hash of the session, not the key.")
    reason = models.TextField(blank=True)
    details = models.JSONField(default=dict, blank=True)
    prev_hash = models.CharField(max_length=64)
    hash = models.CharField(max_length=64)

    class Meta:
        ordering = ["-id"]
        constraints = [models.UniqueConstraint(fields=["chain_key", "seq"], name="uniq_audit_chain_seq")]
        indexes = [
            models.Index(fields=["practice_id", "occurred_at"]),
            models.Index(fields=["practice_id", "action"]),
            models.Index(fields=["practice_id", "actor_user_id"]),
        ]

    def __str__(self) -> str:
        return f"{self.action} #{self.seq}"


class ChainHead(models.Model):
    """The latest link of each chain. Locked FOR UPDATE while appending, so links never fork."""

    chain_key = models.BigIntegerField(primary_key=True)
    seq = models.BigIntegerField(default=0)
    last_hash = models.CharField(max_length=64)

    def __str__(self) -> str:
        return f"Chain {self.chain_key} at {self.seq}"


class Checkpoint(models.Model):
    """Daily signed checkpoint of each chain, also copied to write-once storage."""

    chain_key = models.BigIntegerField()
    seq = models.BigIntegerField()
    hash = models.CharField(max_length=64)
    day = models.DateField()
    signature = models.TextField()
    key_id = models.CharField(max_length=300)
    storage_name = models.CharField(max_length=300)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["chain_key", "day"], name="uniq_checkpoint_day")]

    def __str__(self) -> str:
        return f"Checkpoint {self.chain_key} {self.day}"
