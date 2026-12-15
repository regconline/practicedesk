"""Video visits: patient link + code, device test, waiting room, admit, call, rejoin, end and convert."""

from __future__ import annotations

import hashlib
import json
import secrets
from typing import Any

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from audit.services import record
from bookings.models import Appointment
from bookings.public_views import booking_public
from core.access import member_with
from notifications.services import queue_email
from patients.models import ConsentRecord
from platform_admin.models import LegalDocument
from practices.models import Practice
from staff.permissions import Cap
from telehealth.models import ConnectionEvent, Signal, VideoSession
from telehealth.providers import get_video_provider

MAX_CODE_ATTEMPTS = 5


def _h(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def create_session(appt: Appointment) -> VideoSession:
    """Called when a virtual visit is confirmed. Sends the link and, separately, the joining code."""
    existing: VideoSession | None = VideoSession.objects.filter(appointment=appt).first()
    if existing and existing.status not in (VideoSession.Status.ENDED, VideoSession.Status.CONVERTED):
        return existing
    token = secrets.token_urlsafe(32)
    code = f"{secrets.randbelow(1_000_000):06d}"
    session: VideoSession = VideoSession.objects.create(
        appointment=appt, patient_code_hash=_h(code), patient_token_hash=_h(token), provider=get_video_provider().name
    )
    practice = Practice.objects.get(pk=appt.practice_id)
    host = practice.hosts.filter(verified_at__isnull=False).first()
    if appt.patient.email and host:
        when = timezone.localtime(appt.starts_at)
        queue_email(
            to=appt.patient.email,
            subject=f"{practice.name}: your video visit link",
            template="emails/video_link",
            context={
                "practice": practice,
                "when": when,
                "url": f"https://{host.hostname}/video/{token}/",
                "first_name": appt.patient.first_names.split()[0],
            },
            practice_id=practice.pk,
        )
        queue_email(
            to=appt.patient.email,
            subject=f"{practice.name}: your joining code",
            text=f"Your joining code for the video visit on {when:%d %B at %H:%M} is {code}. Never share it.",
            practice_id=practice.pk,
        )
    record(
        "video.session_created", target_type="video", target_id=session.public_id, patient_ref=appt.patient.public_id
    )
    return session


def _event(session: VideoSession, who: str, kind: str, detail: str = "") -> None:
    ConnectionEvent.objects.create(session=session, who=who, kind=kind, detail=detail[:120])


def _signal_exchange(request: HttpRequest, session: VideoSession, me: str) -> JsonResponse:
    if session.status in (VideoSession.Status.ENDED, VideoSession.Status.CONVERTED):
        return JsonResponse({"closed": True}, status=403)
    if request.method == "POST":
        try:
            body = json.loads(request.body or b"{}")
        except json.JSONDecodeError:
            return JsonResponse({"error": "bad"}, status=400)
        kind = str(body.get("kind", ""))[:12]
        if kind not in {"hello", "offer", "answer", "candidate", "bye", "state"}:
            return JsonResponse({"error": "bad"}, status=400)
        if kind == "state":
            _event(session, me, str(body.get("payload", ""))[:30])
        else:
            Signal.objects.create(session=session, sender=me, kind=kind, payload=str(body.get("payload", ""))[:20000])
        return JsonResponse({"ok": True})
    after = int(request.GET.get("after", "0") or 0)
    msgs = Signal.objects.filter(session=session, id__gt=after).exclude(sender=me).values("id", "kind", "payload")[:50]
    return JsonResponse({"messages": list(msgs), "status": session.status, "audio_only": session.audio_only})


# ---------- Patient side (booking address) ----------


def _patient_session(token: str) -> VideoSession:
    s: VideoSession | None = (
        VideoSession.objects.select_related("appointment__patient", "appointment__practitioner")
        .filter(patient_token_hash=_h(token))
        .first()
    )
    if s is None:
        raise Http404
    return s


@booking_public
@never_cache
@require_http_methods(["GET", "POST"])
def patient_join(request: HttpRequest, token: str) -> HttpResponse:
    session = _patient_session(token)
    appt = session.appointment
    if session.status in (VideoSession.Status.ENDED, VideoSession.Status.CONVERTED):
        return render(request, "telehealth/closed.html", {"session": session, "appt": appt})
    verified_key = f"pd_video_{session.pk}"
    error = ""
    if request.method == "POST" and request.POST.get("code") is not None:
        with transaction.atomic():
            locked = VideoSession.objects.select_for_update().get(pk=session.pk)
            if locked.patient_code_attempts >= MAX_CODE_ATTEMPTS:
                error = "Too many wrong codes. Please phone the practice."
            elif secrets.compare_digest(_h(request.POST["code"].strip()), locked.patient_code_hash):
                request.session[verified_key] = True
                record("video.patient_verified", target_type="video", target_id=session.public_id)
            else:
                locked.patient_code_attempts += 1
                locked.save(update_fields=["patient_code_attempts"])
                record("video.patient_code", result="denied", target_type="video", target_id=session.public_id)
                error = "That code didn't match."
    if not request.session.get(verified_key):
        return render(request, "telehealth/code.html", {"error": error, "appt": appt})
    has_consent = ConsentRecord.objects.filter(
        patient=appt.patient, kind="telehealth_consent", withdrawn_at__isnull=True
    ).exists()
    consent_doc = LegalDocument.objects.filter(kind="telehealth_consent", is_current=True).first()
    if request.method == "POST" and request.POST.get("consent") == "yes" and consent_doc:
        ConsentRecord.objects.create(
            patient=appt.patient,
            kind="telehealth_consent",
            version=consent_doc.version,
            text=consent_doc.body,
            method="video-join",
            given_by=appt.patient.full_name,
        )
        has_consent = True
    if consent_doc and not has_consent:
        return render(request, "telehealth/consent.html", {"doc": consent_doc, "appt": appt})
    if request.method == "POST" and request.POST.get("ready") == "yes":
        with transaction.atomic():
            s = VideoSession.objects.select_for_update().get(pk=session.pk)
            s.patient_joined_at = s.patient_joined_at or timezone.now()
            if s.status == VideoSession.Status.SCHEDULED:
                s.status = VideoSession.Status.WAITING
            s.save()
            _event(s, "patient", "joined")
        record("video.patient_joined", target_type="video", target_id=session.public_id)
        return redirect(request.path + "call/")
    return render(
        request, "telehealth/device_test.html", {"appt": appt, "practice": Practice.objects.get(pk=appt.practice_id)}
    )


@booking_public
@never_cache
def patient_call(request: HttpRequest, token: str) -> HttpResponse:
    session = _patient_session(token)
    if not request.session.get(f"pd_video_{session.pk}"):
        return redirect(f"/video/{token}/")
    appt = session.appointment
    return render(
        request,
        "telehealth/call.html",
        {
            "session": session,
            "role": "patient",
            "signal_url": f"/video/{token}/signal",
            "ice": get_video_provider().ice_servers(),
            "other": appt.practitioner.registered_name,
            "practice": Practice.objects.get(pk=appt.practice_id),
            "appt": appt,
        },
    )


@booking_public
def patient_signal(request: HttpRequest, token: str) -> JsonResponse:
    session = _patient_session(token)
    if not request.session.get(f"pd_video_{session.pk}"):
        return JsonResponse({"error": "not verified"}, status=403)
    if session.status in (VideoSession.Status.SCHEDULED, VideoSession.Status.WAITING) and request.method == "POST":
        try:
            kind = json.loads(request.body or b"{}").get("kind")
        except json.JSONDecodeError:
            kind = ""
        if kind not in ("hello", "state"):  # patients wait to be admitted before connecting
            return JsonResponse({"waiting": True}, status=202)
    return _signal_exchange(request, session, "patient")


# ---------- Practitioner side ----------


def _staff_session(request: HttpRequest, public_id: str) -> tuple[Any, VideoSession]:
    m = member_with(request, Cap.CLINICAL_NOTES, action="video.open")
    appt = get_object_or_404(Appointment.objects.select_related("patient", "practitioner"), public_id=public_id)
    profile = getattr(m, "practitioner", None)
    if profile is None or appt.practitioner_id != profile.pk or not profile.is_verified:
        record("video.open", result="denied", role=m.role, target_type="appointment", target_id=appt.public_id)
        raise PermissionDenied
    session = VideoSession.objects.filter(appointment=appt).first() or create_session(appt)
    return m, session


def staff_call(request: HttpRequest, public_id: str) -> HttpResponse:
    _m, session = _staff_session(request, public_id)
    if session.practitioner_joined_at is None:
        session.practitioner_joined_at = timezone.now()
        session.save(update_fields=["practitioner_joined_at"])
        _event(session, "practitioner", "joined")
    appt = session.appointment
    encounter = getattr(appt, "encounter", None)
    return render(
        request,
        "telehealth/call.html",
        {
            "session": session,
            "role": "practitioner",
            "signal_url": f"/desk/video/{appt.public_id}/signal",
            "ice": get_video_provider().ice_servers(),
            "other": appt.patient.full_name,
            "appt": appt,
            "encounter": encounter,
            "provider_status": get_video_provider().status(),
            "practice": Practice.objects.get(pk=appt.practice_id),
        },
    )


def staff_signal(request: HttpRequest, public_id: str) -> JsonResponse:
    _m, session = _staff_session(request, public_id)
    return _signal_exchange(request, session, "practitioner")


@require_POST
def staff_action(request: HttpRequest, public_id: str) -> HttpResponse:
    m, session = _staff_session(request, public_id)
    action = request.POST.get("action")
    appt = session.appointment
    with transaction.atomic():
        s = VideoSession.objects.select_for_update().get(pk=session.pk)
        if action == "admit" and s.status in (VideoSession.Status.WAITING, VideoSession.Status.SCHEDULED):
            s.status, s.admitted_at = VideoSession.Status.IN_CALL, timezone.now()
            s.save()
            record("video.admitted", target_type="video", target_id=s.public_id)
        elif action == "audio_only":
            s.audio_only = not s.audio_only
            s.save(update_fields=["audio_only"])
        elif action in ("end", "convert"):
            reason = request.POST.get("reason", "")[:300]
            if action == "convert" and not reason:
                messages.error(request, "Give a reason for changing to phone or in person.")
                return redirect("video-staff", public_id=public_id)
            s.ended_at = timezone.now()
            start = s.admitted_at or s.patient_joined_at or s.ended_at
            s.duration_seconds = int((s.ended_at - start).total_seconds())
            s.status = VideoSession.Status.CONVERTED if action == "convert" else VideoSession.Status.ENDED
            s.conversion_reason = reason
            s.save()
            Signal.objects.filter(session=s).delete()  # connection messages are not kept
            _event(s, "practitioner", "ended", action)
            encounter = getattr(appt, "encounter", None)
            if action == "convert" and encounter is not None:
                encounter.mode = request.POST.get("mode", "phone")
                encounter.mode_change_reason = reason
                encounter.save(update_fields=["mode", "mode_change_reason"])
            _meter(s)
            record(
                f"video.{action}ed" if action == "end" else "video.converted",
                target_type="video",
                target_id=s.public_id,
                details={"seconds": s.duration_seconds},
            )
        else:
            raise ValidationError("Unknown action")
    _ = m
    return redirect("video-staff", public_id=public_id)


def _meter(session: VideoSession) -> None:
    try:
        from subscriptions.models import UsageEvent
    except ImportError:  # pragma: no cover
        return
    minutes = max(1, (session.duration_seconds + 59) // 60) if session.duration_seconds else 0
    if minutes:
        UsageEvent.objects.create(
            practice_id=session.practice_id,
            kind="video_minutes",
            quantity=minutes * 2,
            reference=str(session.public_id),
        )


def status_json(request: HttpRequest, public_id: str) -> JsonResponse:
    _m, session = _staff_session(request, public_id)
    return JsonResponse({"status": session.status, "patient_joined": bool(session.patient_joined_at)})
