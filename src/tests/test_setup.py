"""Phase 2: guided setup, registration verification and publishing."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.test import Client
from django.utils import timezone

from core.context import tenant_context
from practices import setup
from practices.models import AvailabilityRule, PracticeHost, PractitionerProfile, RegistrationCheck, Service
from staff.permissions import Role
from tests.conftest import Staff, add_member, login, make_user

pytestmark = pytest.mark.django_db

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100


def admin_user() -> Any:
    u = make_user("checker@regcdigital.co.za", "Regc Checker")
    u.is_staff = u.is_regc_admin = True
    u.save()
    return u


def complete_setup(client: Client, owner: Staff) -> None:
    """Walk every step through the screens, as a solo practitioner would."""
    c = login(client, owner)
    assert (
        c.post(
            "/desk/setup/details/",
            {
                "name": owner.practice.name,
                "legal_name": "Dr Owner Inc",
                "practice_number": "0123456",
                "phone": "0115550000",
                "email": "rooms@example.co.za",
                "address": "1 Main Rd, Wolmaransstad",
                "information_officer": "Owner Person",
            },
        ).status_code
        == 302
    )
    c.post("/desk/setup/terms/", {"subscription": "yes", "operator": "yes"})
    assert (
        c.post(
            "/desk/setup/practitioners/",
            {
                "membership": owner.membership.pk,
                "registered_name": "Owner Person One",
                "council": "hpcsa",
                "registration_number": "MP0123456",
                "profession": "Medical practitioner",
                "show_on_booking_page": "on",
            },
        ).status_code
        == 302
    )
    assert (
        c.post(
            "/desk/setup/mode/",
            {
                "mode": "both",
                "hold_hours": 4,
                "booking_window_days": 60,
                "min_notice_hours": 2,
                "buffer_minutes": 0,
                "reminder_hours": "2,48",
            },
        ).status_code
        == 302
    )
    with tenant_context(owner.practice.pk):
        prof = PractitionerProfile.objects.get()
    assert (
        c.post(
            "/desk/setup/services/",
            {
                "name": "Consultation",
                "duration_minutes": 15,
                "price": "550.00",
                "show_price": "on",
                "visit_type": "both",
                "practitioners": [prof.pk],
                "is_active": "on",
                "sort_order": 0,
            },
        ).status_code
        == 302
    )
    assert (
        c.post(
            "/desk/setup/hours/",
            {
                "kind": "hours",
                "practitioner": prof.pk,
                "weekdays": ["0", "1", "2", "3", "4"],
                "start": "08:00",
                "end": "17:00",
            },
        ).status_code
        == 302
    )
    assert (
        c.post(
            "/desk/setup/payments/", {"cash_welcome": "on", "accepts_medical_aid": "on", "methods": ["cash", "card"]}
        ).status_code
        == 302
    )
    assert (
        c.post(
            "/desk/setup/branding/",
            {
                "welcome_line": "Family doctor in town.",
                "brand_primary": "#1E2A5A",
                "brand_accent": "#B0127A",
                "show_prices": "on",
            },
        ).status_code
        == 302
    )
    assert (
        c.post(
            "/desk/setup/policies/",
            {
                "payment_policy": "Pay on the day.",
                "cancellation_policy": "24 hours' notice please.",
                "late_policy": "",
                "emergency_notice": "In an emergency call 10177 or go to your nearest emergency unit.",
                "urgent_guidance": "",
                "extra_questions_text": "Is this a follow-up?",
            },
        ).status_code
        == 302
    )
    c.post("/desk/setup/publish/", {"action": "test_done"})


def test_solo_setup_cannot_publish_until_regc_verifies(client: Client, make_practice: Any) -> None:
    owner = make_practice(plan="solo")
    complete_setup(client, owner)
    owner.practice.refresh_from_db()
    with tenant_context(owner.practice.pk):
        steps = setup.checklist(owner.practice)
        assert all(s.done for s in steps if s.key != "staff"), [s.key for s in steps if not s.done]
        blockers = setup.publish_blockers(owner.practice)
    assert blockers and "RegC must verify" in blockers[0]
    c = login(client, owner)
    c.post("/desk/setup/publish/", {"action": "publish"})
    assert not PracticeHost.objects.filter(practice=owner.practice).exists()

    checker = admin_user()
    with tenant_context(owner.practice.pk):
        prof = PractitionerProfile.objects.get()
        with pytest.raises(ValidationError):  # identity not confirmed
            setup.verifier_for("hpcsa").record(
                prof,
                status="verified",
                evidence="Compared name, number MP0123456, profession and active status.",
                identity_confirmed=False,
                checker=checker,
            )
        with pytest.raises(ValidationError):  # not a RegC admin
            setup.verifier_for("hpcsa").record(
                prof, status="verified", evidence="x" * 30, identity_confirmed=True, checker=owner.user
            )
    staff = Staff(checker, owner.membership, owner.practice)
    cc = login(Client(), staff)
    r = cc.post(
        f"/regc-console/registrations/{owner.practice.public_id}/{prof.public_id}/",
        {
            "status": "verified",
            "evidence": "iRegister 15 Dec 2026: name, MP0123456, Medical practitioner, Active.",
            "identity_confirmed": "on",
        },
    )
    assert r.status_code == 302
    assert cc.get("/regc-console/registrations/").status_code == 200
    with tenant_context(owner.practice.pk):
        assert PractitionerProfile.objects.get().is_verified
        assert setup.publish_blockers(owner.practice) == []
    r = login(client, owner).post("/desk/setup/publish/", {"action": "publish"})
    host = PracticeHost.objects.get(practice=owner.practice)
    assert host.hostname == f"{owner.practice.slug}.regcdigital.co.za" and host.verified_at
    with tenant_context(owner.practice.pk):
        owner.membership.refresh_from_db()
    assert owner.membership.is_registered_practitioner
    assert login(client, owner).get("/desk/setup/qr.svg")["Content-Type"] == "image/svg+xml"


def test_setup_pages_render(client: Client, make_practice: Any) -> None:
    owner = make_practice()
    c = login(client, owner)
    for url in [
        "/desk/setup/",
        "/desk/setup/details/",
        "/desk/setup/terms/",
        "/desk/setup/practitioners/",
        "/desk/setup/mode/",
        "/desk/setup/services/",
        "/desk/setup/hours/",
        "/desk/setup/payments/",
        "/desk/setup/branding/",
        "/desk/setup/policies/",
        "/desk/setup/publish/",
    ]:
        assert c.get(url).status_code == 200, url


def test_reception_cannot_open_setup(client: Client, make_practice: Any) -> None:
    owner = make_practice()
    rec = add_member(owner.practice, "rec.setup@example.co.za", "Rec Setup", Role.RECEPTION)
    assert login(client, rec).get("/desk/setup/").status_code == 403


def test_registration_states_stop_signing_and_expire(make_practice: Any) -> None:
    owner = make_practice()
    checker = admin_user()
    with tenant_context(owner.practice.pk):
        prof = PractitionerProfile.objects.create(
            membership=owner.membership, registered_name="Owner P", registration_number="MP1234567", profession="Doctor"
        )
        setup.verifier_for("hpcsa").record(
            prof,
            status="verified",
            evidence="Compared all register fields today.",
            identity_confirmed=True,
            checker=checker,
        )
        owner.membership.refresh_from_db()
        assert owner.membership.is_registered_practitioner
        RegistrationCheck.objects.filter(practitioner=prof).update(
            next_check_due=timezone.localdate() + dt.timedelta(days=14)
        )
        assert setup.recheck_warnings() == [(prof, 14)]
        RegistrationCheck.objects.filter(practitioner=prof).update(
            next_check_due=timezone.localdate() - dt.timedelta(days=1)
        )
        assert setup.expire_due_checks() == 1
        owner.membership.refresh_from_db()
        assert not owner.membership.is_registered_practitioner and not prof.is_verified
        setup.verifier_for("hpcsa").record(
            prof, status="suspended", evidence="Register shows suspended.", identity_confirmed=False, checker=checker
        )
        owner.membership.refresh_from_db()
        assert not owner.membership.is_registered_practitioner


def test_registration_format_and_branding_checks() -> None:
    setup.check_registration_format("hpcsa", "MP 0123456")
    with pytest.raises(ValidationError):
        setup.check_registration_format("hpcsa", "12345")
    assert setup.check_brand_colours("#1E2A5A", "#B0127A") == []
    assert setup.check_brand_colours("#FFFF00", "#1E2A5A")  # yellow fails with white text
    assert setup.contrast_ratio("#000000", "#FFFFFF") == 21.0
    setup.validate_image(PNG, "image/png")
    with pytest.raises(ValidationError):
        setup.validate_image(b"<svg>", "image/png")
    with pytest.raises(ValidationError):
        setup.validate_image(PNG, "image/svg+xml")
    with pytest.raises(ValidationError):
        setup.validate_image(b"\x89PNG" + b"0" * 600_000, "image/png")


def test_hours_time_off_schemes_and_services(client: Client, make_practice: Any) -> None:
    from practices.models import PracticeScheme, Scheme

    owner = make_practice()
    Scheme.objects.create(name="Example Health Scheme")
    with tenant_context(owner.practice.pk):
        prof = PractitionerProfile.objects.create(
            membership=owner.membership, registered_name="Owner P", registration_number="MP1234567", profession="Doctor"
        )
    c = login(client, owner)
    r = c.post(
        "/desk/setup/hours/",
        {"kind": "hours", "practitioner": prof.pk, "weekdays": ["0"], "start": "17:00", "end": "08:00"},
    )
    assert r.status_code == 200  # end before start refused
    c.post(
        "/desk/setup/hours/",
        {"kind": "off", "starts_at": "2026-12-25T00:00", "ends_at": "2026-12-26T00:00", "reason": "Christmas"},
    )
    c.post("/desk/setup/rooms/", {"name": "Room 1"})
    c.post("/desk/setup/payments/", {"kind": "scheme", "scheme": Scheme.objects.get().pk, "patient_note": "Network GP"})
    c.post("/desk/setup/payments/", {"kind": "scheme", "custom_name": "Small Local Fund"})
    with tenant_context(owner.practice.pk):
        assert [ps.display_name for ps in PracticeScheme.objects.all()] == ["Example Health Scheme", "Small Local Fund"]
        ps = PracticeScheme.objects.first()
    c.post("/desk/setup/payments/", {"kind": "toggle", "ps": str(ps.public_id)})
    with tenant_context(owner.practice.pk):
        assert not PracticeScheme.objects.get(pk=ps.pk).is_active
        from practices.models import Room, TimeOff

        assert TimeOff.objects.count() == 1 and Room.objects.count() == 1
        svc = Service.objects.create(name="Consult", duration_minutes=15)
    assert c.get(f"/desk/setup/services/{svc.public_id}/").status_code == 200
    r = c.post(
        "/desk/setup/mode/",
        {
            "mode": "both",
            "hold_hours": 4,
            "booking_window_days": 60,
            "min_notice_hours": 2,
            "buffer_minutes": 0,
            "reminder_hours": "abc",
        },
    )
    assert r.status_code == 200
    r = c.post("/desk/setup/branding/", {"welcome_line": "x", "brand_primary": "#FFFF00", "brand_accent": "#B0127A"})
    assert r.status_code == 200  # contrast refused
    with tenant_context(owner.practice.pk):
        rule = AvailabilityRule.objects.create(practitioner=prof, weekday=0, start=dt.time(8), end=dt.time(9))
        assert str(rule) == "Mon 08:00:00-09:00:00"
    c.post("/desk/setup/hours/", {"kind": "delete", "rule": str(rule.public_id)})
    with tenant_context(owner.practice.pk):
        assert not AvailabilityRule.objects.exists()


def test_publish_pause_resume(client: Client, make_practice: Any) -> None:
    owner = make_practice()
    PracticeHost.objects.create(
        practice=owner.practice, hostname="x.regcdigital.co.za", kind="regc", verified_at=timezone.now()
    )
    c = login(client, owner)
    c.post("/desk/setup/publish/", {"action": "pause"})
    owner.practice.refresh_from_db()
    assert owner.practice.bookings_paused
    c.post("/desk/setup/publish/", {"action": "resume"})
    owner.practice.refresh_from_db()
    assert not owner.practice.bookings_paused
