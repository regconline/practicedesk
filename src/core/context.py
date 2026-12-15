"""The practice context: which practice the current code is acting for.

Isolation is enforced twice (spec Part 3):
  1. In Django: TenantManager filters every query by the practice in the context variable.
  2. In PostgreSQL: row-level security policies compare each row's practice_id with the
     transaction-local setting ``app.practice_id``. With no context, no practice rows are visible.

The database setting is always set with ``set_config(..., true)``, which lasts only until the
end of the current transaction, so it can never leak into the next request on a pooled connection.
"""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Iterator
from dataclasses import dataclass

from django.db import connections, transaction


@dataclass(frozen=True)
class Actor:
    """Who is acting, for the audit log. Jobs and support staff act under their own identities."""

    kind: str  # "user" | "job" | "support" | "system" | "anonymous"
    user_id: int | None = None
    label: str = ""
    ip: str = ""
    device: str = ""
    session_key: str = ""


_practice_id: contextvars.ContextVar[int | None] = contextvars.ContextVar("practice_id", default=None)
_user_id: contextvars.ContextVar[int | None] = contextvars.ContextVar("user_id", default=None)
_actor: contextvars.ContextVar[Actor] = contextvars.ContextVar(
    "actor",
    default=Actor(kind="anonymous"),  # noqa: B039 - frozen dataclass, immutable
)


class NoPracticeContextError(RuntimeError):
    """Raised when practice-owned data is touched outside a practice context."""


def current_practice_id() -> int | None:
    return _practice_id.get()


def require_practice_id() -> int:
    pid = _practice_id.get()
    if pid is None:
        raise NoPracticeContextError("This operation needs a practice context.")
    return pid


def current_user_id() -> int | None:
    return _user_id.get()


def current_actor() -> Actor:
    return _actor.get()


def _apply_db_settings(using: str = "default") -> None:
    """Write the context into the current transaction. Must be called inside a transaction."""
    connection = connections[using]
    if not connection.in_atomic_block:
        raise RuntimeError("The practice context can only be set inside a transaction.")
    pid = _practice_id.get()
    uid = _user_id.get()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT set_config('app.practice_id', %s, true), set_config('app.user_id', %s, true)",
            ["" if pid is None else str(pid), "" if uid is None else str(uid)],
        )


@contextlib.contextmanager
def tenant_context(
    practice_id: int | None,
    *,
    user_id: int | None = None,
    actor: Actor | None = None,
    using: str = "default",
) -> Iterator[None]:
    """Act for one practice inside a transaction. Restores the previous context on exit.

    Used by the request middleware, scheduled jobs, management commands and tests.
    """
    p_token = _practice_id.set(practice_id)
    u_token = _user_id.set(user_id if user_id is not None else _user_id.get())
    a_token = _actor.set(actor or _actor.get())
    restored = False

    def restore() -> None:
        nonlocal restored
        if not restored:
            _practice_id.reset(p_token)
            _user_id.reset(u_token)
            _actor.reset(a_token)
            restored = True

    try:
        with transaction.atomic(using=using):
            _apply_db_settings(using)
            try:
                yield
            finally:
                restore()
                # Put the outer context back for the rest of an enclosing transaction.
                conn = connections[using]
                if conn.in_atomic_block and not conn.needs_rollback:
                    _apply_db_settings(using)
    finally:
        restore()


@contextlib.contextmanager
def actor_context(actor: Actor, user_id: int | None = None) -> Iterator[None]:
    """Set who is acting without changing the practice (e.g. before a practice is chosen)."""
    a = _actor.set(actor)
    u = _user_id.set(user_id)
    try:
        yield
    finally:
        _actor.reset(a)
        _user_id.reset(u)


@contextlib.contextmanager
def platform_audit_context(using: str = "default") -> Iterator[None]:
    """Let RegC staff and jobs read platform audit events (those with no practice), and nothing more."""
    with transaction.atomic(using=using):
        with connections[using].cursor() as cursor:
            cursor.execute("SELECT set_config('app.platform_audit', 'on', true)")
        try:
            yield
        finally:
            conn = connections[using]
            if not conn.needs_rollback:
                with conn.cursor() as cursor:
                    cursor.execute("SELECT set_config('app.platform_audit', '', true)")
