"""Consultation workspace, signing, documents, results and the public verification page."""

from __future__ import annotations

import json
from typing import Any

from django import forms
from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from audit.services import record
from clinical import services
from clinical.models import (
    Allergy,
    ClinicalDocument,
    ClinicalHistory,
    ClinicalNote,
    Condition,
    Diagnosis,
    Encounter,
    ICD10Code,
    ICD10Release,
    Immunisation,
    Medication,
    Result,
    StoredFile,
    SuspiciousReport,
    VerificationRecord,
)
from clinical.seal import SealError
from core.access import member_with
from core.files import get_store, new_path, sha256
from core.middleware import client_ip
from patients.models import Patient
from staff.models import Membership
from staff.permissions import Cap, Role

RESULT_TYPES = {"application/pdf", "image/png", "image/jpeg"}
RESULT_MAX = 10 * 1024 * 1024


def clinical_summary(patient: Patient, m: Membership) -> dict[str, Any]:
    encounters = Encounter.objects.filter(patient=patient).select_related("practitioner")[:20]
    return {
        "alerts": list(Allergy.objects.filter(patient=patient, is_active=True)),
        "encounters": encounters,
        "documents": ClinicalDocument.objects.filter(patient=patient)[:20],
    }


def _step_up(request: HttpRequest) -> HttpResponse:
    messages.info(request, "Confirm it's you with your passkey or authenticator app, then sign again.")
    return redirect(f"{reverse('mfa_reauthenticate')}?next={request.get_full_path()}")


def inbox(request: HttpRequest) -> HttpResponse:
    m = member_with(request, Cap.CLINICAL_NOTES, action="clinical.inbox")
    return render(
        request,
        "clinical/inbox.html",
        {
            "drafts": ClinicalNote.objects.filter(author=m, status=ClinicalNote.Status.DRAFT).select_related(
                "encounter__patient"
            ),
            "results": Result.objects.filter(reviewed_at__isnull=True).select_related("patient"),
            "doc_drafts": ClinicalDocument.objects.filter(
                status=ClinicalDocument.Status.DRAFT, practitioner__membership=m
            ).select_related("patient"),
        },
    )


@require_POST
def encounter_start(request: HttpRequest, patient_id: str) -> HttpResponse:
    m = member_with(request, Cap.CLINICAL_NOTES, action="encounter.start")
    profile = getattr(m, "practitioner", None)
    if profile is None:
        raise PermissionDenied
    patient = get_object_or_404(Patient, public_id=patient_id)
    from bookings.models import Appointment

    appt = Appointment.objects.filter(
        patient=patient,
        practitioner=profile,
        status__in=["arrived", "in_consultation", "confirmed"],
        starts_at__date=timezone.localdate(),
        encounter__isnull=True,
    ).first()
    with transaction.atomic():
        mode = request.POST.get("mode") or (
            appt.visit_type if appt and appt.visit_type in Encounter.Mode.values else "in_person"
        )
        enc = Encounter.objects.create(patient=patient, practitioner=profile, appointment=appt, mode=mode)
        ClinicalNote.objects.create(encounter=enc, author=m, is_psychology="psych" in profile.profession.lower())
        record("encounter.started", target_type="encounter", target_id=enc.public_id, patient_ref=patient.public_id)
    return redirect("encounter", public_id=enc.public_id)


def _encounter_for(request: HttpRequest, public_id: str) -> tuple[Membership, Encounter, ClinicalNote]:
    m = member_with(request, Cap.CLINICAL_NOTES, action="encounter.viewed")
    enc = get_object_or_404(Encounter.objects.select_related("patient", "practitioner"), public_id=public_id)
    note = enc.note
    if not services.can_read_note(m, note):
        record("note.viewed", result="denied", target_type="note", target_id=note.public_id, role=m.role)
        raise PermissionDenied
    return m, enc, note


