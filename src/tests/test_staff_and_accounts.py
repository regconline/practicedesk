from __future__ import annotations

import re
import time
from typing import Any
from unittest import mock

import pytest
from allauth.mfa.models import Authenticator
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client
from django.utils import timezone

from accounts.models import MfaReset, User
from accounts.validators import BreachedPasswordValidator, breach_count
from audit.models import AuditEvent
from core.context import Actor, tenant_context
from notifications.providers import MemoryProvider
from staff.models import Invitation, Membership
from staff.permissions import Cap, Role
from staff.services import can, capabilities, change_role, invite, remove_member, validate_named_person
from tests.conftest import TEST_PASSWORD, Staff, add_member, login, make_user

pytestmark = pytest.mark.django_db


def _invite_link() -> str:
    body = MemoryProvider.outbox[-1].text
    match = re.search(r"/invite/([\w-]+)/", body)
    assert match
    return f"/invite/{match.group(1)}/"


def test_owner_invites_receptionist_end_to_end(
    client: Client, make_practice: Any, django_capture_on_commit_callbacks: Any
) -> None:
    owner = make_practice(plan="solo")
    c = login(client, owner)
    with django_capture_on_commit_callbacks(execute=True):
        r = c.post(
            "/desk/staff/invite/",
            {"full_name": "Thandi Mokoena", "email": "thandi.m@example.co.za", "role": "reception"},
        )
    assert r.status_code == 302
    assert MemoryProvider.outbox[-1].to == "thandi.m@example.co.za"
    assert "48" not in MemoryProvider.outbox[-1].subject  # no secrets or details in subject
    link = _invite_link()

    other = Client()
    page = other.get(link)
    assert page.status_code == 200 and "Thandi Mokoena" in page.content.decode()
    r = other.post(link, {"password1": TEST_PASSWORD, "password2": TEST_PASSWORD})
    assert r.status_code == 302 and r.url.endswith("/accounts/mfa-required/")
    user = User.objects.get(email="thandi.m@example.co.za")
    with tenant_context(owner.practice.pk):
        assert Membership.objects.get(user=user).role == Role.RECEPTION
    # Without a second factor every desk page sends them to set one up.
    assert other.get("/desk/").url.endswith("/accounts/mfa-required/")
    # The link is single-use.
    assert Client().get(link).status_code == 404


def test_invitation_expires(client: Client, make_practice: Any, django_capture_on_commit_callbacks: Any) -> None:
    owner = make_practice()
    with django_capture_on_commit_callbacks(execute=True):
        login(client, owner).post(
            "/desk/staff/invite/", {"full_name": "Late Person", "email": "late.p@example.co.za", "role": "billing"}
        )
    with tenant_context(owner.practice.pk):
        Invitation.objects.update(expires_at=timezone.now())
    assert Client().get(_invite_link()).status_code == 404


def test_existing_account_must_sign_in_then_accept(
    client: Client, make_practice: Any, django_capture_on_commit_callbacks: Any
) -> None:
    a = make_practice()
    b = make_practice()
    with django_capture_on_commit_callbacks(execute=True):
        login(client, a).post(
            "/desk/staff/invite/", {"full_name": "Owner Person2", "email": b.user.email, "role": "practitioner"}
        )
    link = _invite_link()
    assert Client().get(link).url.startswith("/accounts/login/")
    c2 = login(Client(), b)
    assert c2.get(link).status_code == 200
    assert c2.post(link).status_code == 302
    with tenant_context(a.practice.pk):
        assert Membership.objects.filter(user=b.user, role=Role.PRACTITIONER).exists()


def test_step_up_required_for_adding_staff(client: Client, make_practice: Any) -> None:
    owner = make_practice()
    r = login(client, owner, fresh_mfa=False).post(
        "/desk/staff/invite/", {"full_name": "A B", "email": "a.b@example.co.za", "role": "nurse"}
    )
    assert r.status_code == 302 and "/accounts/2fa/reauthenticate/" in r.url


