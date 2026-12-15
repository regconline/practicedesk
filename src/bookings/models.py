"""Booking requests and appointments. Overlaps are refused by the database (exclusion constraint)."""

from __future__ import annotations

from django.conf import settings
from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import RangeOperators
from django.db import models
from django.db.models import Func, Q

from core.crypto import EncryptedTextField
from core.models import TenantModel


class TsTzRange(Func):
    function = "TSTZRANGE"
    output_field = models.DateTimeField()  # only used inside the constraint


class Appointment(TenantModel):
    class Status(models.TextChoices):
        REQUESTED = "requested", "Requested"
        MORE_INFO = "more_info", "More information needed"
        CONFIRMED = "confirmed", "Confirmed"
        ARRIVED = "arrived", "Arrived"
        IN_CONSULTATION = "in_consultation", "In consultation"
        COMPLETED = "completed", "Completed"
        DECLINED = "declined", "Declined"
        CANCELLED_PATIENT = "cancelled_patient", "Cancelled by patient"
        CANCELLED_PRACTICE = "cancelled_practice", "Cancelled by practice"
        NO_SHOW = "no_show", "No-show"
        EXPIRED = "expired", "Expired"

    ACTIVE = (Status.REQUESTED, Status.MORE_INFO, Status.CONFIRMED, Status.ARRIVED, Status.IN_CONSULTATION)

    class Queue(models.TextChoices):
        ARRIVED = "arrived", "Arrived"
        WITH_NURSE = "with_nurse", "With nurse"
        READY = "ready", "Ready"
        IN_CONSULTATION = "in_consultation", "In consultation"
        CHECKOUT = "checkout", "Checkout"
        LEFT = "left", "Left"

    class Payment(models.TextChoices):
        CASH = "cash", "Cash"
        CARD = "card", "Card"
        EFT = "eft", "EFT"
        LINK = "link", "Payment link"
        MEDICAL_AID = "medical_aid", "Medical aid"

    class Cover(models.TextChoices):
        NOT_CHECKED = "not_checked", "Not checked"
        CHECKED = "checked", "Checked"
        AUTH_NEEDED = "auth_needed", "Authorisation needed"
        AUTHORISED = "authorised", "Authorised"
        NOT_COVERED = "not_covered", "Not covered"

    class Source(models.TextChoices):
        ONLINE = "online", "Booking page"
        PHONE = "phone", "Phone"
        WALK_IN = "walk_in", "Walk-in"
        STAFF = "staff", "Staff"

    reference = models.CharField(max_length=12, unique=True)
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="appointments")
    booked_by_name = models.CharField(
        max_length=150, blank=True, help_text="When someone books for a child or person they care for."
    )
    booked_by_relationship = models.CharField(max_length=40, blank=True)
    is_new_patient = models.BooleanField(default=True)
    practitioner = models.ForeignKey(
        "practices.PractitionerProfile", on_delete=models.PROTECT, related_name="appointments"
    )
    service = models.ForeignKey("practices.Service", on_delete=models.PROTECT)
    room = models.ForeignKey("practices.Room", on_delete=models.SET_NULL, null=True, blank=True)
    visit_type = models.CharField(
        max_length=10, choices=[("in_person", "In person"), ("virtual", "Virtual"), ("phone", "Phone")]
    )
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.REQUESTED)
    queue = models.CharField(max_length=20, choices=Queue.choices, blank=True)
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.ONLINE)
    hold_expires_at = models.DateTimeField(null=True, blank=True)
    hold_warning_sent = models.BooleanField(default=False)
    reason = EncryptedTextField(blank=True)
    extra_answers = EncryptedTextField(blank=True)
    payment_choice = models.CharField(max_length=12, choices=Payment.choices, default=Payment.CASH)
    medical_aid = models.ForeignKey("patients.PatientMedicalAid", on_delete=models.SET_NULL, null=True, blank=True)
    cover_status = models.CharField(max_length=12, choices=Cover.choices, default=Cover.NOT_CHECKED)
    cover_reference = models.CharField(max_length=60, blank=True)
    cover_checked_at = models.DateTimeField(null=True, blank=True)
    cover_checked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    expected_patient_portion = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    quoted_fee = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    deposit = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    payment_status = models.CharField(max_length=20, default="unpaid")
    patient_location = models.CharField(
        max_length=200, blank=True, help_text="Virtual visits: where the patient will be."
    )
    callback_number = models.CharField(max_length=20, blank=True)
    manage_token_hash = models.CharField(max_length=64, unique=True)
    decline_reason = models.CharField(max_length=300, blank=True)
    staff_note = models.CharField(max_length=300, blank=True, help_text="Not shown to the patient. No clinical detail.")
    late_cancellation = models.BooleanField(default=False)
    reminders_sent = models.JSONField(default=list, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["starts_at"]
        indexes = [models.Index(fields=["practice", "starts_at"]), models.Index(fields=["practice", "status"])]
        constraints = [
            models.CheckConstraint(condition=Q(ends_at__gt=models.F("starts_at")), name="appt_end_after_start"),
            ExclusionConstraint(
                name="no_double_booking",
                expressions=[
                    ("practitioner", RangeOperators.EQUAL),
                    (TsTzRange("starts_at", "ends_at"), RangeOperators.OVERLAPS),
                ],
                condition=Q(status__in=["requested", "more_info", "confirmed", "arrived", "in_consultation"]),
            ),
        ]

    def __str__(self) -> str:
        return self.reference

    @property
    def is_active(self) -> bool:
        return self.status in self.ACTIVE


class StatusEvent(TenantModel):
    appointment = models.ForeignKey(Appointment, on_delete=models.CASCADE, related_name="events")
    from_status = models.CharField(max_length=20, blank=True)
    to_status = models.CharField(max_length=20)
    note = models.CharField(max_length=300, blank=True)
    old_starts_at = models.DateTimeField(null=True, blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    actor_label = models.CharField(max_length=60, blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["at"]

    def __str__(self) -> str:
        return f"{self.from_status}→{self.to_status}"


class WaitingListEntry(TenantModel):
    class Status(models.TextChoices):
        WAITING = "waiting", "Waiting"
        OFFERED = "offered", "Offered a time"
        BOOKED = "booked", "Booked"
        REMOVED = "removed", "Removed"

    name = models.CharField(max_length=150)
    mobile = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    service = models.ForeignKey("practices.Service", on_delete=models.CASCADE)
    practitioner = models.ForeignKey("practices.PractitionerProfile", on_delete=models.CASCADE, null=True, blank=True)
    earliest = models.DateField()
    latest = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.WAITING)
    offered_start = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self) -> str:
        return self.name
