"""Owners search and export their practice's audit log. Reading the log is itself logged."""

from __future__ import annotations

import csv
from collections.abc import Iterator
from datetime import datetime, time, timedelta

from django import forms
from django.core.paginator import Paginator
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse, StreamingHttpResponse
from django.shortcuts import render
from django.utils import timezone

from accounts.models import User
from accounts.services import require_recent_mfa
from audit.models import AuditEvent
from audit.services import record
from core.context import require_practice_id
from staff.permissions import Cap
from staff.services import require


class AuditFilter(forms.Form):
    action = forms.CharField(required=False, max_length=60)
    person = forms.CharField(required=False, max_length=150, label="Person (name or email)")
    date_from = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    date_to = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    result = forms.ChoiceField(required=False, choices=[("", "Any result"), *AuditEvent.Result.choices])


def _filtered(request: HttpRequest) -> tuple[AuditFilter, QuerySet[AuditEvent]]:
    pid = require_practice_id()
    form = AuditFilter(request.GET or None)
    qs = AuditEvent.objects.filter(practice_id=pid).order_by("-seq")
    if form.is_valid():
        d = form.cleaned_data
        if d["action"]:
            qs = qs.filter(action__startswith=d["action"])
        if d["result"]:
            qs = qs.filter(result=d["result"])
        if d["date_from"]:
            qs = qs.filter(occurred_at__gte=timezone.make_aware(datetime.combine(d["date_from"], time.min)))
        if d["date_to"]:
            qs = qs.filter(
                occurred_at__lt=timezone.make_aware(datetime.combine(d["date_to"] + timedelta(days=1), time.min))
            )
        if d["person"]:
            ids = list(
                User.objects.filter(memberships__practice_id=pid)
                .filter(full_name__icontains=d["person"])
                .values_list("id", flat=True)
            ) + list(
                User.objects.filter(memberships__practice_id=pid, email__iexact=d["person"]).values_list(
                    "id", flat=True
                )
            )
            qs = qs.filter(actor_user_id__in=ids)
    return form, qs


def audit_log(request: HttpRequest) -> HttpResponse:
    require(getattr(request, "membership", None), Cap.AUDIT_VIEW, action="audit.viewed")
    form, qs = _filtered(request)
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    record("audit.viewed", details={k: str(v) for k, v in (form.cleaned_data.items() if form.is_valid() else []) if v})
    return render(request, "audit/log.html", {"form": form, "page": page})


def safe_cell(value: object) -> str:
    """Stop spreadsheet formula injection: cells starting with = + - @ tab or CR get a leading quote."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


class _Echo:
    def write(self, value: str) -> str:
        return value


@require_recent_mfa("export")
def audit_export(request: HttpRequest) -> HttpResponse:
    require(getattr(request, "membership", None), Cap.AUDIT_VIEW, action="audit.exported")
    form, qs = _filtered(request)
    record(
        "audit.exported", details={k: str(v) for k, v in (form.cleaned_data.items() if form.is_valid() else []) if v}
    )
    writer = csv.writer(_Echo())
    header = [
        "seq",
        "time",
        "person",
        "role",
        "action",
        "result",
        "target_type",
        "target_id",
        "ip",
        "device",
        "reason",
        "hash",
    ]
    names = dict(User.objects.filter(memberships__practice_id=require_practice_id()).values_list("id", "full_name"))
    rows = list(qs[:50000])  # materialise inside the request transaction (practice context)

    def stream() -> Iterator[str]:
        yield writer.writerow(header)
        for e in rows:
            yield writer.writerow(
                [
                    safe_cell(v)
                    for v in (
                        e.seq,
                        timezone.localtime(e.occurred_at).isoformat(),
                        names.get(e.actor_user_id or 0, e.actor_label),
                        e.role,
                        e.action,
                        e.result,
                        e.target_type,
                        e.target_id,
                        e.ip,
                        e.device,
                        e.reason,
                        e.hash,
                    )
                ]
            )

    response: HttpResponse = StreamingHttpResponse(stream(), content_type="text/csv")  # type: ignore[assignment]
    response["Content-Disposition"] = f'attachment; filename="audit-{timezone.localdate().isoformat()}.csv"'
    return response
