"""Reports (with CSV export) and recalls."""

from __future__ import annotations

from datetime import date, timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from audit.services import record
from core.access import member_with
from patients.models import Patient
from practices.models import PractitionerProfile
from reports import services
from reports.models import Recall
from staff.permissions import Cap
from staff.services import capabilities


def _caps(request: HttpRequest) -> set[str]:
    m = getattr(request, "membership", None)
    return {c.value for c in capabilities(m)} if m else set()


def _dates(request: HttpRequest) -> tuple[date, date]:
    today = timezone.localdate()
    try:
        start = date.fromisoformat(request.GET.get("from", "")) if request.GET.get("from") else today.replace(day=1)
        end = date.fromisoformat(request.GET.get("to", "")) if request.GET.get("to") else today
    except ValueError:
        start, end = today.replace(day=1), today
    if end < start or (end - start).days > 400:
        start, end = end - timedelta(days=30), end
    return start, end


def index(request: HttpRequest) -> HttpResponse:
    caps = _caps(request)
    available = services.allowed(caps)
    own_only = Cap.REPORTS_OWN in caps and Cap.REPORTS_ALL not in caps
    if not available and not own_only:
        member_with(request, Cap.REPORTS_ALL, action="reports.open")
    key = request.GET.get("r") or (available[0].key if available else "invoiced")
    rep = next((r for r in available if r.key == key), None)
    m = request.membership  # type: ignore[attr-defined]
    practitioner_id = None
    if rep is None:
        if own_only and key in ("invoiced", "bookings"):
            prof = PractitionerProfile.objects.filter(membership=m).first()
            if prof is None:
                raise PermissionDenied
            practitioner_id = prof.pk
            rep = next(r for r in services.REPORTS if r.key == key)
        else:
            record("report.open", result="denied", details={"report": key})
            raise PermissionDenied
    start, end = _dates(request)
    head, rows = services.run(rep.key, start, end, practitioner_id)
    if request.GET.get("format") == "csv":
        record("report.exported", details={"report": rep.key, "from": str(start), "to": str(end)})
        resp = HttpResponse(services.to_csv(head, rows), content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="{rep.key}-{start}-{end}.csv"'
        return resp
    record("report.viewed", details={"report": rep.key})
    return render(
        request,
        "reports/index.html",
        {
            "reports": available,
            "rep": rep,
            "head": head,
            "rows": rows,
            "start": start,
            "end": end,
            "own_only": own_only,
        },
    )


@require_http_methods(["GET", "POST"])
def recalls(request: HttpRequest) -> HttpResponse:
    m = member_with(request, Cap.PATIENT_CONTACT, action="recalls.open")
    if request.method == "POST":
        action = request.POST.get("action", "add")
        if action == "add":
            patient = get_object_or_404(Patient, public_id=request.POST.get("patient"))
            try:
                due = date.fromisoformat(request.POST.get("due_on", ""))
            except ValueError:
                messages.error(request, "Choose a due date.")
                return redirect("recalls")
            r = Recall.objects.create(
                patient=patient, reason=request.POST.get("reason", "")[:120], due_on=due, created_by=m
            )
            record("recall.created", target_type="recall", target_id=r.public_id, patient_ref=patient.public_id)
        elif action == "send":
            n = services.send_due_recalls(m.practice)
            messages.success(request, f"{n} reminder(s) queued.")
        else:
            r = get_object_or_404(Recall, public_id=request.POST.get("recall"))
            r.status = Recall.Status.BOOKED if action == "booked" else Recall.Status.CLOSED
            r.save(update_fields=["status"])
            record("recall.updated", target_type="recall", target_id=r.public_id, details={"status": r.status})
        return redirect("recalls")
    return render(
        request,
        "reports/recalls.html",
        {
            "recalls": Recall.objects.filter(status__in=["due", "sent"]).select_related("patient"),
            "patients": Patient.objects.filter(is_archived=False, merged_into__isnull=True)[:500],
        },
    )
