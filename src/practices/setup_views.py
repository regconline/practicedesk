"""Guided setup screens. Each step saves on its own, so setup can be resumed at any time."""

from __future__ import annotations

import io
from typing import Any

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from audit.services import record
from core.forms import limit_choices
from platform_admin.models import LegalDocument
from practices import setup
from practices.models import (
    AvailabilityRule,
    Practice,
    PracticeScheme,
    PractitionerProfile,
    Room,
    Scheme,
    Service,
    TimeOff,
)
from staff.models import Membership
from staff.permissions import Cap, Role
from staff.services import require

SETUP_CAP = Cap.SECURITY_SETTINGS  # owners, and managers who may manage staff and settings


def _ctx(request: HttpRequest) -> tuple[Membership, Practice]:
    m = getattr(request, "membership", None)
    require(m, SETUP_CAP, action="setup.open")
    assert m is not None
    return m, Practice.objects.select_related("plan").get(pk=m.practice_id)


def _form_page(
    request: HttpRequest, title: str, form: forms.BaseForm, help_text: str = "", extra: dict[str, Any] | None = None
) -> HttpResponse:
    return render(request, "setup/form.html", {"title": title, "form": form, "help": help_text, **(extra or {})})


def setup_home(request: HttpRequest) -> HttpResponse:
    _, practice = _ctx(request)
    steps = setup.checklist(practice)
    done = sum(1 for s in steps if s.done)
    return render(
        request,
        "setup/home.html",
        {
            "steps": steps,
            "done": done,
            "total": len(steps),
            "blockers": setup.publish_blockers(practice),
            "practice_obj": practice,
        },
    )


class DetailsForm(forms.ModelForm):  # type: ignore[type-arg]
    class Meta:
        model = Practice
        fields = [
            "name",
            "legal_name",
            "practice_number",
            "phone",
            "whatsapp",
            "email",
            "address",
            "map_link",
            "parking_notes",
            "information_officer",
        ]
        labels = {
            "name": "Trading name",
            "practice_number": "Practice number",
            "information_officer": "Information officer (POPIA)",
        }
        widgets = {"address": forms.Textarea(attrs={"rows": 3})}


@require_http_methods(["GET", "POST"])
def setup_details(request: HttpRequest) -> HttpResponse:
    _, practice = _ctx(request)
    form = DetailsForm(request.POST or None, instance=practice)
    if request.method == "POST" and form.is_valid():
        form.save()
        record(
            "setup.details_saved",
            target_type="practice",
            target_id=practice.public_id,
            details={"fields": form.changed_data},
        )
        messages.success(request, "Practice details saved.")
        return redirect("setup-home")
    return _form_page(request, "Practice details", form, "Shown on your booking page, invoices and documents.")


@require_http_methods(["GET", "POST"])
def setup_terms(request: HttpRequest) -> HttpResponse:
    m, practice = _ctx(request)
    if m.role != Role.OWNER:
        raise PermissionDenied
    docs = {d.kind: d for d in LegalDocument.objects.filter(is_current=True, kind__in=["subscription", "operator"])}
    if request.method == "POST":
        for kind, doc in docs.items():
            if request.POST.get(kind) == "yes":
                setup.accept_terms(practice, m.user, kind, doc.version)
        messages.success(request, "Thank you. Your acceptance, name and time were recorded.")
        return redirect("setup-home")
    return render(request, "setup/terms.html", {"docs": docs.values(), "accepted": practice.terms_accepted or {}})


class PractitionerForm(forms.ModelForm):  # type: ignore[type-arg]
    membership = forms.ModelChoiceField(queryset=Membership.unscoped.none(), label="Staff member")

    class Meta:
        model = PractitionerProfile
        fields = [
            "membership",
            "registered_name",
            "council",
            "registration_number",
            "profession",
            "register_category",
            "specialities",
            "conditions_on_practice",
            "qualifications",
            "practice_number",
            "show_on_booking_page",
        ]
        labels = {"registered_name": "Full names exactly as registered"}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        limit_choices(
            self.fields["membership"],
            Membership.objects.filter(
                status=Membership.Status.ACTIVE, role__in=[Role.OWNER, Role.PRACTITIONER], practitioner__isnull=True
            ).select_related("user"),
        )

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if data.get("council") and data.get("registration_number"):
            setup.check_registration_format(data["council"], data["registration_number"])
        return data


