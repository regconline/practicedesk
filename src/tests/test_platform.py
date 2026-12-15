"""Encryption, audit chain, checkpoints, pricing, hosts, headers, outbox, console and deployment."""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any
from unittest import mock

import pytest
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.management import call_command
from django.db import connection
from django.test import Client
from django.utils import timezone

from audit.models import AuditEvent, ChainHead, Checkpoint
from audit.services import AuditWriteError, record, verify_chain, verify_checkpoint, write_checkpoint
from core.context import Actor, platform_audit_context, tenant_context
from core.crypto import (
    DecryptionError,
    blind_index,
    clear_key_cache,
    decrypt,
    encrypt,
    rewrap_all_data_keys,
    rotate_practice_key,
)
from core.keys import LocalKeyProvider, get_key_provider
from notifications.models import OutboxMessage
from notifications.providers import AcsEmailProvider, Email, MemoryProvider, NotConnectedProvider, SendError
from notifications.services import queue_email, send_due, send_one
from practices.models import PracticeDataKey, PracticeHost
from subscriptions.models import Plan
from subscriptions.pricing import monthly_fee_cents, with_vat_cents
from tests.conftest import login, make_user

pytestmark = pytest.mark.django_db


# ---------- Encryption ----------


def test_encrypt_roundtrip_and_binding(make_practice: Any) -> None:
    a = make_practice()
    b = make_practice()
    with tenant_context(a.practice.pk):
        token = encrypt("8001015009087", purpose="patients.patient.id_number")
        assert token.startswith(f"pd1:p{a.practice.pk}:1:")
        assert "8001015009087" not in token
        assert decrypt(token, purpose="patients.patient.id_number") == "8001015009087"
        with pytest.raises(DecryptionError):
            decrypt(token, purpose="patients.patient.passport")  # moved to another column
        tampered = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
        with pytest.raises(DecryptionError):
            decrypt(tampered, purpose="patients.patient.id_number")
        with pytest.raises(DecryptionError):
            decrypt("not-a-token", purpose="x")
    with tenant_context(b.practice.pk), pytest.raises(DecryptionError, match="another practice"):
        decrypt(token, purpose="patients.patient.id_number")


def test_data_key_is_wrapped_never_plain(make_practice: Any) -> None:
    a = make_practice()
    with tenant_context(a.practice.pk):
        encrypt("x", purpose="t")
        key = PracticeDataKey.objects.get()
        assert key.kek_id == "local" and len(bytes(key.wrapped_key)) == 40  # AES key wrap of 32 bytes


def test_blind_index_is_per_practice(make_practice: Any) -> None:
    a = make_practice()
    b = make_practice()
    with tenant_context(a.practice.pk):
        ia = blind_index("800101 5009 087", purpose="id")
        assert ia == blind_index("8001015009087", purpose="id")
    with tenant_context(b.practice.pk):
        assert blind_index("8001015009087", purpose="id") != ia


def test_key_rotation_and_rewrap(make_practice: Any) -> None:
    a = make_practice()
    with tenant_context(a.practice.pk):
        old = encrypt("secret value", purpose="t")
        assert rotate_practice_key(a.practice.pk) == 2
        clear_key_cache()
        new = encrypt("secret value", purpose="t")
        assert new.startswith(f"pd1:p{a.practice.pk}:2:")
        assert decrypt(old, purpose="t") == "secret value"  # retired keys still decrypt old values
    assert rewrap_all_data_keys() >= 2
    with tenant_context(a.practice.pk):
        assert decrypt(new, purpose="t") == "secret value"


def test_rotation_needs_context(make_practice: Any) -> None:
    a = make_practice()
    with pytest.raises(RuntimeError):
        rotate_practice_key(a.practice.pk)


def test_local_key_provider_refused_when_deployed(settings: Any) -> None:
    settings.IS_DEPLOYED = True
    settings.KEY_PROVIDER = "local"
    get_key_provider.cache_clear()
    try:
        with pytest.raises(ImproperlyConfigured):
            get_key_provider()
        settings.KEY_PROVIDER = "azure"
        settings.AZURE_KEY_VAULT_URL = ""
        with pytest.raises(ImproperlyConfigured):
            get_key_provider()
        settings.KEY_PROVIDER = "other"
        with pytest.raises(ImproperlyConfigured):
            get_key_provider()
    finally:
        get_key_provider.cache_clear()