def encounter(request: HttpRequest, public_id: str) -> HttpResponse:
    m, enc, note = _encounter_for(request, public_id)
    record("note.viewed", target_type="note", target_id=note.public_id, patient_ref=enc.patient.public_id, role=m.role)
    p = enc.patient
    vitals = list(p.vitals.all()[:10])
    release = ICD10Release.objects.filter(is_active=True).first()
    return render(
        request,
        "clinical/encounter.html",
        {
            "enc": enc,
            "note": note,
            "p": p,
            "editable": note.status == ClinicalNote.Status.DRAFT and note.author_id == m.pk,
            "allergies": Allergy.objects.filter(patient=p, is_active=True),
            "conditions": Condition.objects.filter(patient=p, is_active=True),
            "medications": Medication.objects.filter(patient=p, is_active=True),
            "immunisations": Immunisation.objects.filter(patient=p),
            "history": ClinicalHistory.objects.filter(patient=p).first(),
            "vitals": vitals,
            "addenda": note.addenda.select_related("author__user"),
            "diagnoses": enc.diagnoses.all(),
            "documents": enc.documents.all(),
            "past": Encounter.objects.filter(patient=p).exclude(pk=enc.pk)[:10],
            "kinds": ClinicalDocument.Kind.choices,
            "icd_release": release,
            "results": Result.objects.filter(patient=p)[:10],
        },
    )


@require_POST
def note_autosave(request: HttpRequest, public_id: str) -> JsonResponse:
    m, _enc, note = _encounter_for(request, public_id)
    try:
        expected = int(request.POST.get("version", "0"))
        saved = services.save_draft(
            note, m, {f: request.POST[f] for f in ClinicalNote.TEXT_FIELDS if f in request.POST}, expected
        )
    except ValidationError as exc:
        return JsonResponse({"ok": False, "error": " ".join(exc.messages)}, status=409)
    except ValueError:
        return JsonResponse({"ok": False, "error": "Bad request"}, status=400)
    return JsonResponse(
        {"ok": True, "version": saved.version, "saved_at": timezone.localtime(saved.saved_at).strftime("%H:%M:%S")}
    )


@require_http_methods(["GET", "POST"])
def note_sign(request: HttpRequest, public_id: str) -> HttpResponse:
    """Shows exactly what will be signed, with the patient's name and date of birth, before the fresh check."""
    m, enc, note = _encounter_for(request, public_id)
    if request.method == "POST":
        try:
            services.sign_note(request, note, m)
        except services.StepUpNeeded:
            return _step_up(request)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, "Note signed and locked.")
        return redirect("encounter", public_id=enc.public_id)
    return render(request, "clinical/sign_preview.html", {"enc": enc, "note": note, "p": enc.patient})


@require_http_methods(["GET", "POST"])
def batch_sign(request: HttpRequest) -> HttpResponse:
    m = member_with(request, Cap.CLINICAL_SIGN, action="note.batch_sign")
    drafts = list(
        ClinicalNote.objects.filter(author=m, status=ClinicalNote.Status.DRAFT).select_related("encounter__patient")[
            : services.BATCH_LIMIT
        ]
    )
    if request.method == "POST":
        chosen = [n for n in drafts if str(n.public_id) in request.POST.getlist("notes")]
        try:
            count = services.batch_sign_notes(request, chosen, m)
        except services.StepUpNeeded:
            return _step_up(request)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, f"{count} notes signed.")
        return redirect("clinical-inbox")
    return render(request, "clinical/batch_sign.html", {"drafts": drafts})


@require_POST
def addendum(request: HttpRequest, public_id: str) -> HttpResponse:
    m, enc, note = _encounter_for(request, public_id)
    try:
        services.add_addendum(request, note, m, request.POST.get("text", ""), request.POST.get("reason", ""))
    except services.StepUpNeeded:
        return _step_up(request)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    return redirect("encounter", public_id=enc.public_id)


class VitalsForm(forms.Form):
    bp_systolic = forms.IntegerField(required=False, min_value=40, max_value=300)
    bp_diastolic = forms.IntegerField(required=False, min_value=20, max_value=200)
    pulse = forms.IntegerField(required=False, min_value=20, max_value=250)
    temperature = forms.DecimalField(required=False, min_value=30, max_value=45, decimal_places=1)
    respiratory_rate = forms.IntegerField(required=False, min_value=4, max_value=80)
    spo2 = forms.IntegerField(required=False, min_value=50, max_value=100)
    weight_kg = forms.DecimalField(required=False, min_value=0.5, max_value=400, decimal_places=1)
    height_cm = forms.DecimalField(required=False, min_value=30, max_value=250, decimal_places=1)
    glucose = forms.DecimalField(required=False, min_value=0.5, max_value=60, decimal_places=1)


