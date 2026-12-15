"""Booking requests and staff decisions (spec Part 4 'Confirming a booking').

Every request needs a staff decision. Nothing is confirmed automatically.
Messages never contain clinical details; patients see details only through the manage link or portal.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import User
from audit.services import record
from bookings.models import Appointment, StatusEvent, WaitingListEntry
from bookings.slots import add_working_hours, free_slots
from core.context import current_actor
from notifications.services import queue_email
from practices.models import Practice, PractitionerProfile, Service

S = Appointment.Status

ALLOWED: dict[str, set[str]] = {
    S.REQUESTED: {S.MORE_INFO, S.CONFIRMED, S.DECLINED, S.CANCELLED_PATIENT, S.CANCELLED_PRACTICE, S.EXPIRED},
    S.MORE_INFO: {S.REQUESTED, S.CONFIRMED, S.DECLINED, S.CANCELLED_PATIENT, S.CANCELLED_PRACTICE, S.EXPIRED},
    S.CONFIRMED: {S.ARRIVED, S.CANCELLED_PATIENT, S.CANCELLED_PRACTICE, S.NO_SHOW, S.REQUESTED},
    S.ARRIVED: {S.IN_CONSULTATION, S.COMPLETED, S.CANCELLED_PRACTICE},
    S.IN_CONSULTATION: {S.COMPLETED},
}


class SlotTaken(Exception):  # noqa: N818 - reads naturally at call sites
    pass


def _token() -> tuple[str, str]:
    raw = secrets.token_urlsafe(32)
    return raw, hashlib.sha256(raw.encode()).hexdigest()


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _reference() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def transition(
    appt: Appointment, to: str, *, user: User | None = None, note: str = "", old_start: datetime | None = None
) -> None:
    if to != appt.status and to not in ALLOWED.get(appt.status, set()):
        raise ValidationError(f"A booking can't go from {appt.get_status_display()} to {Appointment.Status(to).label}.")
    StatusEvent.objects.create(
        appointment=appt,
        from_status=appt.status,
        to_status=to,
        note=note[:300],
        actor=user,
        actor_label=current_actor().kind,
        old_starts_at=old_start,
    )
    appt.status = to
    appt.save()
    record(f"booking.{to}", target_type="appointment", target_id=appt.public_id, patient_ref=appt.patient.public_id)


def manage_url(practice: Practice, raw_token: str) -> str:
    host = practice.hosts.filter(verified_at__isnull=False).order_by("kind").first()
    base = f"https://{host.hostname}" if host else ""
    return f"{base}/manage/{raw_token}/"


def notify_patient(appt: Appointment, template: str, subject: str, raw_token: str | None = None, **extra: Any) -> None:
    """Email the patient (or the person who booked). No clinical details, ever."""
    p = appt.patient
    if not p.email:
        return
    practice = Practice.objects.get(pk=appt.practice_id)
    queue_email(
        to=p.email,
        subject=f"{practice.name}: {subject}",
        template=f"emails/booking_{template}",
        context={
            "practice": practice,
            "appt": appt,
            "first_name": p.first_names.split()[0],
            "when": timezone.localtime(appt.starts_at),
            "manage_url": manage_url(practice, raw_token) if raw_token else "",
            **extra,
        },
        practice_id=appt.practice_id,
    )


def notify_staff(practice: Practice, subject: str, text: str) -> None:
    from staff.models import Membership
    from staff.permissions import Cap
    from staff.services import can

    for m in Membership.objects.filter(status=Membership.Status.ACTIVE).select_related("user", "practice__plan"):
        if can(m, Cap.BOOKINGS_MANAGE):
            queue_email(to=m.user.email, subject=f"PracticeDesk: {subject}", text=text, practice_id=practice.pk)


@transaction.atomic
def create_request(
    *,
    practice: Practice,
    service: Service,
    practitioner: PractitionerProfile,
    start: datetime,
    patient: Any,
    visit_type: str,
    payment_choice: str,
    source: str = Appointment.Source.ONLINE,
    by_staff: User | None = None,
    **fields: Any,
) -> tuple[Appointment, str]:
    """Hold the slot and create a request. Raises SlotTaken if someone else got it first."""
    if not practice.accepts_online_bookings and source == Appointment.Source.ONLINE:
        raise ValidationError("This practice isn't taking online bookings right now.")
    if not service.offers(visit_type if visit_type != "phone" else "in_person") and source == Appointment.Source.ONLINE:
        raise ValidationError("That service isn't offered for this visit type.")
    if source == Appointment.Source.ONLINE and not practitioner.is_verified:
        raise ValidationError("This practitioner can't take online bookings yet.")
    raw, token_hash = _token()
    end = start + timedelta(minutes=service.duration_minutes)
    if blocked(practitioner, start, end):
        raise SlotTaken("The practitioner is unavailable then (blocked time or leave).")
    hold = min(add_working_hours(practitioner, timezone.now(), practice.hold_hours), start)
    try:
        with transaction.atomic():
            appt = Appointment.objects.create(
                reference=_reference(),
                patient=patient,
                practitioner=practitioner,
                service=service,
                visit_type=visit_type,
                starts_at=start,
                ends_at=end,
                status=S.REQUESTED,
                source=source,
                hold_expires_at=hold,
                payment_choice=payment_choice,
                manage_token_hash=token_hash,
                **fields,
            )
    except IntegrityError as exc:
        raise SlotTaken("Sorry, that time was just taken. Please choose another.") from exc
    StatusEvent.objects.create(appointment=appt, to_status=S.REQUESTED, actor=by_staff, actor_label=source)
    record(
        "booking.requested",
        target_type="appointment",
        target_id=appt.public_id,
        patient_ref=patient.public_id,
        details={"source": source},
    )
    if source == Appointment.Source.ONLINE:
        notify_patient(appt, "received", "booking request received (not yet confirmed)", raw)
        notify_staff(
            practice,
            "New booking request",
            f"A new booking request ({appt.reference}) is waiting for a decision. "
            f"The slot is held until {timezone.localtime(hold):%d %b %H:%M}.",
        )
    return appt, raw


def _reissue_token(appt: Appointment) -> str:
    raw, h = _token()
    appt.manage_token_hash = h
    appt.save(update_fields=["manage_token_hash"])
    return raw


@transaction.atomic
def confirm(
    appt: Appointment,
    user: User,
    *,
    cover_status: str = "",
    cover_reference: str = "",
    expected_portion: Decimal | None = None,
    quoted_fee: Decimal | None = None,
    deposit: Decimal | None = None,
    room: Any = None,
) -> None:
    appt = Appointment.objects.select_for_update().get(pk=appt.pk)
    if appt.payment_choice == Appointment.Payment.MEDICAL_AID:
        if not cover_status:
            raise ValidationError("Record the medical aid check you did outside PracticeDesk.")
        appt.cover_status = cover_status
        appt.cover_reference = cover_reference[:60]
        appt.cover_checked_at = timezone.now()
        appt.cover_checked_by = user
        appt.expected_patient_portion = expected_portion
    else:
        if quoted_fee is None:
            raise ValidationError("Record the quoted fee for this cash booking.")
        appt.quoted_fee = quoted_fee
        appt.deposit = deposit
    if room is not None:
        appt.room = room
    appt.decided_by = user
    appt.decided_at = timezone.now()
    appt.hold_expires_at = None
    transition(appt, S.CONFIRMED, user=user)
    notify_patient(appt, "confirmed", "your booking is confirmed", _reissue_token(appt))
    if appt.visit_type == "virtual":
        from telehealth.views import create_session

        create_session(appt)


@transaction.atomic
def ask_more_info(appt: Appointment, user: User, message: str) -> None:
    transition(appt, S.MORE_INFO, user=user, note=message)
    notify_patient(
        appt, "more_info", "the practice needs a little more information", _reissue_token(appt), message=message
    )


@transaction.atomic
def decline(appt: Appointment, user: User, reason: str) -> None:
    if not reason.strip():
        raise ValidationError("Give a short, polite reason.")
    appt.decline_reason = reason[:300]
    appt.decided_by = user
    appt.decided_at = timezone.now()
    transition(appt, S.DECLINED, user=user, note=reason)
    notify_patient(appt, "declined", "about your booking request", None, reason=reason)
    offer_to_waiting_list(appt)


@transaction.atomic
def propose_time(appt: Appointment, user: User, new_start: datetime) -> None:
    """Move the request to another time. The patient accepts through the manage link; staff then confirm."""
    old = appt.starts_at
    length = appt.ends_at - appt.starts_at
    if blocked(appt.practitioner, new_start, new_start + length):
        raise SlotTaken("The practitioner is unavailable then (blocked time or leave).")
    appt.starts_at, appt.ends_at = new_start, new_start + length
    try:
        with transaction.atomic():
            appt.save()
    except IntegrityError as exc:
        raise SlotTaken("That time is no longer free.") from exc
    if appt.status != S.REQUESTED:
        transition(appt, S.REQUESTED, user=user, note="New time proposed", old_start=old)
    else:
        StatusEvent.objects.create(
            appointment=appt,
            from_status=appt.status,
            to_status=appt.status,
            note="New time proposed",
            actor=user,
            old_starts_at=old,
        )
        record("booking.rescheduled", target_type="appointment", target_id=appt.public_id)
    notify_patient(appt, "proposed", "the practice suggested another time", _reissue_token(appt))


@transaction.atomic
def blocked(practitioner: PractitionerProfile, start: datetime, end: datetime) -> bool:
    """Leave, breaks and closures block staff bookings too. Overlapping appointments are stopped by the database."""
    from django.db.models import Q

    from practices.models import TimeOff

    return TimeOff.objects.filter(
        Q(practitioner=practitioner) | Q(practitioner__isnull=True), starts_at__lt=end, ends_at__gt=start
    ).exists()


def reschedule(
    appt: Appointment,
    user: User,
    new_start: datetime,
    *,
    practitioner: PractitionerProfile | None = None,
    notify: bool = True,
) -> None:
    """Staff move a booking (e.g. drag in the calendar). Kept as an event with the old time."""
    old = appt.starts_at
    length = appt.ends_at - appt.starts_at
    if blocked(practitioner or appt.practitioner, new_start, new_start + length):
        raise SlotTaken("The practitioner is unavailable then (blocked time or leave).")
    appt.starts_at, appt.ends_at = new_start, new_start + length
    if practitioner is not None:
        appt.practitioner = practitioner
    try:
        with transaction.atomic():
            appt.save()
    except IntegrityError as exc:
        raise SlotTaken("That time overlaps another booking.") from exc
    StatusEvent.objects.create(
        appointment=appt,
        from_status=appt.status,
        to_status=appt.status,
        note="Rescheduled",
        actor=user,
        old_starts_at=old,
    )
    record("booking.rescheduled", target_type="appointment", target_id=appt.public_id)
    if notify:
        notify_patient(appt, "changed", "your booking time changed", _reissue_token(appt))


@transaction.atomic
def cancel_by_practice(appt: Appointment, user: User, reason: str) -> None:
    transition(appt, S.CANCELLED_PRACTICE, user=user, note=reason)
    notify_patient(appt, "cancelled", "your booking was cancelled", None, reason=reason)
    offer_to_waiting_list(appt)


def cancellation_is_late(appt: Appointment, now: datetime | None = None) -> bool:
    return (appt.starts_at - (now or timezone.now())) < timedelta(hours=24)


@transaction.atomic
def cancel_by_patient(appt: Appointment) -> None:
    if appt.status not in (S.REQUESTED, S.MORE_INFO, S.CONFIRMED):
        raise ValidationError("This booking can no longer be cancelled online. Please call the practice.")
    appt.late_cancellation = cancellation_is_late(appt)
    transition(appt, S.CANCELLED_PATIENT, note="Late cancellation" if appt.late_cancellation else "")
    practice = Practice.objects.get(pk=appt.practice_id)
    notify_staff(practice, "Booking cancelled by patient", f"Booking {appt.reference} was cancelled by the patient.")
    offer_to_waiting_list(appt)


@transaction.atomic
def mark_no_show(appt: Appointment, user: User) -> None:
    if appt.starts_at > timezone.now():
        raise ValidationError("A visit can only be a no-show after its start time.")
    transition(appt, S.NO_SHOW, user=user)


def expire_holds(now: datetime | None = None) -> int:
    """Release requests nobody decided on in time; tell the patient; offer the slot to the waiting list."""
    now = now or timezone.now()
    n = 0
    for appt in Appointment.objects.select_for_update(skip_locked=True).filter(
        status__in=[S.REQUESTED, S.MORE_INFO], hold_expires_at__lte=now
    ):
        transition(appt, S.EXPIRED, note="Hold ended without a decision")
        notify_patient(appt, "expired", "your booking request has expired", None)
        offer_to_waiting_list(appt)
        n += 1
    return n


def warn_staff_before_hold_ends(now: datetime | None = None) -> int:
    now = now or timezone.now()
    due = Appointment.objects.filter(
        status__in=[S.REQUESTED, S.MORE_INFO],
        hold_warning_sent=False,
        hold_expires_at__lte=now + timedelta(hours=1),
        hold_expires_at__gt=now,
    )
    n = 0
    for appt in due:
        practice = Practice.objects.get(pk=appt.practice_id)
        notify_staff(
            practice,
            "A booking request is about to expire",
            f"Request {appt.reference} expires at {timezone.localtime(appt.hold_expires_at):%H:%M}. Please decide.",
        )
        appt.hold_warning_sent = True
        appt.save(update_fields=["hold_warning_sent"])
        n += 1
    return n


def send_reminders(practice: Practice, now: datetime | None = None) -> int:
    now = now or timezone.now()
    hours = [int(h) for h in practice.reminder_hours.split(",") if h.strip()]
    n = 0
    for appt in Appointment.objects.filter(
        status=S.CONFIRMED, starts_at__gt=now, starts_at__lte=now + timedelta(hours=max(hours, default=0))
    ):
        due = [str(h) for h in hours if appt.starts_at - now <= timedelta(hours=h)]
        if due and not set(due) <= set(appt.reminders_sent):
            notify_patient(appt, "reminder", "reminder of your visit", _reissue_token(appt))
            appt.reminders_sent = sorted(set(appt.reminders_sent) | set(due))
            appt.save(update_fields=["reminders_sent"])
            n += 1
    return n


def offer_to_waiting_list(appt: Appointment) -> int:
    """Tell people waiting for this service that a time opened. They request it; staff still confirm."""
    if appt.starts_at <= timezone.now():
        return 0
    entries = WaitingListEntry.objects.filter(
        status=WaitingListEntry.Status.WAITING,
        service=appt.service,
        earliest__lte=timezone.localdate(appt.starts_at),
        latest__gte=timezone.localdate(appt.starts_at),
    ).filter(models_q_practitioner(appt.practitioner_id))[:3]
    practice = Practice.objects.get(pk=appt.practice_id)
    n = 0
    for e in entries:
        e.status = WaitingListEntry.Status.OFFERED
        e.offered_start = appt.starts_at
        e.save(update_fields=["status", "offered_start"])
        if e.email:
            host = practice.hosts.filter(verified_at__isnull=False).first()
            queue_email(
                to=e.email,
                subject=f"{practice.name}: a time has opened up",
                template="emails/booking_waitlist_offer",
                context={
                    "practice": practice,
                    "name": e.name.split()[0],
                    "when": timezone.localtime(appt.starts_at),
                    "url": f"https://{host.hostname}/" if host else "",
                },
                practice_id=practice.pk,
            )
        record("waitlist.offered", target_type="waitlist", target_id=e.public_id)
        n += 1
    return n


def models_q_practitioner(practitioner_id: int) -> Any:
    from django.db.models import Q

    return Q(practitioner__isnull=True) | Q(practitioner_id=practitioner_id)


def first_available(
    practice: Practice, service: Service, practitioners: list[PractitionerProfile], days: int = 14
) -> Any:
    today = timezone.localdate()
    for i in range(days):
        slots = free_slots(practice, service, practitioners, today + timedelta(days=i))
        if slots:
            return slots[0]
    return None


def require_owner_of(appt: Appointment, raw_token: str) -> None:
    if not secrets.compare_digest(appt.manage_token_hash, hash_token(raw_token)):
        raise PermissionDenied