@require_http_methods(["GET", "POST"])
def setup_practitioners(request: HttpRequest) -> HttpResponse:
    _ctx(request)
    form = PractitionerForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        p = form.save()
        Membership.objects.filter(pk=p.membership_id, role=Role.OWNER).update(owner_practises=True)
        record("practitioner.added", target_type="practitioner", target_id=p.public_id)
        messages.success(request, f"{p.registered_name} added. RegC will contact you to verify the registration.")
        return redirect("setup-practitioners")
    profiles = PractitionerProfile.objects.select_related("membership__user").prefetch_related("checks")
    return render(request, "setup/practitioners.html", {"form": form, "profiles": profiles})


class ModeForm(forms.ModelForm):  # type: ignore[type-arg]
    class Meta:
        model = Practice
        fields = [
            "mode",
            "hold_hours",
            "booking_window_days",
            "min_notice_hours",
            "buffer_minutes",
            "require_id_number",
            "reminder_hours",
            "require_payment_before_video",
        ]
        labels = {"mode": "Where you see patients", "hold_hours": "Hold a requested slot for (working hours)"}

    def clean_reminder_hours(self) -> str:
        raw = self.cleaned_data["reminder_hours"]
        try:
            hours = sorted({int(x) for x in raw.split(",") if x.strip()}, reverse=True)
        except ValueError as exc:
            raise ValidationError("Use whole hours separated by commas, e.g. 48,2.") from exc
        if not hours or any(h < 1 or h > 168 for h in hours):
            raise ValidationError("Each reminder must be between 1 and 168 hours before.")
        return ",".join(str(h) for h in hours)


@require_http_methods(["GET", "POST"])
def setup_mode(request: HttpRequest) -> HttpResponse:
    _, practice = _ctx(request)
    form = ModeForm(request.POST or None, instance=practice)
    if request.method == "POST" and form.is_valid():
        form.save()
        setup.mark_step(practice, "mode")
        record(
            "setup.booking_rules_saved",
            target_type="practice",
            target_id=practice.public_id,
            details={"fields": form.changed_data},
        )
        messages.success(request, "Saved.")
        return redirect("setup-home")
    return _form_page(
        request,
        "How you work and booking rules",
        form,
        "Every request waits for a staff decision. The hold keeps the slot free while you decide.",
    )


class ServiceForm(forms.ModelForm):  # type: ignore[type-arg]
    class Meta:
        model = Service
        fields = [
            "name",
            "duration_minutes",
            "price",
            "show_price",
            "visit_type",
            "code",
            "practitioners",
            "is_active",
            "sort_order",
        ]
        widgets = {"practitioners": forms.CheckboxSelectMultiple}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        limit_choices(self.fields["practitioners"], PractitionerProfile.objects.all())