def test_stale_mfa_is_not_fresh(client: Client, make_practice: Any) -> None:
    owner = make_practice()
    c = login(client, owner)
    s = c.session
    s["account_authentication_methods"] = [{"method": "mfa", "type": "totp", "at": time.time() - 400}]
    s.save()
    r = c.post("/desk/staff/invite/", {"full_name": "A B", "email": "a.b@example.co.za", "role": "nurse"})
    assert "/accounts/2fa/reauthenticate/" in r.url


def test_solo_plan_limits(make_practice: Any) -> None:
    owner = make_practice(plan="solo")
    with tenant_context(owner.practice.pk, user_id=owner.user.pk):
        invite(
            practice=owner.practice,
            inviter=owner.user,
            email="recep.one@example.co.za",
            full_name="Recep One",
            role=Role.RECEPTION,
        )
        with pytest.raises(ValidationError, match="1 other staff"):
            invite(
                practice=owner.practice,
                inviter=owner.user,
                email="recep.two@example.co.za",
                full_name="Recep Two",
                role=Role.BILLING,
            )
        with pytest.raises(ValidationError, match="1 practitioner"):
            invite(
                practice=owner.practice,
                inviter=owner.user,
                email="doc.two@example.co.za",
                full_name="Doc Two",
                role=Role.PRACTITIONER,
            )


def test_practice_plan_allows_five_practitioners(make_practice: Any) -> None:
    owner = make_practice(plan="practice", owner_practises=False)
    with tenant_context(owner.practice.pk, user_id=owner.user.pk):
        for n in range(5):
            invite(
                practice=owner.practice,
                inviter=owner.user,
                email=f"doc.n{n}@example.co.za",
                full_name=f"Doc Number{n}",
                role=Role.PRACTITIONER,
            )
        with pytest.raises(ValidationError):
            invite(
                practice=owner.practice,
                inviter=owner.user,
                email="doc.six@example.co.za",
                full_name="Doc Six",
                role=Role.PRACTITIONER,
            )
        for n in range(8):  # unlimited other staff
            invite(
                practice=owner.practice,
                inviter=owner.user,
                email=f"staff.n{n}@example.co.za",
                full_name=f"Staff Number{n}",
                role=Role.RECEPTION,
            )


@pytest.mark.parametrize(
    ("email", "name"),
    [
        ("reception@clinic.co.za", "Thandi Mokoena"),
        ("info2@clinic.co.za", "Thandi Mokoena"),
        ("t.m@clinic.co.za", "Reception"),
        ("t.m@clinic.co.za", "Thandi"),
    ],
)
def test_shared_or_generic_accounts_refused(email: str, name: str) -> None:
    with pytest.raises(ValidationError):
        validate_named_person(email, name)


def test_owner_role_cannot_be_invited_or_changed(make_practice: Any) -> None:
    owner = make_practice()
    nurse = add_member(owner.practice, "nurse.one@example.co.za", "Nurse One", Role.NURSE)
    with tenant_context(owner.practice.pk, user_id=owner.user.pk):
        with pytest.raises(ValidationError):
            invite(
                practice=owner.practice, inviter=owner.user, email="x.y@example.co.za", full_name="X Y", role=Role.OWNER
            )
        with pytest.raises(ValidationError):
            change_role(actor=owner.membership, target=nurse.membership, role=Role.OWNER)
        with pytest.raises(ValidationError):
            change_role(actor=owner.membership, target=owner.membership, role=Role.NURSE)


def test_role_change_and_permissions(make_practice: Any) -> None:
    owner = make_practice()
    mgr = add_member(owner.practice, "mandla.manager@example.co.za", "Mandla Manager", Role.PRACTICE_MANAGER)
    assert not can(mgr.membership, Cap.STAFF_MANAGE)
    with tenant_context(owner.practice.pk, user_id=owner.user.pk):
        change_role(
            actor=owner.membership, target=mgr.membership, role=Role.PRACTICE_MANAGER, manager_can_manage_staff=True
        )
        mgr.membership.refresh_from_db()
        assert can(mgr.membership, Cap.STAFF_MANAGE)
        assert not can(mgr.membership, Cap.EXPORT)
        rec = add_member(owner.practice, "rita.r@example.co.za", "Rita Receptionist", Role.RECEPTION)
        with pytest.raises(PermissionDenied):
            change_role(actor=rec.membership, target=mgr.membership, role=Role.NURSE)
        assert AuditEvent.objects.filter(action="staff.role_changed", result="denied").exists()