@require_POST
def record_clinical(request: HttpRequest, public_id: str) -> HttpResponse:
    """Vitals (nurses too), allergies, conditions, medicines, immunisations, history and diagnoses."""
    kind = request.POST.get("kind", "")
    if kind == "vitals":
        m = member_with(request, Cap.VITALS, action="vitals.recorded")
        enc = get_object_or_404(Encounter, public_id=public_id)
    else:
        m, enc, _ = _encounter_for(request, public_id)
    p = enc.patient
    post = request.POST
    if kind == "vitals":
        form = VitalsForm(post)
        if form.is_valid() and any(v is not None for v in form.cleaned_data.values()):
            from clinical.models import VitalSet

            v = VitalSet.objects.create(patient=p, encounter=enc, taken_by=m, **form.cleaned_data)
            for flag in v.flags():
                messages.warning(request, flag)
        else:
            messages.error(request, "Check the vital signs entered.")
    elif kind == "allergy" and post.get("substance"):
        Allergy.objects.create(
            patient=p,
            substance=post["substance"][:120],
            reaction=post.get("reaction", "")[:200],
            severity=post.get("severity", "")[:20],
        )
    elif kind == "condition" and post.get("name"):
        Condition.objects.create(
            patient=p,
            name=post["name"][:300],
            icd10=post.get("icd10", "")[:10],
            is_critical_alert=post.get("critical") == "on",
        )
    elif kind == "medication" and post.get("name"):
        Medication.objects.create(
            patient=p,
            name=post["name"][:150],
            strength=post.get("strength", "")[:60],
            directions=post.get("directions", "")[:200],
        )
    elif kind == "immunisation" and post.get("vaccine") and post.get("given_on"):
        Immunisation.objects.create(
            patient=p, vaccine=post["vaccine"][:120], given_on=post["given_on"], batch=post.get("batch", "")[:40]
        )
    elif kind == "history":
        h, _ = ClinicalHistory.objects.get_or_create(patient=p)
        h.procedures, h.family_history, h.social_history = (
            post.get("procedures", ""),
            post.get("family_history", ""),
            post.get("social_history", ""),
        )
        h.save()
    elif kind == "diagnosis":
        release = ICD10Release.objects.filter(is_active=True).first()
        code = (
            ICD10Code.objects.filter(release=release, code__iexact=post.get("code", "").strip()).first()
            if release
            else None
        )
        if code is None:
            messages.error(request, "Choose a code from the active ICD-10 list.")
        elif post.get("primary") == "on" and not code.valid_primary:
            messages.error(request, f"{code.code} can't be used as a primary code.")
        else:
            if post.get("primary") == "on":
                enc.diagnoses.update(is_primary=False)
            Diagnosis.objects.create(
                encounter=enc,
                code=code.code,
                description=code.description,
                is_primary=post.get("primary") == "on",
                release_version=release.version if release else "",
            )
    elif kind == "remote":
        enc.remote_suitability = post.get("remote_suitability", "")[:2000]
        enc.identity_confirmed = post.get("identity_confirmed") == "on"
        enc.location_confirmed = post.get("location_confirmed", "")[:200]
        enc.save()
    elif kind == "mode":
        if not post.get("reason"):
            messages.error(request, "Give a reason for changing the visit type.")
        else:
            enc.mode, enc.mode_change_reason = post.get("mode", enc.mode), post["reason"][:300]
            enc.save()
    else:
        messages.error(request, "Nothing was saved.")
        return redirect("encounter", public_id=enc.public_id)
    record(
        f"clinical.{kind}_recorded",
        target_type="encounter",
        target_id=enc.public_id,
        patient_ref=p.public_id,
        role=m.role,
    )
    return redirect("encounter", public_id=enc.public_id)


