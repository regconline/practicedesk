"""Calendar, reception, queue, walk-ins, check-in, running-late notices, tablet mode and the daily printout."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from audit.services import record
from bookings import services
from bookings.models import Appointment, StatusEvent
from bookings.slots import TZ
from core.access import member_with
from core.forms import limit_choices
from notifications.services import queue_email
from patients.models import Patient
from patients.services import search
from practices.models import Practice, PractitionerProfile, Room, Service, TimeOff
from staff.permissions import Cap

S = Appointment.Status


def _day(request: HttpRequest) -> date:
    try:
        return date.fromisoformat(request.GET.get("date", ""))
    except ValueError:
        return timezone.localdate()


def calendar(request: HttpRequest) -> HttpResponse:
    member_with(request, Cap.BOOKINGS_VIEW, action="calendar.open")
    view = request.GET.get("view", "day")
    day = _day(request)
    start_day = day - timedelta(days=day.weekday()) if view == "week" else day
    days = [start_day + timedelta(days=i) for i in range(7 if view == "week" else 1)]
    lo = datetime.combine(days[0], datetime.min.time(), tzinfo=TZ)
    hi = datetime.combine(days[-1] + timedelta(days=1), datetime.min.time(), tzinfo=TZ)
    qs = (
        Appointment.objects.filter(starts_at__gte=lo, starts_at__lt=hi)
        .exclude(status__in=[S.DECLINED, S.EXPIRED])
        .select_related("patient", "service", "practitioner", "room")
    )
    prac = request.GET.get("practitioner")
    if prac:
        qs = qs.filter(practitioner__public_id=prac)
    if request.GET.get("room"):
        qs = qs.filter(room__public_id=request.GET["room"])
    if request.GET.get("visit"):
        qs = qs.filter(visit_type=request.GET["visit"])
    blocks = TimeOff.objects.filter(starts_at__lt=hi, ends_at__gt=lo).select_related("practitioner")
    by_day = {d: [a for a in qs if timezone.localtime(a.starts_at, TZ).date() == d] for d in days}
    return render(
        request,
        "bookings/staff/calendar.html",
        {
            "view": view,
            "day": day,
            "days": days,
            "by_day": by_day,
            "blocks": blocks,
            "prev": (days[0] - timedelta(days=7 if view == "week" else 1)).isoformat(),
            "next": (days[-1] + timedelta(days=1)).isoformat(),
            "practitioners": PractitionerProfile.objects.all(),
            "rooms": Room.objects.filter(is_active=True),
            "filters": request.GET,
        },
    )


class StaffBookingForm(forms.Form):
    patient = forms.CharField(widget=forms.HiddenInput)
    service = forms.ModelChoiceField(queryset=Service.unscoped.none())
    practitioner = forms.ModelChoiceField(queryset=PractitionerProfile.unscoped.none())
    starts_at = forms.DateTimeField(widget=forms.DateTimeInput(attrs={"type": "datetime-local"}))
    visit_type = forms.ChoiceField(choices=[("in_person", "In person"), ("virtual", "Virtual"), ("phone", "Phone")])
    source = forms.ChoiceField(choices=[("phone", "Phone booking"), ("walk_in", "Walk-in"), ("staff", "Other")])
    payment_choice = forms.ChoiceField(choices=Appointment.Payment.choices)
    quoted_fee = forms.DecimalField(required=False, decimal_places=2, min_value=0)
    room = forms.ModelChoiceField(queryset=Room.unscoped.none(), required=False)
    repeat_weeks = forms.IntegerField(
        required=False, min_value=0, max_value=12, initial=0, label="Repeat weekly for (weeks)"
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        limit_choices(self.fields["service"], Service.objects.filter(is_active=True))
        limit_choices(self.fields["practitioner"], PractitionerProfile.objects.all())
        limit_choices(self.fields["room"], Room.objects.filter(is_active=True))


@require_http_methods(["GET", "POST"])
def staff_booking(request: HttpRequest) -> HttpResponse:
    """Phone bookings, walk-ins and recurring visits. Staff creating the booking is the staff decision."""
    m = member_with(request, Cap.BOOKINGS_MANAGE, action="booking.staff_create")
    practice = Practice.objects.get(pk=m.practice_id)
    patient = Patient.objects.filter(public_id=request.GET.get("patient") or request.POST.get("patient")).first()
    form = StaffBookingForm(
        request.POST or None,
        initial={"patient": patient.public_id if patient else "", "starts_at": request.GET.get("start", "")},
    )
    if request.method == "POST" and form.is_valid() and patient is not None:
        d = form.cleaned_data
        made = 0
        try:
            for week in range((d["repeat_weeks"] or 0) + 1):
                start = d["starts_at"] + timedelta(weeks=week)
                appt, _ = services.create_request(
                    practice=practice,
                    service=d["service"],
                    practitioner=d["practitioner"],
                    start=start,
                    patient=patient,
                    visit_type=d["visit_type"],
                    payment_choice=d["payment_choice"],
                    source=d["source"],
                    by_staff=m.user,
                    is_new_patient=False,
                    room=d["room"],
                )
                if d["payment_choice"] == Appointment.Payment.MEDICAL_AID:
                    services.confirm(appt, m.user, cover_status=Appointment.Cover.NOT_CHECKED, room=d["room"])
                else:
                    services.confirm(
                        appt,
                        m.user,
                        quoted_fee=d["quoted_fee"]
                        if d["quoted_fee"] is not None
                        else (d["service"].price or Decimal("0")),
                        room=d["room"],
                    )
                if d["source"] == "walk_in" and week == 0:
                    services.transition(appt, S.ARRIVED, user=m.user, note="Walk-in")
                    appt.queue = Appointment.Queue.ARRIVED
                    appt.save(update_fields=["queue"])
                made += 1
        except (services.SlotTaken, ValidationError) as exc:
            messages.error(
                request,
                (str(exc) if isinstance(exc, services.SlotTaken) else " ".join(exc.messages))
                + f" ({made} booked before this.)",
            )
        else:
            messages.success(request, f"{made} booking(s) made and confirmed.")
            return redirect(f"/desk/calendar/?date={timezone.localtime(d['starts_at'], TZ).date().isoformat()}")
    results = list(search(request.GET.get("q", ""))[:10]) if request.GET.get("q") else []
    return render(
        request,
        "bookings/staff/new.html",
        {"form": form, "patient": patient, "results": results, "q": request.GET.get("q", "")},
    )


class BlockForm(forms.ModelForm):  # type: ignore[type-arg]
    class Meta:
        model = TimeOff
        fields = ["practitioner", "starts_at", "ends_at", "reason"]
        widgets = {
            "starts_at": forms.DateTimeInput(attrs={"type": "datetime-local"}),
            "ends_at": forms.DateTimeInput(attrs={"type": "datetime-local"}),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        limit_choices(self.fields["practitioner"], PractitionerProfile.objects.all())


@require_http_methods(["GET", "POST"])
def block_time(request: HttpRequest) -> HttpResponse:
    member_with(request, Cap.BOOKINGS_MANAGE, action="calendar.block")
    form = BlockForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        record("calendar.blocked")
        messages.success(request, "Time blocked.")
        return redirect("calendar")
    return render(request, "setup/form.html", {"form": form, "title": "Block time or add leave"})


@require_http_methods(["GET", "POST"])
def move(request: HttpRequest, public_id: str) -> HttpResponse:
    """Reschedule (the calendar's drag-and-drop posts here too). Shows a confirmation step."""
    m = member_with(request, Cap.BOOKINGS_MANAGE, action="booking.move")
    appt = get_object_or_404(
        Appointment.objects.select_related("patient", "service", "practitioner"), public_id=public_id
    )
    if request.method == "POST" and request.POST.get("confirmed") == "yes":
        try:
            new = datetime.fromisoformat(request.POST["starts_at"])
            if timezone.is_naive(new):
                new = new.replace(tzinfo=TZ)
            prac = PractitionerProfile.objects.filter(public_id=request.POST.get("practitioner")).first()
            services.reschedule(appt, m.user, new, practitioner=prac, notify=request.POST.get("notify") == "on")
        except (KeyError, ValueError):
            messages.error(request, "Choose a valid time.")
        except services.SlotTaken as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Moved.")
            return redirect(f"/desk/calendar/?date={timezone.localtime(appt.starts_at, TZ).date().isoformat()}")
    proposed = (
        request.POST.get("starts_at")
        or request.GET.get("starts_at")
        or timezone.localtime(appt.starts_at, TZ).strftime("%Y-%m-%dT%H:%M")
    )
    return render(
        request,
        "bookings/staff/move.html",
        {"appt": appt, "proposed": proposed, "practitioners": PractitionerProfile.objects.all()},
    )


def reception(request: HttpRequest) -> HttpResponse:
    member_with(request, Cap.BOOKINGS_VIEW, action="reception.open")
    today = timezone.localdate()
    lo = datetime.combine(today, datetime.min.time(), tzinfo=TZ)
    todays = (
        Appointment.objects.filter(starts_at__gte=lo, starts_at__lt=lo + timedelta(days=1))
        .exclude(status__in=[S.DECLINED, S.EXPIRED, S.REQUESTED, S.MORE_INFO])
        .select_related("patient", "service", "practitioner")
    )
    return render(
        request, "bookings/staff/reception.html", {"todays": todays, "queue_choices": Appointment.Queue.choices}
    )


class CheckInForm(forms.Form):
    identity_checked = forms.BooleanField(label="I checked the patient's identity (ID document or known patient)")
    mobile = forms.CharField(required=False, max_length=20)
    email = forms.EmailField(required=False)
    contact_confirmed = forms.BooleanField(required=False, label="Contact details confirmed with the patient")


@require_http_methods(["GET", "POST"])
def check_in(request: HttpRequest, public_id: str) -> HttpResponse:
    m = member_with(request, Cap.BOOKINGS_MANAGE, action="booking.check_in")
    appt = get_object_or_404(Appointment.objects.select_related("patient"), public_id=public_id)
    p = appt.patient
    form = CheckInForm(request.POST or None, initial={"mobile": p.mobile, "email": p.email})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        if (d["mobile"], d["email"]) != (p.mobile, p.email):
            p.mobile, p.email = d["mobile"], d["email"]
            p.contact_changed_at = timezone.now()
            p.contact_verified_at = None
        if d["contact_confirmed"]:
            p.contact_verified_at = timezone.now()
        p.save()
        try:
            services.transition(appt, S.ARRIVED, user=m.user, note="Checked in, identity checked")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("reception")
        appt.queue = Appointment.Queue.ARRIVED
        appt.save(update_fields=["queue"])
        messages.success(request, f"{p.full_name} checked in.")
        return redirect("reception")
    return render(request, "bookings/staff/check_in.html", {"form": form, "appt": appt})


@require_POST
def set_queue(request: HttpRequest, public_id: str) -> HttpResponse:
    m = member_with(request, Cap.BOOKINGS_VIEW, action="queue.update")
    appt = get_object_or_404(Appointment, public_id=public_id)
    q = request.POST.get("queue", "")
    if q not in Appointment.Queue.values:
        return HttpResponse("Unknown queue state", status=400)
    appt.queue = q
    appt.save(update_fields=["queue"])
    try:
        if q == Appointment.Queue.IN_CONSULTATION and appt.status == S.ARRIVED:
            services.transition(appt, S.IN_CONSULTATION, user=m.user)
        elif q in (Appointment.Queue.CHECKOUT, Appointment.Queue.LEFT) and appt.status in (
            S.ARRIVED,
            S.IN_CONSULTATION,
        ):
            services.transition(appt, S.COMPLETED, user=m.user)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    record("queue.updated", target_type="appointment", target_id=appt.public_id, details={"queue": q})
    return redirect(request.POST.get("next") or "reception")


@require_POST
def running_late(request: HttpRequest) -> HttpResponse:
    """Staff choose to tell today's later patients that a practitioner is running late. No clinical detail."""
    m = member_with(request, Cap.BOOKINGS_MANAGE, action="booking.running_late")
    prac = get_object_or_404(PractitionerProfile, public_id=request.POST.get("practitioner"))
    minutes = max(5, min(240, int(request.POST.get("minutes", "15") or 15)))
    practice = Practice.objects.get(pk=m.practice_id)
    now = timezone.now()
    end_of_day = datetime.combine(timezone.localdate(), datetime.max.time(), tzinfo=TZ)
    sent = 0
    for appt in Appointment.objects.filter(
        practitioner=prac, status=S.CONFIRMED, starts_at__gte=now, starts_at__lte=end_of_day
    ).select_related("patient"):
        if appt.patient.email:
            queue_email(
                to=appt.patient.email,
                subject=f"{practice.name}: running about {minutes} minutes late",
                text=f"Hello {appt.patient.first_names.split()[0]},\n\n"
                f"{practice.name} is running about {minutes} minutes late today. "
                f"Your visit at {timezone.localtime(appt.starts_at):%H:%M} may start later. We're sorry for the wait.",
                practice_id=practice.pk,
            )
            sent += 1
    record("booking.running_late_sent", details={"sent": sent, "minutes": minutes})
    messages.success(request, f"Running-late notice sent to {sent} patient(s).")
    return redirect("reception")


def tablet(request: HttpRequest, public_id: str) -> HttpResponse:
    """Reception tablet mode: one patient's form, never the list. Leaving needs a staff sign-in."""
    m = member_with(request, Cap.BOOKINGS_MANAGE, action="tablet.open")
    appt = get_object_or_404(Appointment.objects.select_related("patient"), public_id=public_id)
    p = appt.patient
    if request.method == "POST":
        p.mobile = request.POST.get("mobile", p.mobile)[:20]
        p.email = request.POST.get("email", p.email)[:254]
        p.address = request.POST.get("address", p.address)[:500]
        p.emergency_contact = request.POST.get("emergency_contact", p.emergency_contact)[:200]
        p.contact_changed_at = timezone.now()
        p.save()
        record(
            "patient.self_updated_on_tablet",
            target_type="patient",
            target_id=p.public_id,
            patient_ref=p.public_id,
            role=m.role,
        )
        request.session["pd_locked"] = True  # hand back to staff: screen locks
        return render(request, "bookings/staff/tablet_done.html")
    return render(request, "bookings/staff/tablet.html", {"p": p})


def daily_printout(request: HttpRequest) -> HttpResponse:
    """A printable day list for load-shedding or internet loss."""
    m = member_with(request, Cap.BOOKINGS_VIEW, action="calendar.printed")
    day = _day(request)
    lo = datetime.combine(day, datetime.min.time(), tzinfo=TZ)
    appts = Appointment.objects.filter(
        starts_at__gte=lo, starts_at__lt=lo + timedelta(days=1), status__in=Appointment.ACTIVE
    ).select_related("patient", "service", "practitioner")
    record("calendar.printed", details={"day": day.isoformat(), "count": appts.count()}, role=m.role)
    return render(
        request,
        "bookings/staff/print.html",
        {"day": day, "appts": appts, "practice": Practice.objects.get(pk=m.practice_id)},
    )


def status_history(appt: Appointment) -> list[StatusEvent]:
    return list(appt.events.all())