def test_clinical_capabilities_need_registered_practitioner(make_practice: Any) -> None:
    owner = make_practice()
    assert Cap.CLINICAL_NOTES not in capabilities(owner.membership)  # owner not yet verified
    doc = add_member(
        owner.practice,
        "dr.verified@example.co.za",
        "Doctor Verified",
        Role.PRACTITIONER,
        is_registered_practitioner=True,
    )
    assert Cap.CLINICAL_SIGN in capabilities(doc.membership)
    rec = add_member(
        owner.practice, "rec.x@example.co.za", "Rec Xolani", Role.RECEPTION, is_registered_practitioner=True
    )
    assert Cap.CLINICAL_NOTES not in capabilities(rec.membership)


def test_reception_cannot_open_staff_pages(client: Client, make_practice: Any) -> None:
    owner = make_practice()
    rec = add_member(owner.practice, "rec.y@example.co.za", "Rec Yandisa", Role.RECEPTION)
    c = login(client, rec)
    assert c.get("/desk/staff/").status_code == 403
    assert c.get("/desk/audit/").status_code == 403
    assert c.get("/desk/settings/security/").status_code == 403


def test_removed_staff_lose_access_at_once(client: Client, make_practice: Any) -> None:
    from allauth.usersessions.models import UserSession

    owner = make_practice()
    nurse = add_member(owner.practice, "nurse.gone@example.co.za", "Nurse Gone", Role.NURSE)
    nurse_client = login(Client(), nurse)
    assert nurse_client.get("/desk/").status_code == 200
    assert UserSession.objects.filter(user=nurse.user).exists()
    r = login(client, owner).post(f"/desk/staff/{nurse.membership.public_id}/remove/", {"reason": "Left the practice"})
    assert r.status_code == 302
    after = nurse_client.get("/desk/")
    assert after.status_code == 302 and "/accounts/login/" in after.url
    with tenant_context(owner.practice.pk):
        assert Membership.objects.get(pk=nurse.membership.pk).status == Membership.Status.REMOVED


def test_remove_requires_reason_and_cannot_remove_owner(client: Client, make_practice: Any) -> None:
    owner = make_practice()
    nurse = add_member(owner.practice, "nurse.stay@example.co.za", "Nurse Stay", Role.NURSE)
    c = login(client, owner)
    c.post(f"/desk/staff/{nurse.membership.public_id}/remove/", {"reason": ""})
    with tenant_context(owner.practice.pk):
        assert Membership.objects.get(pk=nurse.membership.pk).is_active
        with pytest.raises(ValidationError):
            remove_member(actor=owner.membership, target=owner.membership, reason="x")


def test_mfa_required_gate_and_legal_gate(client: Client, make_practice: Any, plans: Any) -> None:
    owner = make_practice()
    user = make_user("no.mfa@example.co.za", "No Mfa", mfa=False, accept_legal=False)
    with tenant_context(owner.practice.pk):
        Membership.objects.create(user=user, role=Role.NURSE)
    staff = Staff(user, Membership.unscoped.none().first(), owner.practice)  # type: ignore[arg-type]
    c = login(client, staff)
    assert c.get("/desk/").url.endswith("/accounts/mfa-required/")
    assert c.get("/accounts/mfa-required/").status_code == 200
    from tests.conftest import add_mfa

    add_mfa(user)
    r = c.get("/desk/")
    assert "/legal/accept/" in r.url
    assert c.get("/legal/accept/").status_code == 200
    c.post("/legal/accept/", {"agree": "yes", "next": "/desk/"})
    assert c.get("/desk/").status_code == 200


def test_idle_lock_and_unlock(client: Client, make_practice: Any) -> None:
    owner = make_practice()
    c = login(client, owner)
    s = c.session
    s["pd_last_seen"] = time.time() - 11 * 60
    s.save()
    r = c.get("/desk/")
    assert r.status_code == 302 and r.url.startswith("/session/unlock/")
    assert c.get("/desk/", HTTP_ACCEPT="application/json").status_code == 423
    bad = c.post("/session/unlock/", {"password": "wrong"}, HTTP_ACCEPT="application/json")
    assert bad.status_code == 400
    ok = c.post("/session/unlock/", {"password": TEST_PASSWORD}, HTTP_ACCEPT="application/json")
    assert ok.json() == {"ok": True}
    assert c.get("/desk/").status_code == 200


