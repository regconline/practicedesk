"""Free slots from working hours, minus time off, existing bookings, notice, window and buffers."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from bookings.models import Appointment
from practices.models import AvailabilityRule, Practice, PractitionerProfile, Service, TimeOff

TZ = ZoneInfo(settings.TIME_ZONE)


@dataclass(frozen=True)
class Slot:
    practitioner_id: int
    start: datetime
    end: datetime


def _local(d: date, t: time) -> datetime:
    return datetime.combine(d, t, tzinfo=TZ)


def bookable_practitioners(service: Service) -> list[PractitionerProfile]:
    profiles = [p for p in service.practitioners.all() if p.show_on_booking_page and p.is_verified]
    return profiles


def free_slots(
    practice: Practice,
    service: Service,
    practitioners: Iterable[PractitionerProfile],
    day: date,
    *,
    now: datetime | None = None,
    for_staff: bool = False,
) -> list[Slot]:
    now = now or timezone.now()
    earliest = now if for_staff else now + timedelta(hours=practice.min_notice_hours)
    if not for_staff and day > timezone.localdate(now) + timedelta(days=practice.booking_window_days):
        return []
    length = timedelta(minutes=service.duration_minutes)
    buffer = timedelta(minutes=practice.buffer_minutes)
    out: list[Slot] = []
    day_start, day_end = _local(day, time.min), _local(day + timedelta(days=1), time.min)
    for prof in practitioners:
        rules = AvailabilityRule.objects.filter(practitioner=prof, weekday=day.weekday())
        if not rules:
            continue
        busy = [
            (a.starts_at - buffer, a.ends_at + buffer)
            for a in Appointment.objects.filter(
                practitioner=prof, status__in=Appointment.ACTIVE, starts_at__lt=day_end, ends_at__gt=day_start
            )
        ]
        busy += [
            (t.starts_at, t.ends_at)
            for t in TimeOff.objects.filter(
                Q(practitioner=prof) | Q(practitioner__isnull=True), starts_at__lt=day_end, ends_at__gt=day_start
            )
        ]
        for rule in rules:
            cursor = _local(day, rule.start)
            stop = _local(day, rule.end)
            while cursor + length <= stop:
                end = cursor + length
                if cursor >= earliest and not any(s < end and cursor < e for s, e in busy):
                    out.append(Slot(prof.pk, cursor, end))
                cursor += length
    out.sort(key=lambda s: (s.start, s.practitioner_id))
    return out


def is_slot_free(
    practice: Practice, service: Service, prof: PractitionerProfile, start: datetime, *, for_staff: bool = False
) -> bool:
    return any(
        s.start == start and s.practitioner_id == prof.pk
        for s in free_slots(practice, service, [prof], timezone.localtime(start, TZ).date(), for_staff=for_staff)
    )


def add_working_hours(prof: PractitionerProfile, start: datetime, hours: int) -> datetime:
    """Move forward by working hours (inside the practitioner's weekly hours). Falls back to clock hours."""
    remaining = timedelta(hours=hours)
    cursor = start
    rules = list(AvailabilityRule.objects.filter(practitioner=prof))
    if not rules:
        return start + remaining
    for _ in range(60):  # at most ~2 months of days
        local = timezone.localtime(cursor, TZ)
        for rule in sorted((r for r in rules if r.weekday == local.date().weekday()), key=lambda r: r.start):
            w_start, w_end = _local(local.date(), rule.start), _local(local.date(), rule.end)
            if w_end <= cursor:
                continue
            seg_start = max(cursor, w_start)
            available = w_end - seg_start
            if available >= remaining:
                return seg_start + remaining
            remaining -= available
            cursor = w_end
        cursor = _local(local.date() + timedelta(days=1), time.min)
    return start + timedelta(hours=hours)
