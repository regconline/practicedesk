"""Reports. Each report has a capability; numbers come straight from the records (no estimates)."""

from __future__ import annotations

import csv
import io
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from django.db.models import Count, F, Sum
from django.utils import timezone

from staff.permissions import Cap


@dataclass(frozen=True)
class ReportDef:
    key: str
    title: str
    cap: Cap


REPORTS = [
    ReportDef("daily", "Daily summary", Cap.REPORTS_DAILY),
    ReportDef("bookings", "Bookings and no-shows", Cap.REPORTS_OPERATIONAL),
    ReportDef("income", "Income received by method", Cap.REPORTS_FINANCIAL),
    ReportDef("invoiced", "Invoiced by practitioner", Cap.REPORTS_FINANCIAL),
    ReportDef("unpaid", "Unpaid invoices", Cap.REPORTS_FINANCIAL),
    ReportDef("claims", "Medical aid claims by status", Cap.REPORTS_FINANCIAL),
    ReportDef("diagnoses", "Top diagnoses (ICD-10)", Cap.REPORTS_OPERATIONAL),
    ReportDef("recalls", "Recalls due", Cap.REPORTS_OPERATIONAL),
]


def allowed(caps: set[str]) -> list[ReportDef]:
    if Cap.REPORTS_ALL in caps:
        return REPORTS
    return [r for r in REPORTS if r.cap in caps]


def _span(start: date, end: date) -> tuple[datetime, datetime]:
    tz = timezone.get_current_timezone()
    return datetime.combine(start, time.min, tz), datetime.combine(end + timedelta(days=1), time.min, tz)


def run(key: str, start: date, end: date, practitioner_id: int | None = None) -> tuple[list[str], list[list[Any]]]:
    from billing.models import Invoice, Payment
    from bookings.models import Appointment
    from clinical.models import Diagnosis
    from reports.models import Recall

    a, b = _span(start, end)
    appts = Appointment.objects.filter(starts_at__gte=a, starts_at__lt=b)
    invoices = (
        Invoice.objects.filter(kind="invoice")
        .exclude(status__in=["draft", "cancelled"])
        .filter(service_date__gte=start, service_date__lte=end)
    )
    if practitioner_id:
        appts = appts.filter(practitioner_id=practitioner_id)
        invoices = invoices.filter(practitioner_id=practitioner_id)
    if key == "daily":
        pays = Payment.objects.filter(received_at__gte=a, received_at__lt=b, is_refund=False).aggregate(
            t=Sum("amount")
        )["t"] or Decimal("0")
        c = Counter(appts.values_list("status", flat=True))
        return ["Measure", "Value"], [
            ["Visits booked", sum(c.values())],
            ["Completed", c.get("completed", 0)],
            ["No-shows", c.get("no_show", 0)],
            ["Invoiced (R)", invoices.aggregate(t=Sum("total"))["t"] or Decimal("0")],
            ["Received (R)", pays],
        ]
    if key == "bookings":
        rows = (
            appts.values("practitioner__registered_name", "status")
            .annotate(n=Count("id"))
            .order_by("practitioner__registered_name", "status")
        )
        return ["Practitioner", "Status", "Count"], [
            [r["practitioner__registered_name"], r["status"], r["n"]] for r in rows
        ]
    if key == "income":
        rows = (
            Payment.objects.filter(received_at__gte=a, received_at__lt=b)
            .values("method", "is_refund")
            .annotate(t=Sum("amount"))
            .order_by("method")
        )
        return ["Method", "Refund", "Amount (R)"], [
            [r["method"], "yes" if r["is_refund"] else "no", r["t"]] for r in rows
        ]
    if key == "invoiced":
        rows = invoices.values("practitioner__registered_name").annotate(
            n=Count("id"), t=Sum("total"), bal=Sum(F("total") - F("paid") - F("credited"))
        )
        return ["Practitioner", "Invoices", "Total (R)", "Still owed (R)"], [
            [r["practitioner__registered_name"] or "-", r["n"], r["t"], r["bal"]] for r in rows
        ]
    if key == "unpaid":
        rows = (
            Invoice.objects.filter(kind="invoice", total__gt=F("paid") + F("credited"))
            .exclude(status__in=["draft", "cancelled"])
            .select_related("patient")
            .order_by("issued_at")
        )
        return ["Invoice", "Patient file", "Issued", "Balance (R)"], [
            [i.number, i.patient.file_number, i.issued_at.date() if i.issued_at else "", i.balance] for i in rows
        ]
    if key == "claims":
        rows = invoices.filter(bill_medical_aid=True).values("claim_status").annotate(n=Count("id"), t=Sum("total"))
        return ["Claim status", "Invoices", "Total (R)"], [[r["claim_status"], r["n"], r["t"]] for r in rows]
    if key == "diagnoses":
        rows = (
            Diagnosis.objects.filter(encounter__started_at__gte=a, encounter__started_at__lt=b)
            .values("code", "description")
            .annotate(n=Count("id"))
            .order_by("-n")[:25]
        )
        return ["ICD-10", "Description", "Count"], [[r["code"], r["description"], r["n"]] for r in rows]
    if key == "recalls":
        rows = Recall.objects.filter(due_on__lte=end, status__in=["due", "sent"]).select_related("patient")
        return ["Due", "Patient file", "Status"], [
            [r.due_on, r.patient.file_number, r.get_status_display()] for r in rows
        ]
    raise KeyError(key)


def to_csv(head: list[str], rows: list[list[Any]]) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(head)
    for r in rows:
        w.writerow([_safe(v) for v in r])
    return out.getvalue()


def _safe(v: Any) -> str:
    """Stop spreadsheet formula injection."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") and not _is_number(s) else s


def _is_number(s: str) -> bool:
    try:
        Decimal(s)
    except Exception:
        return False
    return True


def send_due_recalls(practice: Any) -> int:
    from notifications.services import queue_email
    from reports.models import Recall

    sent = 0
    for r in Recall.objects.filter(
        status=Recall.Status.DUE, due_on__lte=timezone.localdate() + timedelta(days=7)
    ).select_related("patient"):
        p = r.patient
        if not p.email or p.is_archived:
            continue
        queue_email(
            to=p.email,
            practice_id=practice.pk,
            subject=f"{practice.name}: time to book your next visit",
            text=f"Hello {p.first_names.split()[0]},\n\n{practice.name} would like to see you again soon. "
            "Please book a visit when it suits you.\n",
        )
        r.status, r.sent_at = Recall.Status.SENT, timezone.now()
        r.save(update_fields=["status", "sent_at"])
        sent += 1
    return sent
