"""Home screens by role, tasks and follow-ups, and patient import from CSV."""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta
from typing import Any

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.db.models import Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from audit.services import record
from bookings.models import Appointment
from bookings.slots import TZ
from core.access import member_with
from core.forms import limit_choices
from operations.models import ImportBatch, Task
from patients.models import Patient
from patients.services import create_patient, validate_sa_id
from staff.models import Membership
from staff.permissions import Cap, Role
from staff.services import can

S = Appointment.Status


def my_tasks(m: Membership) -> Any:
    qs = Task.objects.filter(done_at__isnull=True).filter(
        Q(assignee=m) | Q(assignee_role=m.role) | Q(backup=m, escalated_at__isnull=False)
    )
    if not (can(m, Cap.CLINICAL_NOTES) or can(m, Cap.VITALS)):
        qs = qs.filter(is_clinical=False)
    return qs


def home_numbers(m: Membership) -> dict[str, Any]:
    """What needs attention now, by role. Every number links to its list."""
    today = timezone.localdate()
    lo = datetime.combine(today, datetime.min.time(), tzinfo=TZ)
    todays = Appointment.objects.filter(starts_at__gte=lo, starts_at__lt=lo + timedelta(days=1))
    n: dict[str, Any] = {"tasks_due": my_tasks(m).filter(Q(due_on__lte=today) | Q(due_on__isnull=True)).count()}
    if can(m, Cap.BOOKINGS_MANAGE):
        n["requests"] = Appointment.objects.filter(status__in=[S.REQUESTED, S.MORE_INFO]).count()
        n["today"] = todays.filter(status__in=[S.CONFIRMED, S.ARRIVED, S.IN_CONSULTATION, S.COMPLETED]).count()
        n["arrived"] = todays.filter(status=S.ARRIVED).count()
        n["missing_details"] = (
            todays.filter(status=S.CONFIRMED).filter(Q(patient__mobile="") & Q(patient__email="")).count()
        )
    if can(m, Cap.CLINICAL_NOTES):
        prof = getattr(m, "practitioner", None)
        mine = todays.filter(practitioner=prof) if prof else todays.none()
        n["next_patient"] = (
            mine.filter(status__in=[S.CONFIRMED, S.ARRIVED]).order_by("starts_at").select_related("patient").first()
        )
        n["waiting_room"] = mine.filter(status=S.ARRIVED).count()
        try:
            from clinical.models import ClinicalNote, Result

            n["unsigned_notes"] = ClinicalNote.objects.filter(author=m, status=ClinicalNote.Status.DRAFT).count()
            n["results_to_review"] = Result.objects.filter(reviewed_at__isnull=True).count()
        except ImportError:  # pragma: no cover
            pass
    if m.role == Role.OWNER:
        n["no_shows"] = Appointment.objects.filter(status=S.NO_SHOW, starts_at__gte=lo - timedelta(days=30)).count()
        try:
            from billing.services import income_received, unpaid_total

            n["income_today"] = income_received(today, today)
            n["unpaid"] = unpaid_total()
        except ImportError:  # pragma: no cover
            pass
        from practices.models import Practice
        from practices.setup import publish_blockers

        n["setup_warnings"] = (
            len(publish_blockers(Practice.objects.get(pk=m.practice_id)))
            if not Practice.objects.get(pk=m.practice_id).published_at
            else 0
        )
    return n


