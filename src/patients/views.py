"""Patient search, files, details, family links, consents and duplicate merging."""

from __future__ import annotations

from typing import Any

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from audit.services import record
from core.access import member_with
from patients import services
from patients.models import ConsentRecord, Patient, Relationship
from staff.permissions import Cap, Role
from staff.services import can


class PatientForm(forms.ModelForm):  # type: ignore[type-arg]
    class Meta:
        model = Patient
        fields = [
            "first_names",
            "surname",
            "date_of_birth",
            "sex",
            "gender",
            "id_number",
            "passport_number",
            "mobile",
            "email",
            "address",
            "language",
            "access_needs",
            "emergency_contact",
            "legacy_file_number",
            "marketing_opt_in",
        ]
        widgets = {
            "date_of_birth": forms.DateInput(attrs={"type": "date"}),
            "address": forms.Textarea(attrs={"rows": 2}),
            "emergency_contact": forms.TextInput(),
            "id_number": forms.TextInput(),
            "passport_number": forms.TextInput(),
        }
        labels = {"id_number": "SA ID number", "marketing_opt_in": "Agreed to marketing messages"}

    def clean(self) -> dict[str, Any]:
        d = super().clean() or {}
        idn = (d.get("id_number") or "").replace(" ", "")
        if idn:
            try:
                dob = services.validate_sa_id(idn)
            except ValidationError as exc:
                self.add_error("id_number", exc)
            else:
                if d.get("date_of_birth") and dob != d["date_of_birth"]:
                    self.add_error("id_number", "The ID number's date of birth doesn't match.")
        return d


def patient_list(request: HttpRequest) -> HttpResponse:
    member_with(request, Cap.PATIENT_CONTACT, action="patient.search")
    term = request.GET.get("q", "").strip()
    results = list(services.search(term)[:50]) if term else []
    if term:
        record("patient.searched", details={"results": len(results)})
    return render(request, "patients/list.html", {"q": term, "results": results})


@require_http_methods(["GET", "POST"])
def patient_new(request: HttpRequest) -> HttpResponse:
    m = member_with(request, Cap.PATIENT_CONTACT, action="patient.create")
    form = PatientForm(request.POST or None)
    duplicates: list[Patient] = []
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        duplicates = list(
            services.possible_duplicates(
                d["first_names"], d["surname"], d["date_of_birth"], d.get("id_number", ""), d.get("mobile", "")
            )
        )
        if duplicates and request.POST.get("create_anyway") != "yes":
            return render(
                request, "patients/form.html", {"form": form, "duplicates": duplicates, "title": "New patient"}
            )
        with transaction.atomic():
            patient = services.create_patient(**d, created_by=m.user)
        messages.success(request, f"File {patient.file_number} created.")
        return redirect("patient-file", public_id=patient.public_id)
    return render(request, "patients/form.html", {"form": form, "duplicates": duplicates, "title": "New patient"})


def can_see_clinical(membership: Any) -> bool:
    return can(membership, Cap.CLINICAL_NOTES) or can(membership, Cap.VITALS)


def patient_file(request: HttpRequest, public_id: str) -> HttpResponse:
    m = member_with(request, Cap.PATIENT_CONTACT, action="patient.viewed")
    patient = get_object_or_404(Patient, public_id=public_id)
    record(
        "patient.viewed", target_type="patient", target_id=patient.public_id, patient_ref=patient.public_id, role=m.role
    )
    from bookings.models import Appointment
    from operations.models import Task

    ctx: dict[str, Any] = {
        "patient": patient,
        "appointments": Appointment.objects.filter(patient=patient)
        .select_related("service", "practitioner")
        .order_by("-starts_at")[:30],
        "relationships": Relationship.objects.filter(patient=patient).select_related("related_patient"),
        "consents": ConsentRecord.objects.filter(patient=patient).order_by("-given_at"),
        "medical_aids": patient.medical_aids.filter(is_active=True),
        "tasks": Task.objects.filter(patient=patient, done_at__isnull=True),
        "clinical_access": can_see_clinical(m),
        "merged_from": Patient.unscoped.filter(merged_into=patient),
    }
    try:
        from clinical.views import clinical_summary

        if ctx["clinical_access"]:
            ctx.update(clinical_summary(patient, m))
    except ImportError:  # pragma: no cover - clinical app always installed
        pass
    try:
        from billing.models import Invoice

        if can(m, Cap.INVOICES_ALL) or can(m, Cap.PAYMENTS_RECORD) or can(m, Cap.INVOICES_OWN):
            ctx["invoices"] = Invoice.objects.filter(patient=patient).order_by("-issued_at")[:20]
    except ImportError:  # pragma: no cover
        pass
    return render(request, "patients/file.html", ctx)


