"""Patient portal on the booking address.

Sign in with a one-time code; see visits, documents, invoices, details, results and consents.
"""

from __future__ import annotations

import time
from datetime import timedelta

from django import forms
from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from audit.services import record
from bookings.models import Appointment
from bookings.public_views import _base_ctx, _practice, booking_public
from clinical.models import ClinicalDocument, Result, StoredFile
from clinical.services import read_pdf
from core.files import get_store, new_path, sha256
from core.middleware import client_ip
from patients.models import ConsentRecord, Patient, Relationship
from portal import services
from portal.models import DocumentShare

SESSION_SECONDS = 30 * 60


def _rate_ok(request: HttpRequest, bucket: str, limit: int) -> bool:
    key = f"pd:portal:{bucket}:{client_ip(request)}"
    n = cache.get(key, 0)
    if n >= limit:
        return False
    cache.set(key, n + 1, 3600)
    return True


def _who(request: HttpRequest) -> tuple[Patient, Relationship | None] | None:
    data = request.session.get("pd_portal")
    if (
        not data
        or data.get("practice") != getattr(request, "booking_practice_id", None)
        or time.time() - data.get("at", 0) > SESSION_SECONDS
    ):
        request.session.pop("pd_portal", None)
        return None
    patient = Patient.objects.filter(pk=data["patient"]).first()
    rel = Relationship.objects.filter(pk=data["relationship"]).first() if data.get("relationship") else None
    if patient is None:
        return None
    data["at"] = time.time()
    request.session["pd_portal"] = data
    return patient, rel


class SignInForm(forms.Form):
    email = forms.EmailField()
    date_of_birth = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}), label="Patient's date of birth")


@booking_public
@never_cache
@require_http_methods(["GET", "POST"])
def sign_in(request: HttpRequest) -> HttpResponse:
    practice = _practice(request)
    form = SignInForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if _rate_ok(request, "code", 10):
            services.request_code(form.cleaned_data["email"], form.cleaned_data["date_of_birth"])
        request.session["pd_portal_email"] = form.cleaned_data["email"].lower()
        return redirect("/portal/code/")
    return render(
        request, "portal/sign_in.html", {**_base_ctx(practice), "form": form, "next": request.GET.get("next", "")}
    )


@booking_public
@never_cache
@require_http_methods(["GET", "POST"])
def enter_code(request: HttpRequest) -> HttpResponse:
    practice = _practice(request)
    email = request.session.get("pd_portal_email", "")
    error = ""
    if request.method == "POST":
        if not _rate_ok(request, "verify", 20):
            error = "Too many attempts. Please wait and try again."
        else:
            found = services.verify_code(email, request.POST.get("code", ""))
            if found:
                patient, rel = found
                request.session.cycle_key()
                request.session["pd_portal"] = {
                    "patient": patient.pk,
                    "relationship": rel.pk if rel else None,
                    "practice": practice.pk,
                    "at": time.time(),
                }
                nxt = request.session.pop("pd_portal_next", "") or "/portal/home/"
                return redirect(nxt if nxt.startswith("/portal/") else "/portal/home/")
            error = "That code didn't work. Check it, or ask for a new one."
    return render(request, "portal/code.html", {**_base_ctx(practice), "error": error})


@booking_public
@never_cache
def home(request: HttpRequest) -> HttpResponse:
    practice = _practice(request)
    who = _who(request)
    if who is None:
        return redirect("/portal/")
    patient, rel = who
    people = services.portal_patients(patient, rel)
    from billing.models import Invoice

    data = []
    for p in people:
        data.append(
            {
                "p": p,
                "visits": Appointment.objects.filter(patient=p, starts_at__gte=timezone.now() - timedelta(days=1))
                .exclude(status__in=["declined", "expired", "cancelled_patient", "cancelled_practice"])
                .select_related("service", "practitioner"),
                "documents": ClinicalDocument.objects.filter(patient=p, released_to_patient=True, status="issued"),
                "invoices": Invoice.objects.filter(patient=p, kind="invoice").exclude(status="draft")[:20],
                "consents": ConsentRecord.objects.filter(patient=p, withdrawn_at__isnull=True),
            }
        )
    record("portal.viewed", patient_ref=patient.public_id)
    return render(request, "portal/home.html", {**_base_ctx(practice), "data": data, "me": patient, "rel": rel})