def test_local_provider_sign_verify() -> None:
    p = LocalKeyProvider(b"k" * 32)
    sig, key_id = p.sign(b"hello")
    assert p.verify(b"hello", sig, key_id)
    assert not p.verify(b"hellp", sig, key_id)
    assert not p.verify(b"hello", sig, "other")
    with pytest.raises(ValueError):
        p.unwrap(b"x" * 40, "azure-key")
    with pytest.raises(ImproperlyConfigured):
        LocalKeyProvider(b"short")


# ---------- Audit ----------


def test_audit_chain_verifies_and_detects_tampering(make_practice: Any) -> None:
    a = make_practice()
    with tenant_context(a.practice.pk, actor=Actor(kind="user", user_id=a.user.pk, label="Owner")):
        for n in range(5):
            record("test.event", details={"n": n})
        report = verify_chain(a.practice.pk)
        assert report.ok and report.checked == 5
        events = list(AuditEvent.objects.filter(chain_key=a.practice.pk).order_by("seq"))
        events[2].details = {"n": 99}  # simulated edit by someone with database access
        bad = verify_chain(a.practice.pk, events)
        assert not bad.ok and bad.first_bad_seq == 3
        events = list(AuditEvent.objects.filter(chain_key=a.practice.pk).order_by("seq"))
        del events[1]  # simulated deletion
        assert not verify_chain(a.practice.pk, events).ok


def test_audit_refuses_clinical_details() -> None:
    with pytest.raises(ValueError):
        record("x", details={"diagnosis": "flu"}, practice_id=None)


def test_audit_write_failure_refuses_action(make_practice: Any) -> None:
    from django.db import DatabaseError

    a = make_practice()
    with (
        tenant_context(a.practice.pk),
        mock.patch("audit.services._insert", side_effect=DatabaseError("down")),
        pytest.raises(AuditWriteError),
    ):
        record("document.viewed")


def test_platform_events_hidden_without_platform_context(make_practice: Any) -> None:
    record("platform.thing", practice_id=None)
    with tenant_context(None):
        assert not AuditEvent.objects.filter(action="platform.thing").exists()
    with platform_audit_context():
        assert AuditEvent.objects.filter(action="platform.thing").exists()
        assert verify_chain(0).ok


def test_daily_checkpoint_signed_and_write_once(make_practice: Any, settings: Any) -> None:
    from core.storage import get_immutable_store

    a = make_practice()
    with tenant_context(a.practice.pk):
        record("test.one")
        cp = write_checkpoint(a.practice.pk, date(2026, 12, 14))
        assert cp is not None
        assert verify_checkpoint(cp)
        assert write_checkpoint(a.practice.pk, date(2026, 12, 14)) == cp  # once a day
        stored = json.loads(get_immutable_store().get(cp.storage_name))
        assert stored["payload"]["hash"] == cp.hash
        with pytest.raises(Exception):  # noqa: B017 - store refuses overwrite
            get_immutable_store().put(cp.storage_name, b"tampered")
        cp.signature = cp.signature[::-1]
        assert not verify_checkpoint(cp)
    assert write_checkpoint(999999, date(2026, 12, 14)) is None


def test_checkpoint_rows_cannot_be_changed(make_practice: Any) -> None:
    from django.db import DatabaseError, transaction

    a = make_practice()
    with tenant_context(a.practice.pk):
        record("test.one")
        cp = write_checkpoint(a.practice.pk, date(2026, 12, 13))
    assert cp
    with pytest.raises(DatabaseError), transaction.atomic():
        Checkpoint.objects.filter(pk=cp.pk).update(hash="0" * 64)


def test_scheduled_job_writes_checkpoints(make_practice: Any) -> None:
    a = make_practice()
    with tenant_context(a.practice.pk):
        record("test.one")
    call_command("run_scheduled_jobs", verbosity=0)
    assert Checkpoint.objects.filter(chain_key=a.practice.pk, day=timezone.localdate() - timedelta(days=1)).exists()
    assert ChainHead.objects.filter(chain_key=a.practice.pk).exists()


def test_verify_audit_command(make_practice: Any) -> None:
    a = make_practice()
    with tenant_context(a.practice.pk):
        record("test.one")
    call_command("verify_audit", verbosity=0)


# ---------- Pricing (spec sample bills) ----------


