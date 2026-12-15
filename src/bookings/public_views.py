"""The public booking page (one page per practice) and the patient's manage link.

These views run only on a practice's verified booking address. The practice context comes from the
address, never from the request body.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

from django import forms
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from bookings import services
from bookings.models import Appointment, WaitingListEntry
from bookings.slots import TZ, bookable_practitioners, free_slots
from core.middleware import client_ip
from patients.models import ConsentRecord, PatientMedicalAid
from patients.services import find_or_create_from_booking, validate_sa_id
from platform_admin.models import LegalDocument
from practices.models import Practice, PracticeScheme, PractitionerProfile, Service


def booking_public(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
    view.booking_public = True  # type: ignore[attr-defined]
    return view


def _practice(request: HttpRequest) -> Practice:
    pid = getattr(request, "booking_practice_id", None)
    if pid is None:
        raise Http404
    practice = Practice.objects.select_related("plan").get(pk=pid)
    if not practice.published_at or practice.status == Practice.Status.CANCELLED:
        raise Http404
    return practice


def _rate_ok(request: HttpRequest, bucket: str, limit: int, seconds: int = 3600) -> bool:
    key = f"pd:rl:{bucket}:{client_ip(request)}"
    n = cache.get(key, 0)
    if n >= limit:
        return False
    cache.set(key, n + 1, seconds)
    return True


def _visit_types(practice: Practice) -> list[tuple[str, str]]:
    return {
        Practice.Mode.IN_PERSON: [("in_person", "In person")],
        Practice.Mode.VIRTUAL: [("virtual", "Virtual (video)")],
        Practice.Mode.BOTH: [("in_person", "In person"), ("virtual", "Virtual (video)")],
    }[Practice.Mode(practice.mode)]


def _base_ctx(practice: Practice) -> dict[str, Any]:
    return {
        "p": practice,
        "practitioners": [pr for pr in PractitionerProfile.objects.filter(show_on_booking_page=True) if pr.is_verified],
        "services": Service.objects.filter(is_active=True),
        "schemes": PracticeScheme.objects.filter(is_active=True).select_related("scheme")
        if practice.accepts_medical_aid
        else [],
        "visit_types": _visit_types(practice),
        "powered_by": practice.shows_powered_by,
    }


@booking_public
@never_cache
def booking_home(request: HttpRequest) -> HttpResponse:
    practice = _practice(request)
    response = render(request, "bookings/public/home.html", _base_ctx(practice))
    if practice.noindex:
        response["X-Robots-Tag"] = "noindex, nofollow"
    return response


@booking_public
def brand_css(request: HttpRequest) -> HttpResponse:
    practice = _practice(request)
    css = f":root{{--brand:{practice.brand_primary};--accent:{practice.brand_accent}}}"
    response = HttpResponse(css, content_type="text/css")
    response["Cache-Control"] = "public, max-age=300"
    return response


@booking_public
def logo(request: HttpRequest) -> HttpResponse:
    practice = _practice(request)
    if not practice.logo:
        raise Http404
    response = HttpResponse(bytes(practice.logo), content_type=practice.logo_type)
    response["Cache-Control"] = "public, max-age=3600"
    response["Content-Security-Policy"] = "default-src 'none'"
    return response


@booking_public
@never_cache
def choose_time(request: HttpRequest) -> HttpResponse:
    practice = _practice(request)
    if not _rate_ok(request, "slots", 300):
        return render(request, "bookings/public/slow_down.html", status=429)
    service = get_object_or_404(Service, public_id=request.GET.get("service"), is_active=True)
    visit = request.GET.get("visit", "in_person")
    if visit not in dict(_visit_types(practice)) or not service.offers(visit):
        raise Http404
    candidates = bookable_practitioners(service)
    chosen = request.GET.get("practitioner")
    if chosen:
        candidates = [p for p in candidates if str(p.public_id) == chosen]
    try:
        day = date.fromisoformat(request.GET.get("date", "")) if request.GET.get("date") else None
    except ValueError:
        day = None
    today = timezone.localdate()
    if day is None:
        first = services.first_available(practice, service, candidates)
        day = timezone.localtime(first.start, TZ).date() if first else today
    day = max(day, today)
    slots = free_slots(practice, service, candidates, day)
    names = {p.pk: p for p in candidates}
    return render(
        request,
        "bookings/public/times.html",
        {
            **_base_ctx(practice),
            "service": service,
            "visit": visit,
            "chosen": chosen,
            "day": day,
            "days": [today + timedelta(days=i) for i in range(0, min(practice.booking_window_days, 14))],
            "slots": [(s, names[s.practitioner_id]) for s in slots],
            "all_candidates": bookable_practitioners(service),
        },
    )


class DetailsForm(forms.Form):
    website = forms.CharField(required=False, widget=forms.HiddenInput)  # honeypot; people leave it empty
    who = forms.ChoiceField(
        choices=[("self", "Myself"), ("child", "My child"), ("care", "Someone I care for")], widget=forms.RadioSelect
    )
    booked_by_name = forms.CharField(
        required=False, max_length=150, label="Your full name (if booking for someone else)"
    )
    returning = forms.ChoiceField(
        choices=[("new", "New patient"), ("returning", "Returning patient")], widget=forms.RadioSelect
    )
    first_names = forms.CharField(max_length=120)
    surname = forms.CharField(max_length=120)
    date_of_birth = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    sex = forms.ChoiceField(
        choices=[("F", "Female"), ("M", "Male"), ("I", "Intersex")], help_text="Needed for clinical documents."
    )
    gender = forms.CharField(required=False, max_length=60, label="Gender (optional)")
    id_number = forms.CharField(
        required=False, max_length=20, label="SA ID number", help_text="Used to make sure we open the right file."
    )
    passport_number = forms.CharField(required=False, max_length=30, label="Or passport number")
    mobile = forms.CharField(
        required=False, max_length=20, widget=forms.TextInput(attrs={"inputmode": "tel", "autocomplete": "tel"})
    )
    email = forms.EmailField(required=False, widget=forms.EmailInput(attrs={"autocomplete": "email"}))
    language = forms.CharField(required=False, max_length=40, label="Preferred language (optional)")
    access_needs = forms.CharField(required=False, max_length=200, label="Access needs (optional)")
    reason = forms.CharField(
        required=False,
        max_length=300,
        widget=forms.Textarea(attrs={"rows": 2}),
        label="Reason for visit (optional, short)",
    )
    payment = forms.ChoiceField(widget=forms.RadioSelect, label="How will you pay?")
    # Medical aid (shown only when chosen)
    scheme = forms.CharField(required=False, label="Medical aid")
    scheme_other = forms.CharField(required=False, max_length=120, label="My scheme is not listed: its name")
    plan = forms.CharField(required=False, max_length=120, label="Plan or option")
    membership_number = forms.CharField(required=False, max_length=40)
    dependant_code = forms.CharField(required=False, max_length=10)
    main_member_name = forms.CharField(
        required=False, max_length=150, label="Main member's name (if you're a dependant)"
    )
    main_member_id = forms.CharField(required=False, max_length=20, label="Main member's ID number")
    share_with_scheme = forms.BooleanField(
        required=False, label="I allow the practice to share these details with my scheme to check cover and claim."
    )
    ack_not_guaranteed = forms.BooleanField(
        required=False, label="I understand cover is not guaranteed and I may owe a balance."
    )
    # Virtual visits
    patient_location = forms.CharField(
        required=False, max_length=200, label="Where will you be during the call? (town or address)"
    )
    callback_number = forms.CharField(required=False, max_length=20, label="Number to call if the video drops")
    telehealth_consent = forms.BooleanField(required=False)
    # Consents (separate, unticked)
    booking_consent = forms.BooleanField(required=True)
    privacy_ack = forms.BooleanField(required=True)
    marketing = forms.BooleanField(
        required=False, label="Send me health news and offers (optional, separate from booking messages)"
    )

    def __init__(self, *args: Any, practice: Practice, visit: str, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.practice, self.visit = practice, visit
        methods = [m for m in practice.payment_methods.split(",") if m]
        labels = dict(Appointment.Payment.choices)
        choices = [(m, labels[m]) for m in methods if m in labels]
        if practice.accepts_medical_aid:
            choices.append(("medical_aid", "Medical aid"))
        self.fields["payment"].choices = choices  # type: ignore[attr-defined]
        if practice.require_id_number:
            self.fields["id_number"].help_text += " Required by this practice unless you give a passport number."
        for i, q in enumerate(practice.extra_questions or []):
            self.fields[f"extra_{i}"] = forms.CharField(required=False, max_length=300, label=q)

    def clean(self) -> dict[str, Any]:
        d = super().clean() or {}
        if d.get("website"):
            raise ValidationError("Please try again.")
        if not d.get("mobile") and not d.get("email"):
            raise ValidationError("Give a mobile number or an email address so the practice can reach you.")
        if self.visit == "virtual":
            if not d.get("email"):
                self.add_error("email", "An email address is needed for a virtual visit.")
            for f in ("patient_location", "callback_number"):
                if not d.get(f):
                    self.add_error(f, "Needed for a virtual visit.")
            if not d.get("telehealth_consent"):
                self.add_error("telehealth_consent", "Please read and accept the telehealth consent.")
        idn = (d.get("id_number") or "").replace(" ", "")
        if idn:
            try:
                dob = validate_sa_id(idn)
            except ValidationError as exc:
                self.add_error("id_number", exc)
            else:
                if d.get("date_of_birth") and dob != d["date_of_birth"]:
                    self.add_error("id_number", "The ID number's date of birth doesn't match the date you entered.")
        elif self.practice.require_id_number and not d.get("passport_number"):
            self.add_error("id_number", "This practice needs an ID or passport number.")
        if d.get("date_of_birth") and d["date_of_birth"] > timezone.localdate():
            self.add_error("date_of_birth", "That date is in the future.")
        if d.get("who") in ("child", "care") and not d.get("booked_by_name"):
            self.add_error("booked_by_name", "Tell us who is making the booking.")
        if d.get("payment") == "medical_aid":
            if not (d.get("scheme") or d.get("scheme_other")):
                self.add_error("scheme", "Choose your scheme, or type its name.")
            if not d.get("membership_number"):
                self.add_error("membership_number", "Needed for medical aid.")
            if not d.get("share_with_scheme"):
                self.add_error("share_with_scheme", "Needed so the practice can check your cover.")
            if not d.get("ack_not_guaranteed"):
                self.add_error("ack_not_guaranteed", "Please confirm you understand.")
        return d


def _parse_selection(request: HttpRequest, practice: Practice) -> tuple[Service, str, PractitionerProfile, datetime]:
    src = request.POST if request.method == "POST" else request.GET
    service = get_object_or_404(Service, public_id=src.get("service"), is_active=True)
    visit = src.get("visit", "in_person")
    prof = get_object_or_404(PractitionerProfile, public_id=src.get("practitioner"))
    start = parse_datetime(src.get("start", ""))
    if start is None or visit not in dict(_visit_types(practice)) or prof not in bookable_practitioners(service):
        raise Http404
    return service, visit, prof, start


def _consent_texts() -> dict[str, LegalDocument | None]:
    return {
        k: LegalDocument.objects.filter(kind=k, is_current=True).first()
        for k in ("booking_consent", "privacy_notice", "telehealth_consent")
    }


@booking_public
@never_cache
@require_http_methods(["GET", "POST"])
def details(request: HttpRequest) -> HttpResponse:
    practice = _practice(request)
    service, visit, prof, start = _parse_selection(request, practice)
    ctx = {
        **_base_ctx(practice),
        "service": service,
        "visit": visit,
        "prof": prof,
        "start": timezone.localtime(start, TZ),
        "consents": _consent_texts(),
    }
    if request.method == "GET":
        return render(
            request, "bookings/public/details.html", {**ctx, "form": DetailsForm(practice=practice, visit=visit)}
        )
    form = DetailsForm(request.POST, practice=practice, visit=visit)
    if not form.is_valid():
        return render(request, "bookings/public/details.html", {**ctx, "form": form}, status=400)
    if request.POST.get("confirm") != "yes":
        return render(request, "bookings/public/review.html", {**ctx, "form": form, "data": form.cleaned_data})
    if not _rate_ok(request, "submit", 6):
        return render(request, "bookings/public/slow_down.html", status=429)
    d = form.cleaned_data
    try:
        appt, raw = _submit(practice, service, visit, prof, start, d)
    except services.SlotTaken as exc:
        return render(request, "bookings/public/details.html", {**ctx, "form": form, "taken": str(exc)}, status=409)
    except ValidationError as exc:
        return render(
            request, "bookings/public/details.html", {**ctx, "form": form, "taken": " ".join(exc.messages)}, status=409
        )
    return render(request, "bookings/public/done.html", {**ctx, "appt": appt, "manage_url": f"/manage/{raw}/"})


def _submit(
    practice: Practice, service: Service, visit: str, prof: PractitionerProfile, start: datetime, d: dict[str, Any]
) -> tuple[Appointment, str]:
    from django.db import transaction

    from bookings.slots import is_slot_free

    if not is_slot_free(practice, service, prof, start):
        raise services.SlotTaken("Sorry, that time is no longer available. Please choose another.")
    with transaction.atomic():
        patient, _ = find_or_create_from_booking({**d, "mobile": d.get("mobile", ""), "email": d.get("email", "")})
        if d.get("marketing"):
            patient.marketing_opt_in = True
            patient.save(update_fields=["marketing_opt_in"])
        aid = None
        if d["payment"] == "medical_aid":
            ps = PracticeScheme.objects.filter(public_id=d.get("scheme")).first() if d.get("scheme") else None
            aid = PatientMedicalAid.objects.create(
                patient=patient,
                practice_scheme=ps,
                scheme_name=ps.display_name if ps else d["scheme_other"],
                plan=d.get("plan", ""),
                membership_number=d["membership_number"],
                dependant_code=d.get("dependant_code", ""),
                main_member_name=d.get("main_member_name", ""),
                main_member_id_number=d.get("main_member_id", ""),
                consent_to_share=True,
                acknowledged_no_guarantee=True,
            )
        who = d["who"]
        given_by = d["booked_by_name"] or patient.full_name
        for kind, doc in _consent_texts().items():
            if doc and (kind != "telehealth_consent" or visit == "virtual"):
                ConsentRecord.objects.create(
                    patient=patient,
                    kind=kind,
                    version=doc.version,
                    text=doc.body,
                    given_by=given_by,
                    basis="" if who == "self" else f"booked by {who}",
                )
        extras = {q: d.get(f"extra_{i}", "") for i, q in enumerate(practice.extra_questions or [])}
        return services.create_request(
            practice=practice,
            service=service,
            practitioner=prof,
            start=start,
            patient=patient,
            visit_type=visit,
            payment_choice=d["payment"],
            medical_aid=aid,
            reason=d.get("reason", ""),
            extra_answers=json.dumps(extras) if any(extras.values()) else "",
            booked_by_name=d["booked_by_name"] if who != "self" else "",
            booked_by_relationship=who if who != "self" else "",
            is_new_patient=d["returning"] == "new",
            patient_location=d.get("patient_location", ""),
            callback_number=d.get("callback_number", ""),
        )


class WaitForm(forms.Form):
    name = forms.CharField(max_length=150)
    mobile = forms.CharField(required=False, max_length=20)
    email = forms.EmailField(required=False)
    earliest = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    latest = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    consent = forms.BooleanField(label="I agree to be contacted about an earlier time.")

    def clean(self) -> dict[str, Any]:
        d = super().clean() or {}
        if not d.get("mobile") and not d.get("email"):
            raise ValidationError("Give a mobile number or an email address.")
        if d.get("earliest") and d.get("latest") and d["latest"] < d["earliest"]:
            raise ValidationError("The last date must be after the first.")
        return d


@booking_public
@require_http_methods(["GET", "POST"])
def waiting_list(request: HttpRequest) -> HttpResponse:
    practice = _practice(request)
    service = get_object_or_404(
        Service, public_id=request.GET.get("service") or request.POST.get("service"), is_active=True
    )
    form = WaitForm(request.POST or None)
    if request.method == "POST" and form.is_valid() and _rate_ok(request, "wait", 5):
        d = form.cleaned_data
        WaitingListEntry.objects.create(
            name=d["name"],
            mobile=d["mobile"],
            email=d["email"],
            service=service,
            earliest=d["earliest"],
            latest=d["latest"],
        )
        return render(request, "bookings/public/wait_done.html", _base_ctx(practice))
    return render(request, "bookings/public/wait.html", {**_base_ctx(practice), "form": form, "service": service})


def _appointment_for(raw: str) -> Appointment:
    appt = (
        Appointment.objects.select_related("patient", "service", "practitioner")
        .filter(manage_token_hash=services.hash_token(raw))
        .first()
    )
    if not isinstance(appt, Appointment):
        raise Http404
    return appt


@booking_public
@never_cache
@require_http_methods(["GET", "POST"])
def manage(request: HttpRequest, token: str) -> HttpResponse:
    practice = _practice(request)
    if not _rate_ok(request, "manage", 60):
        return render(request, "bookings/public/slow_down.html", status=429)
    appt = _appointment_for(token)
    error = ""
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "cancel":
                services.cancel_by_patient(appt)
            elif action == "reschedule":
                note = request.POST.get("note", "")[:200]
                services.notify_staff(
                    practice,
                    "Patient asked to change a booking",
                    f"Booking {appt.reference}: the patient asked for another time. Their note: {note}",
                )
                from audit.services import record

                record("booking.reschedule_requested", target_type="appointment", target_id=appt.public_id)
            elif action == "accept_time" and appt.status == Appointment.Status.REQUESTED:
                services.notify_staff(
                    practice,
                    "Patient accepted the proposed time",
                    f"Booking {appt.reference}: the patient accepted the new time. Please confirm it.",
                )
            else:
                raise PermissionDenied
        except ValidationError as exc:
            error = " ".join(exc.messages)
        else:
            return redirect(request.path)
    return render(
        request,
        "bookings/public/manage.html",
        {
            **_base_ctx(practice),
            "appt": appt,
            "error": error,
            "late": services.cancellation_is_late(appt),
            "token": token,
        },
    )


@booking_public
def calendar_file(request: HttpRequest, token: str) -> HttpResponse:
    practice = _practice(request)
    appt = _appointment_for(token)
    if appt.status != Appointment.Status.CONFIRMED:
        raise Http404
    from datetime import UTC

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//RegC PracticeDesk//EN",
        "BEGIN:VEVENT",
        f"UID:{appt.public_id}@practicedesk",
        f"DTSTAMP:{timezone.now().astimezone(UTC):%Y%m%dT%H%M%SZ}",
        f"DTSTART:{appt.starts_at.astimezone(UTC):%Y%m%dT%H%M%SZ}",
        f"DTEND:{appt.ends_at.astimezone(UTC):%Y%m%dT%H%M%SZ}",
        f"SUMMARY:Visit at {practice.name}",
        f"LOCATION:{'Video call' if appt.visit_type == 'virtual' else practice.address.replace(chr(10), ', ')}",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    response = HttpResponse("\r\n".join(lines), content_type="text/calendar")
    response["Content-Disposition"] = 'attachment; filename="visit.ics"'
    return response


@booking_public
def privacy(request: HttpRequest) -> HttpResponse:
    practice = _practice(request)
    doc = LegalDocument.objects.filter(kind="privacy_notice", is_current=True).first()
    return render(request, "bookings/public/privacy.html", {**_base_ctx(practice), "doc": doc})
