"""Staff booking inbox: every request reaches a staff decision."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST

from audit.services import record
from bookings import services
from bookings.models import Appointment, WaitingListEntry
from bookings.slots import free_slots
from core.access import member_with
from practices.models import Practice, Room
from staff.models import Membership
from staff.permissions import Cap


def _m(request: HttpRequest, cap: Cap = Cap.BOOKINGS_MANAGE) -> Membership:
    return member_with(request, cap, action="bookings.open")


def inbox(request: HttpRequest) -> HttpResponse:
    _m(request)
    pending = (
        Appointment.objects.filter(status__in=[Appointment.Status.REQUESTED, Appointment.Status.MORE_INFO])
        .select_related("patient", "service", "practitioner")
        .order_by("hold_expires_at")
    )
    return render(request, "bookings/staff/inbox.html", {"pending": pending, "now": timezone.now()})


def _money(raw: str | None) -> Decimal | None:
    if not raw:
        return None
    try:
        value = Decimal(raw).quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ValidationError("Enter an amount like 550.00") from exc
    if value < 0:
        raise ValidationError("Amounts can't be negative.")
    return value


def request_detail(request: HttpRequest, public_id: str) -> HttpResponse:
    m = _m(request)
    appt = get_object_or_404(
        Appointment.objects.select_related("patient", "service", "practitioner", "medical_aid"), public_id=public_id
    )
    record(
        "booking.viewed",
        target_type="appointment",
        target_id=appt.public_id,
        patient_ref=appt.patient.public_id,
        role=m.role,
    )
    practice = Practice.objects.get(pk=m.practice_id)
    alternatives = []
    if appt.is_active:
        for i in range(7):
            alternatives += free_slots(
                practice, appt.service, [appt.practitioner], timezone.localdate() + timedelta(days=i), for_staff=True
            )
            if len(alternatives) > 12:
                break
    return render(
        request,
        "bookings/staff/detail.html",
        {
            "appt": appt,
            "events": appt.events.select_related("actor"),
            "alternatives": alternatives[:12],
            "extra": json.loads(appt.extra_answers) if appt.extra_answers else {},
            "rooms": Room.objects.filter(is_active=True),
            "covers": Appointment.Cover.choices,
        },
    )


@require_POST
def decide(request: HttpRequest, public_id: str) -> HttpResponse:
    m = _m(request)
    appt = get_object_or_404(Appointment, public_id=public_id)
    action = request.POST.get("action", "")
    try:
        if action == "confirm":
            room = Room.objects.filter(public_id=request.POST.get("room")).first() if request.POST.get("room") else None
            services.confirm(
                appt,
                m.user,
                cover_status=request.POST.get("cover_status", ""),
                cover_reference=request.POST.get("cover_reference", ""),
                expected_portion=_money(request.POST.get("expected_portion")),
                quoted_fee=_money(request.POST.get("quoted_fee")),
                deposit=_money(request.POST.get("deposit")),
                room=room,
            )
            messages.success(request, f"Confirmed. The patient has been sent the details ({appt.reference}).")
        elif action == "more_info":
            services.ask_more_info(
                appt, m.user, request.POST.get("message", "").strip()[:300] or "Please contact the practice."
            )
            messages.success(request, "The patient was asked for more information.")
        elif action == "decline":
            services.decline(appt, m.user, request.POST.get("reason", ""))
            messages.success(request, "Declined. The patient was told politely.")
        elif action == "propose":
            new = parse_datetime(request.POST.get("start", ""))
            if new is None:
                raise ValidationError("Choose a time.")
            services.propose_time(appt, m.user, new)
            messages.success(request, "New time proposed. Confirm once the patient accepts.")
        elif action == "cancel":
            services.cancel_by_practice(
                appt, m.user, request.POST.get("reason", "")[:300] or "Cancelled by the practice"
            )
            messages.success(request, "Cancelled. The patient was told.")
        elif action == "no_show":
            services.mark_no_show(appt, m.user)
            messages.success(request, "Marked as a no-show.")
        else:
            raise ValidationError("Unknown action.")
    except services.SlotTaken as exc:
        messages.error(request, str(exc))
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    return redirect("booking-detail", public_id=appt.public_id)


def waiting(request: HttpRequest) -> HttpResponse:
    _m(request)
    if request.method == "POST":
        e = get_object_or_404(WaitingListEntry, public_id=request.POST.get("entry"))
        e.status = WaitingListEntry.Status.REMOVED
        e.save(update_fields=["status"])
        record("waitlist.removed", target_type="waitlist", target_id=e.public_id)
        return redirect("booking-waiting")
    entries = WaitingListEntry.objects.exclude(status=WaitingListEntry.Status.REMOVED).select_related(
        "service", "practitioner"
    )
    return render(request, "bookings/staff/waiting.html", {"entries": entries})