def test_sample_bills(plans: dict[str, Plan]) -> None:
    assert monthly_fee_cents(plans["solo"], 80) == 214_900  # R2,149
    assert monthly_fee_cents(plans["practice"], 150) == 450_000  # R4,500
    assert monthly_fee_cents(plans["solo"], 0) == 79_900
    assert monthly_fee_cents(plans["solo"], 50) == 79_900
    assert monthly_fee_cents(plans["solo"], 10_000) == 375_000  # cap
    assert monthly_fee_cents(plans["practice"], 51) == 375_000
    assert monthly_fee_cents(plans["practice"], 10_000) == 675_000
    assert with_vat_cents(plans["solo"], 79_900) == 79_900  # no VAT added
    with pytest.raises(ValueError):
        monthly_fee_cents(plans["group"], 10)
    with pytest.raises(ValueError):
        monthly_fee_cents(plans["solo"], -1)


def test_prices_come_from_admin_rows(plans: dict[str, Plan]) -> None:
    solo = plans["solo"]
    solo.extra_consultation_cents = 5000
    solo.save()
    assert monthly_fee_cents(solo, 51) == 84_900
    solo.bands.all().delete()
    with pytest.raises(ValueError):
        monthly_fee_cents(solo, 1)


# ---------- Hosts, headers, health ----------


def test_healthz() -> None:
    r = Client(HTTP_HOST="10.0.0.5").get("/healthz")
    assert r.status_code == 200 and r.content == b"ok"


def test_healthz_reports_database_down() -> None:
    with mock.patch("core.middleware.connection.cursor", side_effect=Exception("down")):
        assert Client().get("/healthz").status_code == 503


def test_unknown_host_rejected() -> None:
    assert Client(HTTP_HOST="evil.example.com").get("/desk/").status_code == 400


def test_booking_host_serves_no_staff_pages(make_practice: Any) -> None:
    a = make_practice()
    PracticeHost.objects.create(
        practice=a.practice, hostname="Book.DrExample.co.za.", kind="custom", verified_at=timezone.now()
    )
    assert PracticeHost.objects.get().hostname == "book.drexample.co.za"
    c = Client(HTTP_HOST="book.drexample.co.za")
    assert c.get("/desk/").status_code == 404
    assert c.get("/accounts/login/").status_code == 404
    PracticeHost.objects.create(practice=a.practice, hostname="unverified.example.co.za", kind="custom")
    assert Client(HTTP_HOST="unverified.example.co.za").get("/").status_code == 400


def test_security_headers(client: Client, make_practice: Any) -> None:
    r = login(client, make_practice()).get("/desk/")
    csp = r["Content-Security-Policy"]
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "unsafe-inline" not in csp
    assert r["X-Frame-Options"] == "DENY"
    assert r["Cache-Control"] == "no-store"
    assert r["Referrer-Policy"] == "same-origin"


def test_login_page_renders() -> None:
    body = Client().get("/accounts/login/").content.decode()
    assert "Sign in with a passkey" in body and "Lost your authenticator" in body
    assert "sign up" not in body.lower()


def test_error_pages(client: Client) -> None:
    from django.test import RequestFactory

    from core.views import csrf_failure, not_found, permission_denied, server_error

    rf = RequestFactory().get("/")
    rf.user = mock.MagicMock(is_authenticated=False)  # type: ignore[attr-defined]
    assert server_error(rf).status_code == 500
    assert not_found(rf).status_code == 404
    assert permission_denied(rf).status_code == 403
    assert csrf_failure(rf).status_code == 403


def test_log_redaction() -> None:
    from core.logging import redact

    text = redact("user a.b@example.co.za id 8001015009087 phone 0821234567 token=abc123")
    assert (
        "example.co.za" not in text
        and "8001015009087" not in text
        and "0821234567" not in text
        and "abc123" not in text
    )


def test_tenant_router() -> None:
    from accounts.models import User
    from core.routing import TenantDatabaseRouter
    from staff.models import Membership

    router = TenantDatabaseRouter()
    assert router.db_for_read(User) is None
    assert router.db_for_write(Membership) is None
    assert router.allow_relation(None, None) is None
    assert router.allow_migrate("default", "staff") is None


# ---------- Outbox ----------


def test_outbox_retries_then_gives_up(db: Any, django_capture_on_commit_callbacks: Any) -> None:
    msg = queue_email(to="a.b@example.co.za", subject="Hi", text="Body", urgent=False)
    with mock.patch.object(MemoryProvider, "send", side_effect=SendError("boom")):
        assert not send_one(msg.pk)
        msg.refresh_from_db()
        assert msg.status == OutboxMessage.Status.FAILED and msg.attempts == 1
        OutboxMessage.objects.filter(pk=msg.pk).update(attempts=7)
        send_one(msg.pk)
    msg.refresh_from_db()
    assert msg.status == OutboxMessage.Status.DEAD
    assert not send_one(msg.pk)  # never sent twice or after giving up