@require_http_methods(["GET", "POST"])
def patient_edit(request: HttpRequest, public_id: str) -> HttpResponse:
    member_with(request, Cap.PATIENT_CONTACT, action="patient.updated")
    patient = get_object_or_404(Patient, public_id=public_id)
    form = PatientForm(request.POST or None, instance=patient)
    if request.method == "POST" and form.is_valid():
        changed = form.changed_data
        obj = form.save(commit=False)
        services.set_id_number(obj, form.cleaned_data.get("id_number") or "")
        if {"mobile", "email"} & set(changed):
            obj.contact_changed_at = timezone.now()  # documents need a fresh identity check before release
            obj.contact_verified_at = None
        obj.save()
        record(
            "patient.updated",
            target_type="patient",
            target_id=patient.public_id,
            patient_ref=patient.public_id,
            details={"fields": changed},
        )
        messages.success(request, "Details saved.")
        return redirect("patient-file", public_id=patient.public_id)
    return render(
        request, "patients/form.html", {"form": form, "title": f"Edit {patient.full_name}", "patient": patient}
    )


class RelationshipForm(forms.ModelForm):  # type: ignore[type-arg]
    class Meta:
        model = Relationship
        fields = [
            "kind",
            "name",
            "mobile",
            "email",
            "may_book",
            "may_receive_notices",
            "portal_access",
            "confidentiality_block",
        ]


@require_http_methods(["GET", "POST"])
def relationship_add(request: HttpRequest, public_id: str) -> HttpResponse:
    member_with(request, Cap.PATIENT_CONTACT, action="patient.relationship")
    patient = get_object_or_404(Patient, public_id=public_id)
    form = RelationshipForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        rel = form.save(commit=False)
        rel.patient = patient
        rel.save()
        record(
            "patient.relationship_added",
            target_type="patient",
            target_id=patient.public_id,
            patient_ref=patient.public_id,
        )
        return redirect("patient-file", public_id=patient.public_id)
    return render(
        request, "patients/form.html", {"form": form, "title": f"Link a family member or carer to {patient.full_name}"}
    )


@require_POST
def consent_withdraw(request: HttpRequest, public_id: str) -> HttpResponse:
    member_with(request, Cap.PATIENT_CONTACT, action="consent.withdrawn")
    consent = get_object_or_404(ConsentRecord, public_id=public_id, withdrawn_at__isnull=True)
    consent.withdrawn_at = timezone.now()
    consent.withdrawn_reason = request.POST.get("reason", "")[:200]
    consent.save(update_fields=["withdrawn_at", "withdrawn_reason"])
    record(
        "consent.withdrawn", target_type="consent", target_id=consent.public_id, patient_ref=consent.patient.public_id
    )
    return redirect("patient-file", public_id=consent.patient.public_id)


@require_http_methods(["GET", "POST"])
def merge(request: HttpRequest, public_id: str) -> HttpResponse:
    m = member_with(request, Cap.PATIENT_CONTACT, action="patient.merge")
    if m.role not in (Role.OWNER, Role.PRACTICE_MANAGER):
        record("patient.merge", result="denied", role=m.role)
        raise PermissionDenied
    keep = get_object_or_404(Patient, public_id=public_id)
    other = Patient.objects.filter(public_id=request.GET.get("other") or request.POST.get("other")).first()
    if request.method == "POST" and other is not None:
        services.merge(keep, other, request.POST.get("reason", "")[:200] or "Duplicate file")
        messages.success(
            request, f"{other.file_number} merged into {keep.file_number}. You can undo this from the file."
        )
        return redirect("patient-file", public_id=keep.public_id)
    candidates = services.possible_duplicates(
        keep.first_names, keep.surname, keep.date_of_birth, keep.id_number, keep.mobile
    ).exclude(pk=keep.pk)
    return render(request, "patients/merge.html", {"keep": keep, "other": other, "candidates": candidates})


@require_POST
def unmerge(request: HttpRequest, public_id: str) -> HttpResponse:
    m = member_with(request, Cap.PATIENT_CONTACT, action="patient.unmerge")
    if m.role not in (Role.OWNER, Role.PRACTICE_MANAGER):
        raise PermissionDenied
    dup = get_object_or_404(Patient.unscoped, public_id=public_id, merged_into__isnull=False)
    keep_id = dup.merged_into.public_id
    services.unmerge(dup, request.POST.get("reason", "")[:200] or "Undo merge")
    messages.success(request, "Merge undone.")
    return redirect("patient-file", public_id=keep_id)