def test_unlock_with_authenticator_code(client: Client, make_practice: Any) -> None:
    from allauth.mfa.totp.internal.auth import format_hotp_value, hotp_value, yield_hotp_counters_from_time

    from core.crypto import decrypt

    owner = make_practice()
    c = login(client, owner)
    c.post("/session/lock/")
    totp = Authenticator.objects.get(user=owner.user, type=Authenticator.Type.TOTP)
    secret = decrypt(totp.data["secret"], purpose="allauth.mfa.secret")
    code = format_hotp_value(hotp_value(secret, next(yield_hotp_counters_from_time())))
    r = c.post("/session/unlock/", {"code": code, "next": "/desk/"})
    assert r.status_code == 302 and r.url == "/desk/"


def test_too_many_unlock_attempts_sign_out(client: Client, make_practice: Any) -> None:
    owner = make_practice()
    c = login(client, owner)
    c.post("/session/lock/")
    for _ in range(5):
        c.post("/session/unlock/", {"password": "nope"}, HTTP_ACCEPT="application/json")
    r = c.post("/session/unlock/", {"password": TEST_PASSWORD}, HTTP_ACCEPT="application/json")
    assert r.status_code == 401


def test_absolute_session_limit(client: Client, make_practice: Any) -> None:
    owner = make_practice()
    c = login(client, owner)
    s = c.session
    s["pd_started"] = time.time() - 13 * 3600
    s.save()
    r = c.get("/desk/")
    assert r.status_code == 302 and "/accounts/login/" in r.url


def test_practice_can_shorten_limits(client: Client, make_practice: Any) -> None:
    owner = make_practice()
    c = login(client, owner)
    r = c.post("/desk/settings/security/", {"idle_lock_minutes": 5, "session_max_hours": 8})
    assert r.status_code == 302
    owner.practice.refresh_from_db()
    assert owner.practice.idle_lock_minutes == 5
    bad = c.post("/desk/settings/security/", {"idle_lock_minutes": 30, "session_max_hours": 8})
    assert bad.status_code == 200  # form error: more than 10 not allowed
    s = c.session
    s["pd_last_seen"] = time.time() - 6 * 60
    s.save()
    assert c.get("/desk/").url.startswith("/session/unlock/")


def test_lost_authenticator_flow_with_owner_approval(
    client: Client, make_practice: Any, django_capture_on_commit_callbacks: Any
) -> None:
    owner = make_practice()
    nurse = add_member(owner.practice, "nurse.lost@example.co.za", "Nurse Lost", Role.NURSE)
    with django_capture_on_commit_callbacks(execute=True):
        r = Client().post("/accounts/lost-authenticator/", {"email": nurse.user.email, "reason": "Phone stolen"})
    assert r.status_code == 200
    assert any(m.to == owner.user.email for m in MemoryProvider.outbox)
    # Unknown addresses get the same answer.
    assert (
        Client().post("/accounts/lost-authenticator/", {"email": "nobody@example.co.za", "reason": "x"}).status_code
        == 200
    )
    reset = MfaReset.objects.get(user=nurse.user)
    c = login(client, owner)
    assert "Nurse Lost" in c.get("/desk/staff/mfa-resets/").content.decode()
    c.post(f"/desk/staff/mfa-resets/{reset.public_id}/", {"decision": "approve"})  # identity not confirmed
    reset.refresh_from_db()
    assert reset.status == MfaReset.Status.PENDING
    with django_capture_on_commit_callbacks(execute=True):
        c.post(f"/desk/staff/mfa-resets/{reset.public_id}/", {"decision": "approve", "confirmed_identity": "on"})
    reset.refresh_from_db()
    assert reset.status == MfaReset.Status.COMPLETED
    assert not Authenticator.objects.filter(user=nurse.user).exists()
    assert MemoryProvider.outbox[-1].to == nurse.user.email