class DetailsForm(forms.ModelForm):  # type: ignore[type-arg]
    class Meta:
        model = Patient
        fields = ["mobile", "email", "address", "language", "access_needs", "emergency_contact"]
        widgets = {"address": forms.Textarea(attrs={"rows": 2}), "emergency_contact": forms.TextInput()}


@booking_public
@require_http_methods(["GET", "POST"])
def details(request: HttpRequest) -> HttpResponse:
    practice = _practice(request)
    who = _who(request)
    if who is None or who[1] is not None:
        return redirect("/portal/")
    patient = who[0]
    form = DetailsForm(request.POST or None, instance=patient)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        if {"mobile", "email"} & set(form.changed_data):
            obj.contact_changed_at, obj.contact_verified_at = timezone.now(), None
        obj.save()
        record("patient.self_updated", patient_ref=patient.public_id, details={"fields": form.changed_data})
        messages.success(
            request,
            "Saved. If you changed your phone or email, the practice will confirm it's you before sending documents.",
        )
        return redirect("/portal/home/")
    return render(request, "portal/details.html", {**_base_ctx(practice), "form": form})


@booking_public
@require_POST
def upload_result(request: HttpRequest) -> HttpResponse:
    _practice(request)
    who = _who(request)
    if who is None:
        return redirect("/portal/")
    f = request.FILES.get("file")
    magic = {b"%PDF": "application/pdf", b"\x89PNG": "image/png", b"\xff\xd8\xff": "image/jpeg"}
    data = f.read() if f and (f.size or 0) <= 10 * 1024 * 1024 else b""
    kind = next((v for k, v in magic.items() if data.startswith(k)), None)
    if not data or kind is None:
        messages.error(request, "Upload a PDF, PNG or JPEG under 10 MB.")
        return redirect("/portal/home/")
    patient = who[0]
    path = new_path(patient.practice_id, "")
    get_store("uploads").put(path, data)
    stored = StoredFile.objects.create(
        name=((f.name if f else None) or "upload")[:200],
        content_type=kind,
        size=len(data),
        sha256=sha256(data),
        storage_path=path,
    )
    Result.objects.create(
        patient=patient,
        title=request.POST.get("title", "Uploaded by patient")[:150],
        file=stored,
        uploaded_by_patient=True,
    )
    record("result.uploaded_by_patient", patient_ref=patient.public_id)
    messages.success(request, "Uploaded. Your practitioner will review it.")
    return redirect("/portal/home/")


@booking_public
@require_POST
def withdraw_consent(request: HttpRequest, public_id: str) -> HttpResponse:
    _practice(request)
    who = _who(request)
    if who is None:
        return redirect("/portal/")
    allowed = [p.pk for p in services.portal_patients(*who)]
    c = get_object_or_404(ConsentRecord, public_id=public_id, patient_id__in=allowed, withdrawn_at__isnull=True)
    c.withdrawn_at, c.withdrawn_reason = timezone.now(), "Withdrawn by patient in portal"
    c.save(update_fields=["withdrawn_at", "withdrawn_reason"])
    record("consent.withdrawn", target_type="consent", target_id=c.public_id, patient_ref=c.patient.public_id)
    return redirect("/portal/home/")


@booking_public
@never_cache
@require_http_methods(["GET", "POST"])
def shared_document(request: HttpRequest, token: str) -> HttpResponse:
    """The link from the notice. It never opens the file by itself."""
    practice = _practice(request)
    try:
        s = services.share_for(token)
    except PermissionDenied:
        record("document.share_open", result="denied")
        return render(request, "portal/link_invalid.html", _base_ctx(practice), status=404)
    if s.recipient_type == DocumentShare.Recipient.PATIENT:
        who = _who(request)
        if who is None or s.patient_id not in [p.pk for p in services.portal_patients(*who)]:
            request.session["pd_portal_next"] = request.path
            return redirect("/portal/")
        viewer_id = s.patient_id
    else:
        if request.method != "POST":
            return render(request, "portal/access_code.html", {**_base_ctx(practice), "share": s})
        if s.attempts >= 5 or not _rate_ok(request, "share", 20):
            raise PermissionDenied
        if services._h(request.POST.get("code", "").strip()) != s.access_code_hash:
            s.attempts += 1
            s.save(update_fields=["attempts"])
            record("document.share_open", result="denied", target_type="document", target_id=s.document.public_id)
            return render(
                request, "portal/access_code.html", {**_base_ctx(practice), "share": s, "error": True}, status=403
            )
        viewer_id = s.patient_id
    if s.opened_at is None:
        s.opened_at, s.status = timezone.now(), DocumentShare.Status.OPENED
        s.save(update_fields=["opened_at", "status"])
    record(
        "document.share_opened", target_type="document", target_id=s.document.public_id, patient_ref=s.patient.public_id
    )
    link = services.file_link(s, viewer_id)
    request.session["pd_file_viewer"] = viewer_id
    return render(
        request, "portal/document.html", {**_base_ctx(practice), "share": s, "file_url": f"/portal/file/{link}"}
    )