def icd_search(request: HttpRequest) -> JsonResponse:
    member_with(request, Cap.CLINICAL_NOTES, action="icd.search")
    q = request.GET.get("q", "").strip()
    release = ICD10Release.objects.filter(is_active=True).first()
    if not q or release is None:
        return JsonResponse({"results": [], "release": release.version if release else None})
    from django.db.models import Q

    codes = ICD10Code.objects.filter(release=release, valid_clinical=True).filter(
        Q(code__istartswith=q) | Q(description__icontains=q)
    )[:20]
    return JsonResponse(
        {
            "release": release.version,
            "results": [{"code": c.code, "description": c.description, "primary": c.valid_primary} for c in codes],
        }
    )


@require_POST
def result_upload(request: HttpRequest, public_id: str) -> HttpResponse:
    m, enc, _ = _encounter_for(request, public_id)
    f = request.FILES.get("file")
    if f is None or (f.content_type or "") not in RESULT_TYPES or (f.size or 0) > RESULT_MAX:
        messages.error(request, "Upload a PDF, PNG or JPEG under 10 MB.")
        return redirect("encounter", public_id=enc.public_id)
    data = f.read()
    magic = {b"%PDF": "application/pdf", b"\x89PNG": "image/png", b"\xff\xd8\xff": "image/jpeg"}
    if not any(data.startswith(k) and v == f.content_type for k, v in magic.items()):
        messages.error(request, "The file isn't the type it claims to be.")
        return redirect("encounter", public_id=enc.public_id)
    path = new_path(enc.practice_id, "")
    get_store("uploads").put(path, data)
    stored = StoredFile.objects.create(
        name=(f.name or "result")[:200],
        content_type=f.content_type or "",
        size=len(data),
        sha256=sha256(data),
        storage_path=path,
    )
    r = Result.objects.create(
        patient=enc.patient, encounter=enc, title=request.POST.get("title", "Result")[:150], file=stored
    )
    record(
        "result.uploaded", target_type="result", target_id=r.public_id, patient_ref=enc.patient.public_id, role=m.role
    )
    return redirect("encounter", public_id=enc.public_id)


@require_POST
def result_review(request: HttpRequest, public_id: str) -> HttpResponse:
    m = member_with(request, Cap.CLINICAL_NOTES, action="result.reviewed")
    r = get_object_or_404(Result, public_id=public_id, reviewed_at__isnull=True)
    r.reviewed_at, r.reviewed_by, r.review_comment = timezone.now(), m, request.POST.get("comment", "")[:2000]
    r.save()
    record("result.reviewed", target_type="result", target_id=r.public_id, patient_ref=r.patient.public_id)
    return redirect(request.POST.get("next") or "clinical-inbox")


def result_file(request: HttpRequest, public_id: str) -> HttpResponse:
    member_with(request, Cap.CLINICAL_NOTES, action="result.viewed")
    r = get_object_or_404(Result, public_id=public_id)
    if r.file is None:
        raise Http404
    record("result.viewed", target_type="result", target_id=r.public_id, patient_ref=r.patient.public_id)
    data = get_store("uploads").get(r.file.storage_path)
    resp = HttpResponse(data, content_type=r.file.content_type)
    resp["Content-Disposition"] = 'inline; filename="result"'
    resp["Content-Security-Policy"] = "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'"
    return resp


# ---------- Documents ----------