def test_regc_identity_reset_waits_24_hours(make_practice: Any) -> None:
    from django.core.management import call_command

    from accounts.services import regc_identity_reset

    owner = make_practice(plan="solo")
    admin = make_user("regc.admin@example.co.za", "Regc Admin")
    reset = regc_identity_reset(owner.user, admin, "ID checked on video call")
    call_command("run_scheduled_jobs", verbosity=0)
    assert Authenticator.objects.filter(user=owner.user).exists()
    MfaReset.objects.filter(pk=reset.pk).update(not_before=timezone.now())
    call_command("run_scheduled_jobs", verbosity=0)
    reset.refresh_from_db()
    assert reset.status == MfaReset.Status.COMPLETED
    assert not Authenticator.objects.filter(user=owner.user, type=Authenticator.Type.TOTP).exists()


def test_new_device_alert(make_practice: Any, django_capture_on_commit_callbacks: Any) -> None:
    from accounts.services import note_device

    owner = make_practice()
    with django_capture_on_commit_callbacks(execute=True):
        assert note_device(owner.user, "Mozilla/5.0 (Windows NT 10.0) Chrome/130")
        assert not note_device(owner.user, "Mozilla/5.0 (Windows NT 10.0) Chrome/131")
        assert note_device(owner.user, "Mozilla/5.0 (iPhone; CPU iPhone OS 18) Safari")
    assert [m.subject for m in MemoryProvider.outbox].count("New sign-in to your PracticeDesk account") == 1


def test_sign_in_flow_is_audited(make_practice: Any) -> None:
    owner = make_practice()
    c = Client()
    r = c.post("/accounts/login/", {"login": owner.user.email, "password": TEST_PASSWORD})
    assert r.status_code == 302 and "/accounts/2fa/authenticate/" in r.url  # MFA stage
    Client().post("/accounts/login/", {"login": owner.user.email, "password": "wrong password here"})
    from core.context import platform_audit_context

    with platform_audit_context():
        assert AuditEvent.objects.filter(action="auth.sign_in", result="denied").exists()


def test_breached_password_validator(settings: Any) -> None:
    settings.BREACHED_PASSWORD_CHECK = True
    import hashlib

    digest = hashlib.sha1(b"password123456", usedforsecurity=False).hexdigest().upper()
    fake = mock.MagicMock()
    fake.__enter__.return_value.read.return_value = f"{digest[5:]}:42\r\nABCDEF:1".encode()
    with mock.patch("urllib.request.urlopen", return_value=fake), pytest.raises(ValidationError):
        BreachedPasswordValidator().validate("password123456")
    with mock.patch("urllib.request.urlopen", side_effect=OSError):
        assert breach_count("whatever") is None
        BreachedPasswordValidator().validate("whatever unbreached")  # service down: other checks still apply


def test_practice_switcher(client: Client, make_practice: Any) -> None:
    a = make_practice("Alpha")
    b = make_practice("Bravo")
    add_member(b.practice, a.user.email, a.user.full_name, Role.PRACTITIONER)
    c = login(client, a)
    page = c.get("/desk/switch/").content.decode()
    assert "Alpha" in page and "Bravo" in page
    r = c.post("/desk/switch/", {"practice": str(b.practice.public_id)})
    assert r.status_code == 302
    assert "Bravo" in c.get("/desk/").content.decode()


def test_desk_auto_selects_single_practice(client: Client, make_practice: Any) -> None:
    a = make_practice("Solo Only")
    c = login(client, a)
    s = c.session
    del s["pd_practice_id"]
    s.save()
    assert c.get("/desk/").url == "/desk/"
    assert "Solo Only" in c.get("/desk/").content.decode()


def test_account_security_page(client: Client, make_practice: Any) -> None:
    a = make_practice()
    assert "Authenticator app" in login(client, a).get("/accounts/security/").content.decode()


def test_unused_actor_context() -> None:
    from core.context import actor_context, current_actor

    with actor_context(Actor(kind="job", label="x")):
        assert current_actor().kind == "job"
    assert current_actor().kind == "anonymous"