@require_http_methods(["GET", "POST"])
def setup_services(request: HttpRequest, public_id: str | None = None) -> HttpResponse:
    _ctx(request)
    instance = get_object_or_404(Service, public_id=public_id) if public_id else None
    form = ServiceForm(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        svc = form.save()
        record("service.saved", target_type="service", target_id=svc.public_id)
        messages.success(request, f"{svc.name} saved.")
        return redirect("setup-services")
    return render(
        request, "setup/services.html", {"form": form, "services": Service.objects.all(), "editing": instance}
    )


class HoursForm(forms.Form):
    practitioner = forms.ModelChoiceField(queryset=PractitionerProfile.unscoped.none())
    weekdays = forms.MultipleChoiceField(
        choices=list(enumerate(["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"])),
        widget=forms.CheckboxSelectMultiple,
    )
    start = forms.TimeField(widget=forms.TimeInput(attrs={"type": "time"}))
    end = forms.TimeField(widget=forms.TimeInput(attrs={"type": "time"}))
    room = forms.ModelChoiceField(queryset=Room.unscoped.none(), required=False)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        limit_choices(self.fields["practitioner"], PractitionerProfile.objects.all())
        limit_choices(self.fields["room"], Room.objects.filter(is_active=True))

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if data.get("start") and data.get("end") and data["end"] <= data["start"]:
            raise ValidationError("The end time must be after the start time.")
        return data


class TimeOffForm(forms.ModelForm):  # type: ignore[type-arg]
    class Meta:
        model = TimeOff
        fields = ["practitioner", "starts_at", "ends_at", "reason"]
        widgets = {
            "starts_at": forms.DateTimeInput(attrs={"type": "datetime-local"}),
            "ends_at": forms.DateTimeInput(attrs={"type": "datetime-local"}),
        }
        labels = {"practitioner": "Practitioner (leave empty for the whole practice)"}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        limit_choices(self.fields["practitioner"], PractitionerProfile.objects.all())


@require_http_methods(["GET", "POST"])
def setup_hours(request: HttpRequest) -> HttpResponse:
    _ctx(request)
    form = HoursForm(request.POST if request.POST.get("kind") == "hours" else None)
    off_form = TimeOffForm(request.POST if request.POST.get("kind") == "off" else None)
    if request.method == "POST" and request.POST.get("kind") == "hours" and form.is_valid():
        d = form.cleaned_data
        for wd in d["weekdays"]:
            AvailabilityRule.objects.create(
                practitioner=d["practitioner"], weekday=int(wd), start=d["start"], end=d["end"], room=d["room"]
            )
        record("setup.hours_added", details={"days": len(d["weekdays"])})
        messages.success(request, "Hours added.")
        return redirect("setup-hours")
    if request.method == "POST" and request.POST.get("kind") == "off" and off_form.is_valid():
        off_form.save()
        record("setup.time_off_added")
        messages.success(request, "Time off added. No bookings can be made in it.")
        return redirect("setup-hours")
    if request.method == "POST" and request.POST.get("kind") == "delete":
        AvailabilityRule.objects.filter(public_id=request.POST.get("rule")).delete()
        record("setup.hours_removed")
        return redirect("setup-hours")
    return render(
        request,
        "setup/hours.html",
        {
            "form": form,
            "off_form": off_form,
            "rules": AvailabilityRule.objects.select_related("practitioner", "room"),
            "time_off": TimeOff.objects.order_by("-starts_at")[:20],
        },
    )


class PaymentsForm(forms.ModelForm):  # type: ignore[type-arg]
    methods = forms.MultipleChoiceField(
        choices=[("cash", "Cash"), ("card", "Card machine"), ("eft", "EFT"), ("link", "Payment link")],
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )

    class Meta:
        model = Practice
        fields = ["cash_welcome", "accepts_medical_aid"]
        labels = {
            "cash_welcome": "Show 'Cash patients welcome'",
            "accepts_medical_aid": "Offer medical aid on the booking page",
        }


@require_http_methods(["GET", "POST"])
def setup_schemes(request: HttpRequest) -> HttpResponse:
    _, practice = _ctx(request)
    form = PaymentsForm(
        request.POST or None, instance=practice, initial={"methods": practice.payment_methods.split(",")}
    )
    if request.method == "POST" and request.POST.get("kind") == "scheme":
        scheme = Scheme.objects.filter(pk=request.POST.get("scheme") or 0, is_active=True).first()
        custom = request.POST.get("custom_name", "").strip()[:120]
        if scheme or custom:
            PracticeScheme.objects.create(
                scheme=scheme,
                custom_name="" if scheme else custom,
                patient_note=request.POST.get("patient_note", "")[:200],
                staff_notes=request.POST.get("staff_notes", "")[:2000],
            )
            record("setup.scheme_added")
        return redirect("setup-schemes")
    if request.method == "POST" and request.POST.get("kind") == "toggle":
        ps = get_object_or_404(PracticeScheme, public_id=request.POST.get("ps"))
        ps.is_active = not ps.is_active
        ps.save(update_fields=["is_active"])
        record("setup.scheme_toggled", details={"active": ps.is_active})
        return redirect("setup-schemes")
    if request.method == "POST" and form.is_valid():
        form.save()
        practice.payment_methods = ",".join(form.cleaned_data["methods"]) or "cash"
        practice.save(update_fields=["payment_methods"])
        setup.mark_step(practice, "payments")
        record("setup.payments_saved")
        messages.success(request, "Saved.")
        return redirect("setup-home")
    return render(
        request,
        "setup/schemes.html",
        {
            "form": form,
            "schemes": PracticeScheme.objects.select_related("scheme"),
            "available": Scheme.objects.filter(is_active=True),
        },
    )


class BrandingForm(forms.ModelForm):  # type: ignore[type-arg]
    logo_file = forms.FileField(required=False, label="Logo (PNG, JPEG or WebP, under 512 KB)")

    class Meta:
        model = Practice
        fields = ["welcome_line", "brand_primary", "brand_accent", "show_prices", "holiday_message"]
        widgets = {
            "brand_primary": forms.TextInput(attrs={"type": "color"}),
            "brand_accent": forms.TextInput(attrs={"type": "color"}),
        }

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if data.get("brand_primary") and data.get("brand_accent"):
            problems = setup.check_brand_colours(data["brand_primary"], data["brand_accent"])
            if problems:
                raise ValidationError(problems)
        f = data.get("logo_file")
        if f:
            raw = f.read()
            setup.validate_image(raw, f.content_type or "")
            data["logo_bytes"] = (raw, f.content_type)
        return data


@require_http_methods(["GET", "POST"])
def setup_branding(request: HttpRequest) -> HttpResponse:
    _, practice = _ctx(request)
    form = BrandingForm(request.POST or None, request.FILES or None, instance=practice)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        if "logo_bytes" in form.cleaned_data:
            obj.logo, obj.logo_type = form.cleaned_data["logo_bytes"]
        obj.save()
        record("setup.branding_saved", details={"fields": form.changed_data})
        messages.success(request, "Branding saved.")
        return redirect("setup-home")
    return _form_page(
        request,
        "Booking page and branding",
        form,
        "Colours are checked for readable contrast. The page stays one simple page whose only job is booking.",
        {"multipart": True},
    )


class PoliciesForm(forms.ModelForm):  # type: ignore[type-arg]
    extra_questions_text = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 4}),
        label="Extra booking questions (one per line, up to 5)",
    )

    class Meta:
        model = Practice
        fields = ["payment_policy", "cancellation_policy", "late_policy", "emergency_notice", "urgent_guidance"]
        widgets = {f: forms.Textarea(attrs={"rows": 3}) for f in fields}

    def clean_extra_questions_text(self) -> list[str]:
        qs = [q.strip()[:200] for q in self.cleaned_data["extra_questions_text"].splitlines() if q.strip()]
        if len(qs) > 5:
            raise ValidationError("Up to 5 extra questions.")
        return qs