def _parse_doc_form(kind: str, post: Any) -> dict[str, Any]:
    if kind == ClinicalDocument.Kind.PRESCRIPTION:
        items = []
        for i in range(5):
            item = {
                f: post.get(f"{f}_{i}", "").strip()
                for f in (
                    "medicine",
                    "dosage_form",
                    "strength",
                    "quantity",
                    "quantity_words",
                    "repeats",
                    "directions",
                    "schedule",
                )
            }
            if item["medicine"]:
                items.append(item)
        return {"items": items}
    by_kind: dict[str, list[str]] = {
        ClinicalDocument.Kind.SICK_NOTE: ["examined_at", "unfit_from", "unfit_to", "basis", "diagnosis", "remarks"],
        ClinicalDocument.Kind.REFERRAL: ["recipient", "reason", "history", "medicines", "allergies", "urgency"],
        ClinicalDocument.Kind.LAB_REQUEST: ["recipient", "tests", "clinical_information", "icd10"],
        ClinicalDocument.Kind.VISIT_SUMMARY: ["plan", "medicines", "warning_signs", "follow_up"],
        ClinicalDocument.Kind.CONSENT_FORM: [
            "title",
            "version",
            "signatory",
            "relationship",
            "witness",
            "method",
            "body",
        ],
        ClinicalDocument.Kind.LETTER: ["recipient", "purpose", "body"],
    }
    return {f: post.get(f, "").strip()[:4000] for f in by_kind[kind]}


