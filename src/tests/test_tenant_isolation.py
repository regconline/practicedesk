"""Phase 1 exit check: a user from Practice A cannot reach anything in Practice B.

Isolation is tested at three levels: the pages, the Django layer and PostgreSQL row-level
security using the real non-owner app role, as the app connects in production.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from django.apps import apps
from django.conf import settings
from django.db import connection
from django.test import Client

from audit.models import AuditEvent
from audit.services import record
from core.context import Actor, NoPracticeContextError, tenant_context
from core.models import TenantModel
from staff.models import Invitation, Membership
from staff.permissions import Role
from staff.services import invite
from tests.conftest import Staff, add_member, login

pytestmark = pytest.mark.django_db


@pytest.fixture
def two(make_practice: Any) -> tuple[Staff, Staff]:
    a = make_practice("Alpha Clinic")
    b = make_practice("Bravo Rooms")
    return a, b


def _seed_b(b: Staff) -> dict[str, Any]:
    nurse = add_member(b.practice, "nora.bravo@example.co.za", "Nora Bravo", Role.NURSE)
    with tenant_context(b.practice.pk, user_id=b.user.pk, actor=Actor(kind="user", user_id=b.user.pk)):
        inv, _ = invite(
            practice=b.practice,
            inviter=b.user,
            email="rita.reception@example.co.za",
            full_name="Rita Reception",
            role=Role.RECEPTION,
        )
        record("test.bravo_secret_event")
    return {"membership": nurse.membership, "invitation": inv}


# ---------- Pages ----------


def test_staff_list_shows_only_own_practice(client: Client, two: tuple[Staff, Staff]) -> None:
    a, b = two
    _seed_b(b)
    body = login(client, a).get("/desk/staff/").content.decode()
    assert "Owner Person1" in body
    assert "Nora Bravo" not in body and "Owner Person2" not in body and "Rita Reception" not in body


@pytest.mark.parametrize(
    ("url", "data"),
    [
        ("/desk/staff/{m}/role/", {"role": "reception"}),
        ("/desk/staff/{m}/remove/", {"reason": "test"}),
        ("/desk/staff/invitations/{i}/cancel/", {}),
    ],
)
def test_cannot_change_other_practice_records(
    client: Client, two: tuple[Staff, Staff], url: str, data: dict[str, str]
) -> None:
    a, b = two
    seeded = _seed_b(b)
    target = url.format(m=seeded["membership"].public_id, i=seeded["invitation"].public_id)
    response = login(client, a).post(target, data)
    assert response.status_code == 404
    with tenant_context(b.practice.pk):
        m = Membership.objects.get(pk=seeded["membership"].pk)
        assert m.role == Role.NURSE and m.status == Membership.Status.ACTIVE
        assert Invitation.objects.get(pk=seeded["invitation"].pk).revoked_at is None


def test_audit_log_search_and_export_exclude_other_practice(client: Client, two: tuple[Staff, Staff]) -> None:
    a, b = two
    _seed_b(b)
    c = login(client, a)
    assert "test.bravo_secret_event" not in c.get("/desk/audit/?action=test.").content.decode()
    export = b"".join(c.get("/desk/audit/export.csv").streaming_content).decode()  # type: ignore[attr-defined]
    assert "test.bravo_secret_event" not in export
    assert "staff.invited" not in export  # B's invitation event


def test_cannot_switch_into_practice_without_membership(client: Client, two: tuple[Staff, Staff]) -> None:
    a, b = two
    response = login(client, a).post("/desk/switch/", {"practice": str(b.practice.public_id)})
    assert response.status_code == 403


def test_forged_session_practice_gives_nothing(client: Client, two: tuple[Staff, Staff]) -> None:
    a, b = two
    c = login(client, a)
    session = c.session
    session["pd_practice_id"] = b.practice.pk  # tampered: not a member of B
    session.save()
    response = c.get("/desk/staff/")
    assert response.status_code == 302 and response.url.endswith("/desk/switch/")


def test_mfa_reset_of_other_practice_not_found(client: Client, two: tuple[Staff, Staff]) -> None:
    from accounts.models import MfaReset

    a, b = two
    seeded = _seed_b(b)
    reset = MfaReset.objects.create(
        user=seeded["membership"].user, practice=b.practice, reason="lost", requested_by=b.user
    )
    response = login(client, a).post(
        f"/desk/staff/mfa-resets/{reset.public_id}/", {"decision": "approve", "confirmed_identity": "on"}
    )
    assert response.status_code == 404
    reset.refresh_from_db()
    assert reset.status == MfaReset.Status.PENDING


# ---------- Django layer ----------


def test_tenant_manager_fails_closed_without_context(two: tuple[Staff, Staff]) -> None:
    with pytest.raises(NoPracticeContextError):
        list(Membership.objects.all())


def test_tenant_manager_filters_by_practice(two: tuple[Staff, Staff]) -> None:
    a, b = two
    _seed_b(b)
    with tenant_context(a.practice.pk):
        assert {m.practice_id for m in Membership.objects.all()} == {a.practice.pk}
        assert not Membership.objects.filter(public_id=b.membership.public_id).exists()
        assert not Invitation.objects.exists()


def test_cannot_save_record_into_other_practice(two: tuple[Staff, Staff]) -> None:
    a, b = two
    with tenant_context(a.practice.pk):
        m = Membership(user=a.user, role=Role.NURSE)
        m.practice_id = b.practice.pk
        with pytest.raises(PermissionError):
            m.save()


def test_unscoped_manager_still_limited_by_rls(two: tuple[Staff, Staff]) -> None:
    a, _ = two
    with tenant_context(a.practice.pk):
        practice_ids = set(Membership.unscoped.values_list("practice_id", flat=True))
    assert practice_ids == {a.practice.pk}


def test_every_tenant_table_has_forced_rls(db: Any) -> None:
    tables = [m._meta.db_table for m in apps.get_models() if issubclass(m, TenantModel)] + ["audit_auditevent"]
    with connection.cursor() as cur:
        cur.execute(
            "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = ANY(%s)", [tables]
        )
        rows = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
    assert set(rows) == set(tables)
    assert all(enabled and forced for enabled, forced in rows.values()), rows


# ---------- PostgreSQL, as the real app role ----------


@pytest.fixture
def app_conn(transactional_db: Any) -> Iterator[psycopg.Connection[Any]]:
    params = settings.DATABASES["default"]
    conn = psycopg.connect(
        dbname=connection.settings_dict["NAME"],
        user="pd_app",
        password="test-app-only",
        host=params["HOST"],
        port=params["PORT"],
    )
    try:
        yield conn
    finally:
        conn.close()


@pytest.fixture
def committed_two(transactional_db: Any) -> Iterator[tuple[Staff, Staff]]:
    from django.core.management import call_command

    from practices.models import Practice
    from subscriptions.models import Plan
    from tests.conftest import make_user

    call_command("load_launch_data", verbosity=0)
    plan = Plan.objects.get(code="practice")
    out = []
    for n in (1, 2):
        p = Practice.objects.create(name=f"P{n}", slug=f"rls-{n}", plan=plan)
        u = make_user(f"rls.owner{n}@example.co.za", f"Rls Owner{n}", mfa=False, accept_legal=False)
        with tenant_context(p.pk):
            m = Membership.objects.create(user=u, role=Role.OWNER)
            record("rls.test")
        out.append(Staff(u, m, p))
    yield out[0], out[1]


def _as_app(conn: psycopg.Connection[Any], practice_id: int | None, sql: str, params: tuple[Any, ...] = ()) -> Any:
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("SELECT set_config('app.practice_id', %s, true)", ["" if practice_id is None else str(practice_id)])
        cur.execute(sql, params)
        return cur.fetchall() if cur.description else cur.rowcount


def test_app_role_is_not_owner_and_cannot_bypass(app_conn: psycopg.Connection[Any]) -> None:
    with app_conn.cursor() as cur:
        cur.execute("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        assert cur.fetchone() == (False, False)
        cur.execute("SELECT count(*) FROM pg_tables WHERE schemaname = 'public' AND tableowner = current_user")
        assert cur.fetchone() == (0,)


def test_rls_read_list_search(app_conn: psycopg.Connection[Any], committed_two: tuple[Staff, Staff]) -> None:
    a, b = committed_two
    rows = _as_app(app_conn, a.practice.pk, "SELECT DISTINCT practice_id FROM staff_membership")
    assert rows == [(a.practice.pk,)]
    found = _as_app(
        app_conn, a.practice.pk, "SELECT id FROM staff_membership WHERE public_id = %s", (b.membership.public_id,)
    )
    assert found == []
    assert _as_app(app_conn, None, "SELECT id FROM staff_membership") == []
    audit = _as_app(
        app_conn, a.practice.pk, "SELECT DISTINCT practice_id FROM audit_auditevent WHERE practice_id IS NOT NULL"
    )
    assert audit == [(a.practice.pk,)]


def test_rls_change_delete_insert(app_conn: psycopg.Connection[Any], committed_two: tuple[Staff, Staff]) -> None:
    a, b = committed_two
    assert (
        _as_app(app_conn, a.practice.pk, "UPDATE staff_membership SET role = 'nurse' WHERE id = %s", (b.membership.pk,))
        == 0
    )
    assert _as_app(app_conn, a.practice.pk, "DELETE FROM staff_membership WHERE id = %s", (b.membership.pk,)) == 0
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _as_app(
            app_conn,
            a.practice.pk,
            "UPDATE staff_membership SET practice_id = %s WHERE id = %s",
            (b.practice.pk, a.membership.pk),
        )
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _as_app(
            app_conn,
            a.practice.pk,
            "INSERT INTO staff_permissionset (public_id, practice_id, name, capabilities, created_at) "
            "VALUES (gen_random_uuid(), %s, 'x', '{}', now())",
            (b.practice.pk,),
        )


def test_audit_is_append_only_for_app_role(
    app_conn: psycopg.Connection[Any], committed_two: tuple[Staff, Staff]
) -> None:
    a, _ = committed_two
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _as_app(app_conn, a.practice.pk, "UPDATE audit_auditevent SET action = 'x'")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _as_app(app_conn, a.practice.pk, "DELETE FROM audit_auditevent")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _as_app(app_conn, a.practice.pk, "TRUNCATE audit_auditevent")


def test_audit_append_only_even_for_owner(committed_two: tuple[Staff, Staff]) -> None:
    """The owner role (used for migrations) is also refused: no UPDATE/DELETE policy exists under FORCE RLS."""
    from audit.services import verify_chain

    a, _ = committed_two
    with tenant_context(a.practice.pk):
        assert AuditEvent.objects.filter(practice_id=a.practice.pk).update(action="tampered") == 0
        assert AuditEvent.objects.filter(practice_id=a.practice.pk).delete()[0] == 0
        assert verify_chain(a.practice.pk).ok