class TaskForm(forms.ModelForm):  # type: ignore[type-arg]
    patient_ref = forms.UUIDField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = Task
        fields = [
            "title",
            "kind",
            "is_clinical",
            "assignee",
            "assignee_role",
            "backup",
            "due_on",
            "priority",
            "recall_consent",
        ]
        widgets = {
            "due_on": forms.DateInput(attrs={"type": "date"}),
            "assignee_role": forms.Select(choices=[("", "—"), *Role.choices]),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        active = Membership.objects.filter(status=Membership.Status.ACTIVE).select_related("user")
        limit_choices(self.fields["assignee"], active)
        limit_choices(self.fields["backup"], active)

    def clean(self) -> dict[str, Any]:
        d = super().clean() or {}
        if not d.get("assignee") and not d.get("assignee_role"):
            raise ValidationError("Assign the task to a person or a role.")
        if d.get("kind") == Task.Kind.RECALL and not d.get("recall_consent"):
            raise ValidationError("Recalls are only for patients who agreed to be contacted.")
        return d


@require_http_methods(["GET", "POST"])
def tasks(request: HttpRequest) -> HttpResponse:
    m = member_with(request, Cap.BOOKINGS_VIEW, action="tasks.open")
    patient = Patient.objects.filter(
        public_id=request.GET.get("patient") or request.POST.get("patient_ref") or None
    ).first()
    form = TaskForm(request.POST or None, initial={"patient_ref": patient.public_id if patient else None})
    if request.method == "POST" and form.is_valid():
        t = form.save(commit=False)
        if t.is_clinical and not (can(m, Cap.CLINICAL_NOTES) or can(m, Cap.VITALS)):
            t.is_clinical = False
        t.patient = patient
        t.created_by = m.user
        t.save()
        record(
            "task.created",
            target_type="task",
            target_id=t.public_id,
            patient_ref=patient.public_id if patient else None,
        )
        messages.success(request, "Task added.")
        return redirect("tasks")
    show = request.GET.get("show", "mine")
    qs = my_tasks(m) if show == "mine" else Task.objects.filter(done_at__isnull=True)
    if show == "overdue":
        qs = qs.filter(due_on__lt=timezone.localdate())
    if not (can(m, Cap.CLINICAL_NOTES) or can(m, Cap.VITALS)):
        qs = qs.filter(is_clinical=False)
    return render(
        request,
        "operations/tasks.html",
        {"tasks": qs.select_related("patient", "assignee__user"), "form": form, "show": show, "patient": patient},
    )


@require_POST
def task_done(request: HttpRequest, public_id: str) -> HttpResponse:
    m = member_with(request, Cap.BOOKINGS_VIEW, action="task.done")
    t = get_object_or_404(Task, public_id=public_id, done_at__isnull=True)
    if t.is_clinical and not (can(m, Cap.CLINICAL_NOTES) or can(m, Cap.VITALS)):
        record("task.done", result="denied", role=m.role)
        raise PermissionDenied("Only clinical staff can close clinical tasks.")
    t.done_at = timezone.now()
    t.done_by = m.user
    t.save(update_fields=["done_at", "done_by"])
    record("task.done", target_type="task", target_id=t.public_id)
    return redirect(request.POST.get("next") or "tasks")


def escalate_overdue(today: date | None = None) -> int:
    """Overdue clinical tasks go to the named backup (scheduled job, per practice)."""
    today = today or timezone.localdate()
    n = 0
    for t in Task.objects.filter(
        done_at__isnull=True, is_clinical=True, due_on__lt=today, escalated_at__isnull=True, backup__isnull=False
    ):
        t.escalated_at = timezone.now()
        t.save(update_fields=["escalated_at"])
        record("task.escalated", target_type="task", target_id=t.public_id)
        n += 1
    return n


# ---------- Import ----------

IMPORT_FIELDS = ["first_names", "surname", "date_of_birth", "sex", "id_number", "mobile", "email", "legacy_file_number"]
MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_IMPORT_ROWS = 20000


def _parse_date(raw: str) -> date:
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(raw.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError("date")


def _rows(raw: bytes) -> tuple[list[str], list[dict[str, str]]]:
    text = raw.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    rows = [dict(r) for _, r in zip(range(MAX_IMPORT_ROWS + 1), reader, strict=False)]
    if len(rows) > MAX_IMPORT_ROWS:
        raise ValidationError(f"Import up to {MAX_IMPORT_ROWS} rows at a time.")
    return list(reader.fieldnames or []), rows


def validate_rows(rows: list[dict[str, str]], mapping: dict[str, str]) -> tuple[list[dict[str, Any]], list[str]]:
    ok, errors = [], []
    for i, row in enumerate(rows, start=2):
        rec: dict[str, Any] = {f: (row.get(col) or "").strip() for f, col in mapping.items() if col}
        problems = []
        if not rec.get("first_names") or not rec.get("surname"):
            problems.append("name missing")
        try:
            rec["date_of_birth"] = _parse_date(rec.get("date_of_birth", ""))
        except ValueError:
            problems.append("date of birth not recognised")
        if rec.get("id_number"):
            try:
                validate_sa_id(rec["id_number"])
            except ValidationError:
                problems.append("ID number invalid")
        sex = rec.get("sex", "").upper()[:1]
        rec["sex"] = sex if sex in {"F", "M", "I"} else "U"
        if problems:
            errors.append(f"Row {i}: {', '.join(problems)}")  # row number only; no names in the error report
        else:
            ok.append(rec)
    return ok, errors


@require_http_methods(["GET", "POST"])
def import_patients(request: HttpRequest) -> HttpResponse:
    m = member_with(request, Cap.STAFF_MANAGE, action="import.open")
    if request.method == "POST" and request.FILES.get("file"):
        f = request.FILES["file"]
        if not isinstance(f, UploadedFile):
            return redirect("import-patients")
        if f.size and f.size > MAX_IMPORT_BYTES:
            messages.error(request, "The file must be under 5 MB.")
            return redirect("import-patients")
        raw = f.read()
        try:
            headers, rows = _rows(raw)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("import-patients")
        request.session["pd_import"] = {
            "name": (f.name or "upload.csv")[:200],
            "csv": raw.decode("utf-8-sig", errors="replace"),
        }
        guess = {
            fld: next((h for h in headers if h.lower().replace(" ", "_") in (fld, fld.replace("_", ""))), "")
            for fld in IMPORT_FIELDS
        }
        return render(
            request,
            "operations/import_map.html",
            {"headers": headers, "fields": IMPORT_FIELDS, "guess": guess, "count": len(rows)},
        )
    if request.method == "POST" and request.POST.get("step") in {"preview", "import"}:
        stash = request.session.get("pd_import")
        if not stash:
            return redirect("import-patients")
        mapping = {fld: request.POST.get(f"map_{fld}", "") for fld in IMPORT_FIELDS}
        _, rows = _rows(stash["csv"].encode())
        ok, errors = validate_rows(rows, mapping)
        if request.POST["step"] == "preview":
            return render(
                request,
                "operations/import_preview.html",
                {"ok": ok[:20], "ok_count": len(ok), "errors": errors[:200], "mapping": mapping},
            )
        with transaction.atomic():
            batch = ImportBatch.objects.create(
                filename=stash["name"], mapping=mapping, total_rows=len(rows), errors=errors[:500], created_by=m.user
            )
            ids = [create_patient(**rec, created_by=m.user).pk for rec in ok]
            batch.created_patient_ids = ids
            batch.imported_rows = len(ids)
            batch.status = ImportBatch.Status.IMPORTED
            batch.save()
        request.session.pop("pd_import", None)
        record(
            "patients.imported",
            target_type="import",
            target_id=batch.public_id,
            details={"rows": len(ids), "errors": len(errors)},
        )
        messages.success(request, f"Imported {len(ids)} patients. {len(errors)} rows had problems and were skipped.")
        return redirect("import-patients")
    return render(request, "operations/import.html", {"batches": ImportBatch.objects.order_by("-created_at")[:10]})


@require_POST
def import_rollback(request: HttpRequest, public_id: str) -> HttpResponse:
    member_with(request, Cap.STAFF_MANAGE, action="import.rollback")
    batch = get_object_or_404(ImportBatch, public_id=public_id, status=ImportBatch.Status.IMPORTED)
    with transaction.atomic():
        untouched = Patient.objects.filter(pk__in=batch.created_patient_ids, appointments__isnull=True)
        count = untouched.count()
        untouched.update(is_archived=True)
        batch.status = ImportBatch.Status.ROLLED_BACK
        batch.save(update_fields=["status"])
    record("patients.import_rolled_back", target_type="import", target_id=batch.public_id, details={"archived": count})
    messages.success(
        request, f"Rolled back: {count} imported files archived. Files already used for bookings were kept."
    )
    return redirect("import-patients")