def test_outbox_sends_due(db: Any) -> None:
    queue_email(to="a.b@example.co.za", subject="One", text="1", urgent=False)
    queue_email(to="c.d@example.co.za", subject="Two", text="2", urgent=False)
    assert send_due() == 2
    assert send_due() == 0
    with pytest.raises(ValueError):
        queue_email(to="x@example.co.za", subject="none")


def test_not_connected_email_is_visible(db: Any) -> None:
    from notifications import providers

    providers.get_email_provider.cache_clear()
    with mock.patch("notifications.services.get_email_provider", return_value=NotConnectedProvider()):
        msg = queue_email(to="a.b@example.co.za", subject="Hi", text="Body", urgent=False)
        assert not send_one(msg.pk)
    msg.refresh_from_db()
    assert msg.status == OutboxMessage.Status.PENDING and "not connected" in msg.last_error
    with pytest.raises(SendError):
        NotConnectedProvider().send(Email("a", "b", "c"))


def test_email_provider_selection(settings: Any) -> None:
    from notifications import providers

    for name, expected in [("console", "console"), ("memory", "memory"), ("", "none"), ("acs", "none")]:
        settings.EMAIL_PROVIDER = name
        settings.ACS_EMAIL_ENDPOINT = ""
        providers.get_email_provider.cache_clear()
        assert providers.get_email_provider().name == expected
    settings.EMAIL_PROVIDER = "acs"
    settings.ACS_EMAIL_ENDPOINT = "https://pd.africa.communication.azure.com"
    providers.get_email_provider.cache_clear()
    assert providers.get_email_provider().name == "acs"
    settings.EMAIL_PROVIDER = "memory"
    providers.get_email_provider.cache_clear()


def test_console_provider(capsys: Any) -> None:
    from notifications.providers import ConsoleProvider

    ConsoleProvider().send(Email("a@b.co.za", "Subject", "Text"))
    assert "Subject" in capsys.readouterr().out


def test_acs_provider_request() -> None:
    p = AcsEmailProvider("https://pd.africa.communication.azure.com/", "no-reply@regcdigital.co.za")
    resp = mock.MagicMock()
    resp.__enter__.return_value.headers = {"operation-location": "op-1"}
    with (
        mock.patch.object(p, "_token", return_value="t"),
        mock.patch("urllib.request.urlopen", return_value=resp) as op,
    ):
        assert p.send(Email("a@b.co.za", "S", "T", "<p>T</p>")) == "op-1"
        body = json.loads(op.call_args[0][0].data)
        assert body["userEngagementTrackingDisabled"] is True and body["content"]["html"] == "<p>T</p>"
    with (
        mock.patch.object(p, "_token", return_value="t"),
        mock.patch("urllib.request.urlopen", side_effect=OSError),
        pytest.raises(SendError),
    ):
        p.send(Email("a@b.co.za", "S", "T"))
    with pytest.raises(SendError):
        AcsEmailProvider("http://insecure", "x@y.z").send(Email("a", "b", "c"))


def test_django_mail_goes_to_outbox(db: Any, settings: Any) -> None:
    from django.core.mail import EmailMultiAlternatives

    settings.EMAIL_BACKEND = "notifications.email_backend.OutboxEmailBackend"

    m = EmailMultiAlternatives("Reset", "text", to=["a.b@example.co.za"])
    m.attach_alternative("<b>html</b>", "text/html")
    assert m.send() == 1
    assert OutboxMessage.objects.get().body_html == "<b>html</b>"


# ---------- RegC console and practice creation ----------


def test_console_needs_regc_admin_with_fresh_mfa(client: Client, make_practice: Any) -> None:
    owner = make_practice()
    c = login(client, owner)
    r = c.get("/regc-console/")
    assert r.status_code == 302 and "login" in r.url
    assert c.get("/regc-console/login/").url.startswith("/accounts/login/")
    admin = make_user("admin.person@regcdigital.co.za", "Admin Person")
    admin.is_staff = admin.is_regc_admin = True
    admin.save()
    from tests.conftest import Staff

    c2 = login(Client(), Staff(admin, owner.membership, owner.practice))
    assert c2.get("/regc-console/").status_code == 200
    assert c2.get("/regc-console/subscriptions/plan/").status_code == 200
    assert c2.get("/regc-console/practices/practice/add/").status_code == 200
    assert c2.get("/regc-console/accounts/mfareset/identity-reset/").status_code == 200