@require_http_methods(["GET", "POST"])
def setup_policies(request: HttpRequest) -> HttpResponse:
    _, practice = _ctx(request)
    form = PoliciesForm(
        request.POST or None,
        instance=practice,
        initial={"extra_questions_text": "\n".join(practice.extra_questions or [])},
    )
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.extra_questions = form.cleaned_data["extra_questions_text"]
        obj.save()
        record("setup.policies_saved", details={"fields": form.changed_data})
        messages.success(request, "Policies saved.")
        return redirect("setup-home")
    return _form_page(
        request,
        "Policies, emergency notice and questions",
        form,
        "Write these in your own words. PracticeDesk does not supply clinical or legal wording.",
    )


@require_http_methods(["GET", "POST"])
def setup_publish(request: HttpRequest) -> HttpResponse:
    m, practice = _ctx(request)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "test_done":
            setup.mark_step(practice, "test_booking")
        elif action == "publish":
            if m.role != Role.OWNER:
                raise PermissionDenied
            try:
                host = setup.publish(practice)
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
            else:
                messages.success(request, f"Published. Your booking page is https://{host.hostname}/")
        elif action in {"pause", "resume"}:
            practice.bookings_paused = action == "pause"
            practice.save(update_fields=["bookings_paused"])
            record("practice.bookings_paused" if action == "pause" else "practice.bookings_resumed")
        return redirect("setup-publish")
    live_host = practice.hosts.filter(verified_at__isnull=False).first()
    return render(
        request,
        "setup/publish.html",
        {"blockers": setup.publish_blockers(practice), "host": live_host, "practice_obj": practice},
    )


def booking_qr(request: HttpRequest) -> HttpResponse:
    _, practice = _ctx(request)
    import segno

    found = practice.hosts.filter(verified_at__isnull=False).first()
    if found is None:
        raise PermissionDenied
    host = found
    buf = io.BytesIO()
    segno.make(f"https://{host.hostname}/", error="m").save(buf, kind="svg", scale=8, border=2)
    response = HttpResponse(buf.getvalue(), content_type="image/svg+xml")
    response["Content-Disposition"] = 'attachment; filename="booking-qr.svg"'
    return response


@require_POST
def rooms_add(request: HttpRequest) -> HttpResponse:
    _ctx(request)
    name = request.POST.get("name", "").strip()[:60]
    if name:
        Room.objects.get_or_create(name=name)
    return redirect("setup-hours")