@require_http_methods(["GET", "POST"])
def document_new(request: HttpRequest, public_id: str) -> HttpResponse:
    m, enc, _ = _encounter_for(request, public_id)
    kind = request.GET.get("kind") or request.POST.get("kind", "")
    if kind not in ClinicalDocument.Kind.values:
        raise Http404
    if request.method == "POST":
        content = _parse_doc_form(kind, request.POST)
        try:
            services.validate_content(kind, content)
            doc = services.create_document(
                m, enc, kind, content, diagnosis_consent=request.POST.get("diagnosis_consent") == "on"
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            return redirect("document", public_id=doc.public_id)
    return render(
        request,
        "clinical/document_form.html",
        {
            "enc": enc,
            "p": enc.patient,
            "kind": kind,
            "kind_label": ClinicalDocument.Kind(kind).label,
            "rows": range(5),
            "post": request.POST,
        },
    )


def _doc_for(request: HttpRequest, public_id: str) -> tuple[Membership, ClinicalDocument]:
    m = member_with(request, Cap.CLINICAL_NOTES, action="document.opened")
    doc = get_object_or_404(ClinicalDocument.objects.select_related("patient", "practitioner"), public_id=public_id)
    if doc.encounter and not services.can_read_note(m, doc.encounter.note):
        record("document.viewed", result="denied", target_type="document", target_id=doc.public_id, role=m.role)
        raise PermissionDenied
    return m, doc


def document(request: HttpRequest, public_id: str) -> HttpResponse:
    m, doc = _doc_for(request, public_id)
    record(
        "document.previewed",
        target_type="document",
        target_id=doc.public_id,
        patient_ref=doc.patient.public_id,
        document_version=doc.version,
    )
    return render(
        request,
        "clinical/document.html",
        {
            "doc": doc,
            "c": (c := json.loads(doc.content)),
            "p": doc.patient,
            "alerts": services.safety_alerts(doc),
            "fields": [(k, v) for k, v in c.items() if k != "items"],
            "rx_items": c.get("items", []),
            "can_issue": doc.status == "draft"
            and getattr(m, "practitioner", None) is not None
            and doc.practitioner_id == m.practitioner.pk,
        },
    )


@require_POST
def document_issue(request: HttpRequest, public_id: str) -> HttpResponse:
    m, doc = _doc_for(request, public_id)
    try:
        services.issue(request, doc, m)
        if doc.replaces_id:
            services.on_issued_replacement(ClinicalDocument.objects.get(pk=doc.pk))
    except services.StepUpNeeded:
        return _step_up(request)
    except (ValidationError, SealError) as exc:
        messages.error(
            request,
            "Not issued, it is still a draft: "
            + (" ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)),
        )
    else:
        messages.success(request, "Issued, sealed and locked.")
    return redirect("document", public_id=doc.public_id)


def document_pdf(request: HttpRequest, public_id: str) -> HttpResponse:
    _m, doc = _doc_for(request, public_id)
    try:
        data = services.read_pdf(
            doc, action="document.downloaded" if request.GET.get("download") else "document.viewed"
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("document", public_id=doc.public_id)
    resp = HttpResponse(data, content_type="application/pdf")
    resp["Content-Disposition"] = (
        f'{"attachment" if request.GET.get("download") else "inline"}; filename="{doc.kind}-v{doc.version}.pdf"'
    )
    resp["Cache-Control"] = "no-store"
    return resp


@require_POST
def document_cancel(request: HttpRequest, public_id: str) -> HttpResponse:
    m, doc = _doc_for(request, public_id)
    try:
        done = services.cancel(doc, m, request.POST.get("reason", ""))
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(
            request,
            "Cancelled. The verification page shows this now."
            if done
            else "Approval recorded. A second person must also approve.",
        )
    return redirect("document", public_id=doc.public_id)


@require_POST
def document_replace(request: HttpRequest, public_id: str) -> HttpResponse:
    m, doc = _doc_for(request, public_id)
    try:
        new = services.replace(doc, m, json.loads(doc.content), request.POST.get("reason", "Correction"))
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("document", public_id=doc.public_id)
    messages.info(
        request, "A new draft version was created. Edit and issue it; the old one will then show as replaced."
    )
    return redirect("document", public_id=new.public_id)


# ---------- Public verification (no sign-in) ----------


def _verify_rate_ok(request: HttpRequest) -> bool:
    key = f"pd:verify:{client_ip(request)}"
    n = cache.get(key, 0)
    if n >= 30:
        return False
    cache.set(key, n + 1, 3600)
    return True


def _public(response: HttpResponse) -> HttpResponse:
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Cache-Control"] = "no-store"
    return response


@never_cache
@require_http_methods(["GET", "POST"])
def verify(request: HttpRequest, code: str = "") -> HttpResponse:
    if not _verify_rate_ok(request):
        return _public(
            render(request, "clinical/verify.html", {"result": "Cannot confirm", "limited": True}, status=429)
        )
    code = (code or request.POST.get("code", "") or request.GET.get("code", "")).strip()
    result, rec = ("", None)
    if code:
        upload = request.FILES.get("pdf")
        if upload is not None:
            if (upload.size or 0) > 10 * 1024 * 1024:
                result = "Cannot confirm"
            else:
                data = upload.read()  # in memory only; never stored
                result, rec = services.verify_upload(code, data)
                del data
        else:
            result, rec = services.verify_code(code)
        from core.context import Actor, platform_audit_context, tenant_context

        ctx = (
            tenant_context(rec.practice_id, actor=Actor(kind="anonymous", label="verification", ip=client_ip(request)))
            if rec
            else platform_audit_context()
        )
        with ctx:
            record(
                "document.verified",
                target_type="verification",
                target_id=str(rec.document_public_id) if rec else "",
                details={"result": result, "upload": upload is not None},
            )
    return _public(render(request, "clinical/verify.html", {"code": code, "result": result, "rec": rec}))


@require_POST
def verify_report(request: HttpRequest, code: str) -> HttpResponse:
    if not _verify_rate_ok(request):
        raise PermissionDenied
    _, rec = services.verify_code(code)
    if rec is None:
        raise Http404
    from core.context import Actor, tenant_context
    from notifications.services import queue_email

    with tenant_context(rec.practice_id, actor=Actor(kind="anonymous", label="pharmacy report", ip=client_ip(request))):
        doc = ClinicalDocument.objects.get(public_id=rec.document_public_id)
        SuspiciousReport.objects.create(
            document=doc,
            reporter=request.POST.get("name", "")[:150],
            contact=request.POST.get("contact", "")[:150],
            details=request.POST.get("details", "")[:1000],
        )
        record("document.reported_suspicious", target_type="document", target_id=doc.public_id)
        recipients = {doc.practitioner.membership.user.email}
        recipients |= {
            mm.user.email for mm in Membership.objects.filter(role=Role.OWNER, status="active").select_related("user")
        }
        for to in recipients:
            queue_email(
                to=to,
                subject="A document was reported as suspicious",
                text="Someone verifying a document issued by your practice reported a concern. "
                "Sign in to PracticeDesk to review it.",
                practice_id=rec.practice_id,
            )
    return _public(render(request, "clinical/verify.html", {"code": code, "result": "", "reported": True}))


def verification_status(code: str) -> VerificationRecord | None:
    return services.verify_code(code)[1]