def test_console_creates_practice_and_invites_owner(
    client: Client, make_practice: Any, plans: Any, django_capture_on_commit_callbacks: Any
) -> None:
    owner = make_practice()
    admin = make_user("admin.two@regcdigital.co.za", "Admin Two")
    admin.is_staff = admin.is_regc_admin = True
    admin.save()
    from tests.conftest import Staff

    c = login(client, Staff(admin, owner.membership, owner.practice))
    with django_capture_on_commit_callbacks(execute=True):
        r = c.post(
            "/regc-console/practices/practice/add/",
            {
                "name": "Dr Naidoo Rooms",
                "slug": "dr-naidoo",
                "plan": plans["solo"].pk,
                "owner_name": "Priya Naidoo",
                "owner_email": "priya.naidoo@example.co.za",
                "owner_practises": "on",
            },
        )
    assert r.status_code == 302, r.content.decode()[-3000:]
    assert MemoryProvider.outbox[-1].to == "priya.naidoo@example.co.za"
    from practices.models import Practice

    p = Practice.objects.get(slug="dr-naidoo")
    assert p.status == Practice.Status.TRIAL and p.trial_ends_on == timezone.localdate() + timedelta(days=30)


def test_create_practice_rules(plans: Any, db: Any) -> None:
    from practices.services import create_practice

    admin = make_user("admin.three@regcdigital.co.za", "Admin Three")
    with pytest.raises(ValidationError):
        create_practice(
            name="X",
            slug="admin",
            plan=plans["solo"],
            owner_name="A B",
            owner_email="a.b@x.co.za",
            owner_practises=True,
            created_by=admin,
        )
    plans["solo"].is_active = False
    plans["solo"].save()
    with pytest.raises(ValidationError):
        create_practice(
            name="X",
            slug="new-one",
            plan=plans["solo"],
            owner_name="A B",
            owner_email="a.b@x.co.za",
            owner_practises=True,
            created_by=admin,
        )
    practice, token = create_practice(
        name="Group Co",
        slug="group-co",
        plan=plans["practice"],
        owner_name="Owner Big",
        owner_email="o.big@x.co.za",
        owner_practises=False,
        created_by=admin,
    )
    assert practice.status == "active" and len(token) > 40
    assert practice.shows_powered_by is False
    assert str(practice) == "Group Co"


def test_create_practice_command(plans: Any, db: Any) -> None:
    make_user("admin.cmd@regcdigital.co.za", "Admin Cmd")
    call_command(
        "create_practice",
        "--name",
        "Cmd Clinic",
        "--slug",
        "cmd-clinic",
        "--plan",
        "solo",
        "--owner-name",
        "Cmd Owner",
        "--owner-email",
        "cmd.owner@example.co.za",
        "--created-by",
        "admin.cmd@regcdigital.co.za",
        verbosity=0,
    )
    from practices.models import Practice

    assert Practice.objects.filter(slug="cmd-clinic").exists()


# ---------- Deployment ----------


def test_deploy_database_grants(db: Any) -> None:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT has_table_privilege('pd_app', 'audit_auditevent', 'UPDATE'), "
            "has_table_privilege('pd_app', 'audit_auditevent', 'INSERT'), "
            "has_table_privilege('pd_app', 'staff_membership', 'UPDATE'), "
            "has_table_privilege('pd_app', 'django_migrations', 'INSERT')"
        )
        assert cur.fetchone() == (False, True, True, False)


def test_deploy_database_refuses_bad_settings(monkeypatch: Any, db: Any) -> None:
    from django.core.management.base import CommandError

    monkeypatch.setenv("APP_DB_USER", "Robert'); DROP TABLE x;--")
    with pytest.raises(CommandError):
        call_command("deploy_database")
    monkeypatch.setenv("APP_DB_USER", connection.settings_dict["USER"])
    with pytest.raises(CommandError):
        call_command("deploy_database")


def test_load_launch_data_never_overwrites(plans: Any) -> None:
    solo = plans["solo"]
    solo.name = "Solo (edited)"
    solo.save()
    call_command("load_launch_data", verbosity=0)
    assert Plan.objects.get(code="solo").name == "Solo (edited)"