@booking_public
@never_cache
def file_download(request: HttpRequest, signed: str) -> HttpResponse:
    _practice(request)
    viewer = request.session.get("pd_file_viewer")
    if viewer is None:
        raise PermissionDenied
    s = services.open_file_link(signed, viewer)
    data = read_pdf(s.document, action="document.downloaded_by_recipient")
    s.downloaded_at, s.status = timezone.now(), DocumentShare.Status.DOWNLOADED
    s.save(update_fields=["downloaded_at", "status"])
    resp = HttpResponse(data, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="{s.document.kind}.pdf"'
    resp["Cache-Control"] = "no-store"
    return resp


@booking_public
@require_POST
def pay_invoice(request: HttpRequest, public_id: str) -> HttpResponse:
    practice = _practice(request)
    who = _who(request)
    if who is None:
        return redirect("/portal/")
    from billing import services as billing
    from billing.models import Invoice

    inv = get_object_or_404(Invoice, public_id=public_id, patient_id__in=[p.pk for p in services.portal_patients(*who)])
    try:
        url = billing.start_online_payment(
            inv, email=who[0].email or practice.email, return_url=f"{services.booking_host(practice)}/portal/home/"
        )
    except billing.GatewayError as exc:
        messages.error(request, str(exc))
        return redirect("/portal/home/")
    return redirect(url)


@booking_public
def sign_out(request: HttpRequest) -> HttpResponse:
    request.session.pop("pd_portal", None)
    return redirect("/")


def staff_share(request: HttpRequest, public_id: str) -> HttpResponse:
    """Staff screen: shows patient name, DOB, file number, recipient and document together before sending."""
    from core.access import member_with
    from staff.permissions import Cap

    m = member_with(request, Cap.CLINICAL_NOTES, action="document.share")
    doc = get_object_or_404(ClinicalDocument.objects.select_related("patient"), public_id=public_id)
    if request.method == "POST":
        action = request.POST.get("action", "send")
        try:
            if action == "stop":
                services.stop(
                    get_object_or_404(DocumentShare, public_id=request.POST.get("share")),
                    m,
                    request.POST.get("reason", "Sent in error"),
                )
                messages.success(
                    request, "Access stopped and an incident opened. A completed download cannot be recalled."
                )
            elif action == "release":
                doc.released_to_patient = True
                doc.save(update_fields=["released_to_patient"])
                record(
                    "document.released_to_portal",
                    target_type="document",
                    target_id=doc.public_id,
                    patient_ref=doc.patient.public_id,
                )
            else:
                consent = ConsentRecord.objects.filter(
                    public_id=request.POST.get("consent") or None, patient=doc.patient
                ).first()
                _s, _t, code = services.share(
                    doc,
                    m,
                    recipient_type=request.POST.get("recipient_type", "patient"),
                    recipient_name=request.POST.get("recipient_name", ""),
                    recipient_email=request.POST.get("recipient_email", ""),
                    consent=consent,
                    staff_confirmed=request.POST.get("confirmed") == "on",
                )
                messages.success(
                    request, "Notice sent." + (f" Give the recipient this access code by phone: {code}" if code else "")
                )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("document-share", public_id=doc.public_id)
    return render(
        request,
        "portal/staff_share.html",
        {
            "doc": doc,
            "p": doc.patient,
            "shares": doc.shares.all(),
            "consents": ConsentRecord.objects.filter(patient=doc.patient, withdrawn_at__isnull=True),
            "recipients": DocumentShare.Recipient.choices,
        },
    )
