from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.core.management import call_command
from django.test import Client

from accounts.models import User
from core.context import Actor, tenant_context
from core.crypto import clear_key_cache
from notifications.providers import MemoryProvider
from platform_admin.models import LegalAcceptance, LegalDocument
from practices.models import Practice
from staff.models import Membership
from staff.permissions import Role
from subscriptions.models import Plan

TEST_PASSWORD = "correct horse battery staple 42"


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup: Any, django_db_blocker: Any) -> None:
    with django_db_blocker.unblock():
        from core.management.commands.deploy_database import Command

        cmd = Command()
        cmd.ensure_app_role("pd_app", "test-app-only")
        cmd.apply_grants("pd_app")
        call_command("createcachetable", verbosity=0)
        cmd.apply_grants("pd_app")


@pytest.fixture(autouse=True)
def _clean_state(settings: Any, tmp_path: Any) -> Iterator[None]:
    from core.storage import get_immutable_store

    settings.LOCAL_STORAGE_DIR = tmp_path / "storage"
    get_immutable_store.cache_clear()
    MemoryProvider.outbox.clear()
    clear_key_cache()
    from django.core.cache import cache

    yield
    with contextlib.suppress(Exception):  # cache table may be gone after a transactional test
        cache.clear()


@pytest.fixture
def plans(db: Any) -> dict[str, Plan]:
    call_command("load_launch_data", verbosity=0)
    return {p.code: p for p in Plan.objects.all()}


@dataclass
class Staff:
    user: User
    membership: Membership
    practice: Practice


def add_mfa(user: User) -> None:
    TOTP.activate(user, generate_totp_secret())


def make_user(email: str, name: str, *, mfa: bool = True, accept_legal: bool = True) -> User:
    user = User.objects.create_user(email, TEST_PASSWORD, full_name=name)
    EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
    if mfa:
        add_mfa(user)
    if accept_legal:
        doc = LegalDocument.objects.filter(is_current=True, kind="confidentiality").first()
        if doc:
            LegalAcceptance.objects.create(user=user, document=doc)
    return user


@pytest.fixture
def make_practice(plans: dict[str, Plan]) -> Callable[..., Staff]:
    counter = {"n": 0}

    def factory(name: str = "", plan: str = "practice", owner_practises: bool = True) -> Staff:
        counter["n"] += 1
        n = counter["n"]
        practice = Practice.objects.create(name=name or f"Practice {n}", slug=f"practice-{n}", plan=plans[plan])
        owner = make_user(f"owner{n}.person@example.co.za", f"Owner Person{n}")
        with tenant_context(practice.pk, actor=Actor(kind="system")):
            m = Membership.objects.create(user=owner, role=Role.OWNER, owner_practises=owner_practises)
        return Staff(owner, m, practice)

    return factory


def add_member(practice: Practice, email: str, name: str, role: str, **kw: Any) -> Staff:
    user = User.objects.filter(email=email).first() or make_user(email, name)
    with tenant_context(practice.pk, actor=Actor(kind="system")):
        m = Membership.objects.create(user=user, role=role, **kw)
    return Staff(user, m, practice)


def login(client: Client, staff: Staff, *, fresh_mfa: bool = True) -> Client:
    client.force_login(staff.user, backend="django.contrib.auth.backends.ModelBackend")
    session = client.session
    session["pd_practice_id"] = staff.practice.pk
    session["pd_started"] = time.time()
    session["pd_last_seen"] = time.time()
    records = [{"method": "password", "at": time.time()}]
    if fresh_mfa:
        records.append({"method": "mfa", "type": "totp", "at": time.time()})
    session["account_authentication_methods"] = records
    session["account_authentication_methods_user"] = str(staff.user.pk)
    session.save()
    return client


@dataclass
class Ready:
    owner: Staff
    practice: Practice
    practitioner: Any
    service: Any
    host: str


def make_ready(factory: Callable[..., Staff], plan: str = "solo", slug_host: str = "") -> Ready:
    """A published practice with a verified practitioner, one service and hours every day 08:00-17:00."""
    import datetime as dt

    from django.utils import timezone

    from practices.models import AvailabilityRule, PracticeHost, PractitionerProfile, RegistrationCheck, Service

    owner = factory(plan=plan)
    practice = owner.practice
    practice.published_at = timezone.now()
    practice.phone, practice.address, practice.email = "0115550000", "1 Main Rd", "rooms@example.co.za"
    practice.mode = "both"
    practice.save()
    host = slug_host or f"{practice.slug}.regcdigital.co.za"
    PracticeHost.objects.create(practice=practice, hostname=host, kind="regc", verified_at=timezone.now())
    with tenant_context(practice.pk, actor=Actor(kind="system")):
        prof = PractitionerProfile.objects.create(
            membership=owner.membership,
            registered_name="Owner Person",
            registration_number="MP0000001",
            profession="Medical practitioner",
        )
        RegistrationCheck.objects.create(
            practitioner=prof,
            status="verified",
            identity_confirmed=True,
            evidence="test",
            next_check_due=timezone.localdate() + dt.timedelta(days=90),
        )
        Membership.objects.filter(pk=owner.membership.pk).update(is_registered_practitioner=True)
        owner.membership.is_registered_practitioner = True
        svc = Service.objects.create(name="Consultation", duration_minutes=30, price="550.00", visit_type="both")
        svc.practitioners.add(prof)
        for wd in range(7):
            AvailabilityRule.objects.create(practitioner=prof, weekday=wd, start=dt.time(8), end=dt.time(17))
    return Ready(owner, practice, prof, svc, host)


@pytest.fixture
def ready(make_practice: Callable[..., Staff]) -> Ready:
    return make_ready(make_practice)
