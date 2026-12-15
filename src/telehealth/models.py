"""Video visits. No recording, ever: only join times, duration and connection quality are kept."""

from __future__ import annotations

from django.db import models

from core.models import TenantModel


class VideoSession(TenantModel):
    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        WAITING = "waiting", "Patient waiting"
        IN_CALL = "in_call", "In call"
        ENDED = "ended", "Ended"
        CONVERTED = "converted", "Changed to phone or in person"

    appointment = models.OneToOneField("bookings.Appointment", on_delete=models.PROTECT, related_name="video")
    provider = models.CharField(max_length=20, default="local-webrtc")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.SCHEDULED)
    patient_code_hash = models.CharField(max_length=64)
    patient_code_attempts = models.PositiveSmallIntegerField(default=0)
    patient_token_hash = models.CharField(max_length=64, unique=True)
    practitioner_joined_at = models.DateTimeField(null=True, blank=True)
    patient_joined_at = models.DateTimeField(null=True, blank=True)
    admitted_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    duration_seconds = models.PositiveIntegerField(default=0)
    audio_only = models.BooleanField(default=False)
    conversion_reason = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"Video {self.get_status_display()}"


class Participant(TenantModel):
    class Role(models.TextChoices):
        PRACTITIONER = "practitioner", "Practitioner"
        PATIENT = "patient", "Patient"
        GUEST = "guest", "Guest or interpreter"

    session = models.ForeignKey(VideoSession, on_delete=models.CASCADE, related_name="participants")
    role = models.CharField(max_length=12, choices=Role.choices)
    name = models.CharField(max_length=150)
    token_hash = models.CharField(max_length=64, unique=True)
    joined_at = models.DateTimeField(null=True, blank=True)
    left_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return self.name


class ConnectionEvent(TenantModel):
    session = models.ForeignKey(VideoSession, on_delete=models.CASCADE, related_name="connection_events")
    who = models.CharField(max_length=12)
    kind = models.CharField(max_length=30)  # joined, left, reconnecting, connected, quality
    detail = models.CharField(max_length=120, blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["at"]

    def __str__(self) -> str:
        return self.kind


class Signal(TenantModel):
    """WebRTC connection messages relayed between the two browsers. Deleted when the visit ends."""

    session = models.ForeignKey(VideoSession, on_delete=models.CASCADE, related_name="signals")
    sender = models.CharField(max_length=12)
    kind = models.CharField(max_length=12)
    payload = models.TextField(blank=True, max_length=20000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return self.kind
