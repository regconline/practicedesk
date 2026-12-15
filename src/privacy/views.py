"""Privacy desk: requests, incidents, register check, retention review and full export."""

from __future__ import annotations

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from accounts.services import require_recent_mfa
from audit.services import record
from core.access import member_with
from patients.models import Patient
from privacy import services
from privacy.models import Incident, PrivacyRequest
from staff.permissions import Cap


@require_http_methods(["GET", "POST"])
def desk(request: HttpRequest) -> HttpResponse:
    m = member_with(request, Cap.SECURITY_SETTINGS, action="privacy.open")
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "request":
                patient = get_object_or_404(Patient, public_id=request.POST.get("patient"))
                services.open_request(patient, request.POST.get("kind", ""), request.POST.get("details", ""))
            elif action == "close_request":
                r = get_object_or_404(PrivacyRequest, public_id=request.POST.get("request"))
                services.close_request(r, m, request.POST.get("status", ""), request.POST.get("outcome", ""))
            elif action == "incident":
                i = Incident.objects.create(
                    kind=request.POST.get("kind", "other")[:40],
                    description=request.POST.get("description", "")[:4000],
                    opened_by=m,
                )
                record("incident.opened", target_type="incident", target_id=i.public_id)
            elif action == "incident_update":
                i = get_object_or_404(Incident, public_id=request.POST.get("incident"))
                i.note = request.POST.get("note", i.note)[:4000]
                now = timezone.now()
                if request.POST.get("regulator") == "on" and not i.regulator_notified_at:
                    i.regulator_notified_at = now
                if request.POST.get("patients") == "on" and not i.patients_notified_at:
                    i.patients_notified_at = now
                if request.POST.get("close") == "on":
                    i.status, i.closed_at = Incident.Status.CLOSED, now
                else:
                    i.status = Incident.Status.ASSESSED
                i.save()
                record("incident.updated", target_type="incident", target_id=i.public_id, details={"status": i.status})
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("privacy")
    return render(
        request,
        "privacy/desk.html",
        {
            "requests": PrivacyRequest.objects.exclude(status__in=["done", "refused"]).select_related("patient"),
            "incidents": Incident.objects.exclude(status="closed"),
            "problems": services.register_problems(),
            "retention_due": services.due_for_review(m.practice),
            "kinds": PrivacyRequest.Kind.choices,
            "statuses": PrivacyRequest.Status.choices,
            "patients": Patient.objects.filter(merged_into__isnull=True)[:500],
        },
    )


@require_recent_mfa("export")
def export(request: HttpRequest) -> HttpResponse:
    m = member_with(request, Cap.EXPORT, action="practice.export")
    if request.method != "POST":
        return render(request, "privacy/export.html", {})
    data = services.full_export(m.practice)
    resp = HttpResponse(data, content_type="application/zip")
    resp["Content-Disposition"] = f'attachment; filename="{m.practice.slug}-export-{timezone.localdate()}.zip"'
    resp["Cache-Control"] = "no-store"
    return resp
