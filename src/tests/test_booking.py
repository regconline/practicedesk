"""Phase 3: booking page, holds, staff decisions, messages, waiting list and manage link."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.test import Client
from django.utils import timezone

from bookings import services
from bookings.models import Appointment, WaitingListEntry
from bookings.slots import TZ, free_slots
from core.context import tenant_context
from notifications.providers import MemoryProvider
from notifications.services import send_due
from patients.models import ConsentRecord, Patient
from patients.services import create_patient, validate_sa_id
from tests.conftest import Ready, login

pytestmark = pytest.mark.django_db

VALID_ID = "8001015009087"


def tomorrow_10() -> dt.datetime:
    d = timezone.localdate() + dt.timedelta(days=1)
    return dt.datetime.combine(d, dt.time(10), tzinfo=TZ)


def public(ready: Ready) -> Client:
    return Client(HTTP_HOST=ready.host)


def patient_form(ready: Ready, start: dt.datetime, **over: Any) -> dict[str, Any]:
    data = {
        "service": str(ready.service.public_id),
        "visit": "in_person",
        "practitioner": str(ready.practitioner.public_id),
        "start": start.isoformat(),
        "who": "self",
        "returning": "new",
        "first_names": "Lerato",
        "surname": "Mokoena",
        "date_of_birth": "1980-01-01",
        "sex": "F",
        "id_number": VALID_ID,
        "mobile": "0821234567",
        "email": "lerato@example.co.za",
        "reason": "Sore throat for three days",
        "payment": "cash",
        "booking_consent": "on",
        "privacy_ack": "on",
    }
    data.update(over)
    return data


def submit(c: Client, ready: Ready, start: dt.datetime, **over: Any) -> Any:
    data = patient_form(ready, start, **over)
    review = c.post("/book/details/", data)
    assert review.status_code == 200, review.content.decode()[-1500:]
    return c.post("/book/details/", {**data, "confirm": "yes"})


def flush_mail(capture: Any) -> None:
    send_due()


def test_booking_page_and_slots(ready: Ready) -> None:
    c = public(ready)
    home = c.get("/")
    assert home.status_code == 200 and "Book a visit" in home.content.decode()
    assert home["X-Robots-Tag"] == "noindex, nofollow"
    assert "Registration checked on" in home.content.decode()
    assert "Powered by RegC Digital" in home.content.decode()
    day = (timezone.localdate() + dt.timedelta(days=1)).isoformat()
    r = c.get(f"/book/?service={ready.service.public_id}&visit=in_person&date={day}")
    assert r.status_code == 200 and "10:00" in r.content.decode()
    assert c.get("/brand.css").content.startswith(b":root{--brand:")
    assert c.get("/desk/").status_code == 404  # staff pages never on the booking address


def test_unpublished_practice_has_no_page(ready: Ready) -> None:
    ready.practice.published_at = None
    ready.practice.save()
    assert public(ready).get("/").status_code == 404


def test_cash_request_reaches_staff_decision(client: Client, ready: Ready) -> None:
    start = tomorrow_10()
    r = submit(public(ready), ready, start)
    assert r.status_code == 200 and "not yet confirmed" in r.content.decode()
    send_due()
    patient_mail = [m for m in MemoryProvider.outbox if m.to == "lerato@example.co.za"][-1]
    assert "NOT yet confirmed" in patient_mail.text
    assert "Sore throat" not in "".join(
        m.text + m.subject for m in MemoryProvider.outbox
    )  # no clinical details in messages
    with tenant_context(ready.practice.pk):
        appt = Appointment.objects.get()
        assert appt.status == "requested" and appt.hold_expires_at and appt.hold_expires_at <= start
        assert appt.reason == "Sore throat for three days"
        assert ConsentRecord.objects.filter(patient=appt.patient, kind="booking_consent").exists()
    staff = login(client, ready.owner)
    assert "Lerato Mokoena" in staff.get("/desk/bookings/").content.decode()
    assert staff.get(f"/desk/bookings/{appt.public_id}/").status_code == 200
    staff.post(f"/desk/bookings/{appt.public_id}/decide/", {"action": "confirm"})  # no fee recorded
    with tenant_context(ready.practice.pk):
        assert Appointment.objects.get().status == "requested"
    staff.post(f"/desk/bookings/{appt.public_id}/decide/", {"action": "confirm", "quoted_fee": "550.00"})
    with tenant_context(ready.practice.pk):
        appt = Appointment.objects.get()
        assert appt.status == "confirmed" and str(appt.quoted_fee) == "550.00"
        assert [e.to_status for e in appt.events.all()] == ["requested", "confirmed"]
    send_due()
    assert "is confirmed" in [m for m in MemoryProvider.outbox if m.to == "lerato@example.co.za"][-1].text


def test_medical_aid_request_reaches_staff_decision(client: Client, ready: Ready) -> None:
    from practices.models import PracticeScheme

    with tenant_context(ready.practice.pk):
        ps = PracticeScheme.objects.create(custom_name="Example Scheme")
    start = tomorrow_10()
    c = public(ready)
    bad = c.post("/book/details/", patient_form(ready, start, payment="medical_aid"))
    assert bad.status_code == 400 and "Needed for medical aid" in bad.content.decode()
    r = submit(
        c,
        ready,
        start,
        payment="medical_aid",
        scheme=str(ps.public_id),
        membership_number="123456789",
        dependant_code="01",
        share_with_scheme="on",
        ack_not_guaranteed="on",
    )
    assert r.status_code == 200
    with tenant_context(ready.practice.pk):
        appt = Appointment.objects.get()
        assert appt.medical_aid.membership_number == "123456789"
    staff = login(client, ready.owner)
    page = staff.get(f"/desk/bookings/{appt.public_id}/").content.decode()
    assert "Example Scheme" in page and "123456789" in page
    staff.post(
        f"/desk/bookings/{appt.public_id}/decide/",
        {"action": "confirm", "cover_status": "authorised", "cover_reference": "AUTH-1", "expected_portion": "120.00"},
    )
    with tenant_context(ready.practice.pk):
        appt = Appointment.objects.get()
        assert (
            appt.status == "confirmed"
            and appt.cover_status == "authorised"
            and appt.cover_checked_by == ready.owner.user
        )


def test_two_patients_same_slot_only_one_gets_it(ready: Ready) -> None:
    start = tomorrow_10()
    with tenant_context(ready.practice.pk):
        p1 = create_patient(first_names="A", surname="One", date_of_birth=dt.date(1990, 1, 1))
        p2 = create_patient(first_names="B", surname="Two", date_of_birth=dt.date(1991, 1, 1))
        kwargs = {
            "practice": ready.practice,
            "service": ready.service,
            "practitioner": ready.practitioner,
            "start": start,
            "visit_type": "in_person",
            "payment_choice": "cash",
        }
        services.create_request(patient=p1, **kwargs)
        with pytest.raises(services.SlotTaken):
            services.create_request(patient=p2, **kwargs)
        with pytest.raises(services.SlotTaken):  # partial overlap too
            services.create_request(patient=p2, **{**kwargs, "start": start + dt.timedelta(minutes=15)})
        assert Appointment.objects.count() == 1
        assert all(
            s.start != start for s in free_slots(ready.practice, ready.service, [ready.practitioner], start.date())
        )


def test_taken_slot_message_on_page(ready: Ready) -> None:
    start = tomorrow_10()
    assert submit(public(ready), ready, start).status_code == 200
    second = submit(public(ready), ready, start, first_names="Other", email="other@example.co.za", id_number="")
    assert second.status_code == 409 and "no longer available" in second.content.decode()


def test_request_expires_and_goes_to_waiting_list(ready: Ready) -> None:
    start = tomorrow_10()
    with tenant_context(ready.practice.pk):
        WaitingListEntry.objects.create(
            name="Wanda Wait",
            email="wanda@example.co.za",
            service=ready.service,
            earliest=start.date(),
            latest=start.date(),
        )
        p = create_patient(
            first_names="A", surname="One", date_of_birth=dt.date(1990, 1, 1), email="a.one@example.co.za"
        )
        appt, _ = services.create_request(
            practice=ready.practice,
            service=ready.service,
            practitioner=ready.practitioner,
            start=start,
            patient=p,
            visit_type="in_person",
            payment_choice="cash",
        )
        Appointment.objects.filter(pk=appt.pk).update(hold_expires_at=timezone.now() + dt.timedelta(minutes=30))
        assert services.warn_staff_before_hold_ends() == 1
        Appointment.objects.filter(pk=appt.pk).update(hold_expires_at=timezone.now() - dt.timedelta(minutes=1))
        assert services.expire_holds() == 1
        assert Appointment.objects.get().status == "expired"
        assert WaitingListEntry.objects.get().status == "offered"
    send_due()
    tos = [m.to for m in MemoryProvider.outbox]
    assert "a.one@example.co.za" in tos and "wanda@example.co.za" in tos


def test_waiting_list_signup(ready: Ready) -> None:
    c = public(ready)
    d = timezone.localdate().isoformat()
    r = c.post(
        "/waiting-list/",
        {
            "service": str(ready.service.public_id),
            "name": "Wendy W",
            "email": "w@example.co.za",
            "earliest": d,
            "latest": d,
            "consent": "on",
        },
    )
    assert r.status_code == 200
    with tenant_context(ready.practice.pk):
        assert WaitingListEntry.objects.count() == 1


def test_manage_link_cancel_late_and_bad_tokens(ready: Ready) -> None:
    start = timezone.now() + dt.timedelta(hours=5)
    start = start.replace(minute=0, second=0, microsecond=0)
    with tenant_context(ready.practice.pk):
        p = create_patient(first_names="A", surname="One", date_of_birth=dt.date(1990, 1, 1))
        appt, raw = services.create_request(
            practice=ready.practice,
            service=ready.service,
            practitioner=ready.practitioner,
            start=start,
            patient=p,
            visit_type="in_person",
            payment_choice="cash",
            source="phone",
        )
    c = public(ready)
    assert c.get("/manage/not-a-real-token/").status_code == 404
    assert Client(HTTP_HOST="evil.example.com").get(f"/manage/{raw}/").status_code == 400
    page = c.get(f"/manage/{raw}/")
    assert page.status_code == 200 and "less than 24 hours" in page.content.decode()
    c.post(f"/manage/{raw}/", {"action": "cancel"})
    with tenant_context(ready.practice.pk):
        appt = Appointment.objects.get()
        assert appt.status == "cancelled_patient" and appt.late_cancellation
    c.post(f"/manage/{raw}/", {"action": "cancel"})  # second cancel refused gracefully
    with tenant_context(ready.practice.pk), pytest.raises(ValidationError):
        services.cancel_by_patient(Appointment.objects.get())


def test_staff_decline_propose_more_info_and_no_show(client: Client, ready: Ready) -> None:
    start = tomorrow_10()
    with tenant_context(ready.practice.pk):
        p = create_patient(
            first_names="A", surname="One", date_of_birth=dt.date(1990, 1, 1), email="a.one@example.co.za"
        )
        appt, _raw = services.create_request(
            practice=ready.practice,
            service=ready.service,
            practitioner=ready.practitioner,
            start=start,
            patient=p,
            visit_type="in_person",
            payment_choice="cash",
        )
    staff = login(client, ready.owner)
    url = f"/desk/bookings/{appt.public_id}/decide/"
    staff.post(url, {"action": "decline", "reason": ""})
    staff.post(url, {"action": "more_info", "message": "Please bring your referral letter."})
    new = start + dt.timedelta(hours=2)
    staff.post(url, {"action": "propose", "start": new.isoformat()})
    with tenant_context(ready.practice.pk):
        appt = Appointment.objects.get()
        assert appt.status == "requested" and appt.starts_at == new
        assert appt.events.filter(old_starts_at=start).exists()
    staff.post(url, {"action": "confirm", "quoted_fee": "550"})
    staff.post(url, {"action": "no_show"})  # not yet started
    with tenant_context(ready.practice.pk):
        assert Appointment.objects.get().status == "confirmed"
        Appointment.objects.update(
            starts_at=timezone.now() - dt.timedelta(hours=1), ends_at=timezone.now() - dt.timedelta(minutes=30)
        )
    staff.post(url, {"action": "no_show"})
    with tenant_context(ready.practice.pk):
        assert Appointment.objects.get().status == "no_show"
        with pytest.raises(ValidationError):
            services.transition(Appointment.objects.get(), "confirmed")


def test_reminders_once_each(ready: Ready) -> None:
    start = timezone.now() + dt.timedelta(hours=1, minutes=30)
    with tenant_context(ready.practice.pk):
        p = create_patient(
            first_names="A", surname="One", date_of_birth=dt.date(1990, 1, 1), email="a.one@example.co.za"
        )
        appt, _ = services.create_request(
            practice=ready.practice,
            service=ready.service,
            practitioner=ready.practitioner,
            start=start,
            patient=p,
            visit_type="in_person",
            payment_choice="cash",
            source="phone",
        )
        services.confirm(appt, ready.owner.user, quoted_fee=__import__("decimal").Decimal("100"))
        assert services.send_reminders(ready.practice) == 1
        assert services.send_reminders(ready.practice) == 0


def test_virtual_visit_rules(ready: Ready) -> None:
    start = tomorrow_10()
    c = public(ready)
    r = c.post("/book/details/", patient_form(ready, start, visit="virtual", email=""))
    body = r.content.decode()
    assert r.status_code == 400 and "needed for a virtual visit" in body.lower() and "telehealth consent" in body


def test_patient_detail_validation(ready: Ready) -> None:
    start = tomorrow_10()
    c = public(ready)
    r = c.post("/book/details/", patient_form(ready, start, id_number="8001015009088"))
    assert "check digit" in r.content.decode()
    r = c.post("/book/details/", patient_form(ready, start, date_of_birth="1981-01-01"))
    assert "match the date you entered" in r.content.decode()
    r = c.post("/book/details/", patient_form(ready, start, mobile="", email=""))
    assert "mobile number or an email" in r.content.decode()
    r = c.post("/book/details/", patient_form(ready, start, website="http://spam"))
    assert r.status_code == 400


def test_sa_id_check() -> None:
    assert validate_sa_id(VALID_ID) == dt.date(1980, 1, 1)
    for bad in ("123", "8001015009088", "8013015009084"):
        with pytest.raises(ValidationError):
            validate_sa_id(bad)


def test_returning_patient_matched_not_duplicated(ready: Ready) -> None:
    submit(public(ready), ready, tomorrow_10())
    submit(public(ready), ready, tomorrow_10() + dt.timedelta(hours=1), returning="returning")
    with tenant_context(ready.practice.pk):
        assert Patient.objects.count() == 1


def test_booking_submit_rate_limited(ready: Ready) -> None:
    c = public(ready)
    data = {**patient_form(ready, tomorrow_10()), "confirm": "yes"}
    codes = [
        c.post("/book/details/", {**data, "start": (tomorrow_10() + dt.timedelta(hours=i % 7)).isoformat()}).status_code
        for i in range(8)
    ]
    assert 429 in codes


def test_paused_practice_blocks_online_requests(ready: Ready) -> None:
    ready.practice.bookings_paused = True
    ready.practice.save()
    assert "paused" in public(ready).get("/").content.decode()
    r = submit(public(ready), ready, tomorrow_10())
    assert r.status_code == 409


def test_calendar_file(ready: Ready) -> None:
    with tenant_context(ready.practice.pk):
        p = create_patient(first_names="A", surname="One", date_of_birth=dt.date(1990, 1, 1))
        appt, _ = services.create_request(
            practice=ready.practice,
            service=ready.service,
            practitioner=ready.practitioner,
            start=tomorrow_10(),
            patient=p,
            visit_type="in_person",
            payment_choice="cash",
        )
        services.confirm(appt, ready.owner.user, quoted_fee=__import__("decimal").Decimal("100"))
        raw = services._reissue_token(appt)
    ics = public(ready).get(f"/manage/{raw}/visit.ics")
    assert (
        ics.status_code == 200 and b"BEGIN:VEVENT" in ics.content and re.search(rb"DTSTART:\d{8}T\d{6}Z", ics.content)
    )
