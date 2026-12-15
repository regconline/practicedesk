"""Writing and checking the audit trail.

``record`` must succeed before a protected action completes: if the entry cannot be written,
it raises AuditWriteError and the caller refuses the action (spec Part 10, control 6).
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from django.db import DatabaseError, models, transaction
from django.utils import timezone

from audit.models import AuditEvent, ChainHead, Checkpoint
from core.context import Actor, current_actor, current_practice_id

logger = logging.getLogger(__name__)

GENESIS = "0" * 64

# Keys that may never appear in details: clinical text and direct identifiers.
FORBIDDEN_DETAIL_KEYS = frozenset({"note", "notes", "diagnosis", "text", "body", "id_number", "password", "token"})


class AuditWriteError(RuntimeError):
    pass


class _Unset:
    """Marker: use the practice from the current context."""


UNSET = _Unset()


def _canonical(event: dict[str, Any]) -> str:
    def default(o: Any) -> str:
        if isinstance(o, datetime | date):
            return o.isoformat()
        return str(o)

    return json.dumps(event, sort_keys=True, separators=(",", ":"), default=default, ensure_ascii=False)


def _hash(prev_hash: str, canonical: str) -> str:
    return hashlib.sha256(f"{prev_hash}\n{canonical}".encode()).hexdigest()


HASHED_FIELDS = (
    "practice_id",
    "chain_key",
    "seq",
    "occurred_at",
    "actor_kind",
    "actor_user_id",
    "actor_label",
    "role",
    "action",
    "result",
    "target_type",
    "target_id",
    "patient_ref",
    "document_version",
    "ip",
    "device",
    "session_ref",
    "reason",
    "details",
)


def _event_dict(e: AuditEvent) -> dict[str, Any]:
    d = {f: getattr(e, f) for f in HASHED_FIELDS}
    d["occurred_at"] = e.occurred_at.astimezone(UTC).isoformat()
    d["patient_ref"] = str(e.patient_ref) if e.patient_ref else None
    return d


def record(
    action: str,
    *,
    result: str = AuditEvent.Result.SUCCESS,
    target_type: str = "",
    target_id: object = "",
    patient_ref: object = None,
    document_version: int | None = None,
    reason: str = "",
    role: str = "",
    details: dict[str, Any] | None = None,
    actor: Actor | None = None,
    practice_id: int | _Unset | None = UNSET,
) -> AuditEvent:
    details = dict(details or {})
    bad = FORBIDDEN_DETAIL_KEYS.intersection(k.lower() for k in details)
    if bad:
        raise ValueError(f"Audit details may not contain {sorted(bad)}.")
    actor = actor or current_actor()
    pid = current_practice_id() if isinstance(practice_id, _Unset) else practice_id
    chain_key = pid or 0
    try:
        with transaction.atomic():
            ChainHead.objects.get_or_create(chain_key=chain_key, defaults={"seq": 0, "last_hash": GENESIS})
            head = ChainHead.objects.select_for_update().get(chain_key=chain_key)
            event = AuditEvent(
                practice_id=pid,
                chain_key=chain_key,
                seq=head.seq + 1,
                occurred_at=timezone.now(),
                actor_kind=actor.kind,
                actor_user_id=actor.user_id,
                actor_label=actor.label[:150],
                role=role,
                action=action,
                result=result,
                target_type=target_type,
                target_id=str(target_id or "")[:64],
                patient_ref=patient_ref,  # type: ignore[misc]
                document_version=document_version,
                ip=actor.ip or None,
                device=actor.device[:200],
                session_ref=hashlib.sha256(actor.session_key.encode()).hexdigest()[:16] if actor.session_key else "",
                reason=reason,
                details=details,
                prev_hash=head.last_hash,
            )
            event.hash = _hash(head.last_hash, _canonical(_event_dict(event)))
            _insert(event)
            head.seq = event.seq
            head.last_hash = event.hash
            head.save(update_fields=["seq", "last_hash"])
            return event
    except DatabaseError as exc:
        logger.error("Audit write failed for action %s", action)
        raise AuditWriteError("The audit log could not be written, so the action was refused.") from exc


def _insert(event: AuditEvent) -> None:
    """Plain INSERT without RETURNING: platform events (no practice) are insertable but not readable
    by the app role, and PostgreSQL applies the read policy to RETURNING."""
    from django.db import connection

    columns = [*HASHED_FIELDS, "prev_hash", "hash"]
    values = []
    for name in columns:
        field = AuditEvent._meta.get_field(name)
        if not isinstance(field, models.Field):
            raise TypeError(name)
        values.append(field.get_db_prep_save(getattr(event, name), connection))
    sql = "INSERT INTO audit_auditevent ({}) VALUES ({})".format(  # noqa: S608  # nosec B608
        ", ".join(columns), ", ".join(["%s"] * len(columns))
    )
    with connection.cursor() as cur:
        cur.execute(sql, values)


@dataclass
class ChainReport:
    chain_key: int
    checked: int
    ok: bool
    first_bad_seq: int | None = None


def verify_chain(chain_key: int, events: Iterable[AuditEvent] | None = None) -> ChainReport:
    """Recompute every link. Must run where the chain's rows are visible (its practice context)."""
    prev = GENESIS
    expected_seq = 1
    count = 0
    if events is None:
        events = AuditEvent.objects.filter(chain_key=chain_key).order_by("seq").iterator()
    for e in events:
        if e.seq != expected_seq or e.prev_hash != prev or _hash(prev, _canonical(_event_dict(e))) != e.hash:
            return ChainReport(chain_key, count, False, e.seq)
        prev = e.hash
        expected_seq += 1
        count += 1
    head = ChainHead.objects.filter(chain_key=chain_key).first()
    if head and (head.seq != count or (count and head.last_hash != prev)):
        return ChainReport(chain_key, count, False, count + 1)
    return ChainReport(chain_key, count, True)


def write_checkpoint(chain_key: int, day: date) -> Checkpoint | None:
    """Sign today's chain head and store it in write-once storage."""
    from core.keys import get_key_provider
    from core.storage import AlreadyExistsError, get_immutable_store

    head = ChainHead.objects.filter(chain_key=chain_key).first()
    if head is None or head.seq == 0:
        return None
    existing = Checkpoint.objects.filter(chain_key=chain_key, day=day).first()
    if existing:
        return existing
    payload = _canonical({"chain_key": chain_key, "seq": head.seq, "hash": head.last_hash, "day": day.isoformat()})
    signature, key_id = get_key_provider().sign(payload.encode())
    name = f"chain-{chain_key}/{day.isoformat()}.json"
    document = _canonical({"payload": json.loads(payload), "signature": signature, "key_id": key_id})
    store = get_immutable_store()
    try:
        store.put(name, document.encode())
    except AlreadyExistsError:
        # Written by an earlier run whose database commit failed. Reuse it only if it says the same thing.
        stored = json.loads(store.get(name))
        if _canonical(stored["payload"]) != payload:
            logger.critical("Audit checkpoint %s differs from the chain head", name)
            raise
        signature, key_id = stored["signature"], stored["key_id"]
    return Checkpoint.objects.create(
        chain_key=chain_key,
        seq=head.seq,
        hash=head.last_hash,
        day=day,
        signature=signature,
        key_id=key_id,
        storage_name=name,
    )


def verify_checkpoint(cp: Checkpoint) -> bool:
    from core.keys import get_key_provider

    payload = _canonical({"chain_key": cp.chain_key, "seq": cp.seq, "hash": cp.hash, "day": cp.day.isoformat()})
    if not get_key_provider().verify(payload.encode(), cp.signature, cp.key_id):
        return False
    event = AuditEvent.objects.filter(chain_key=cp.chain_key, seq=cp.seq).first()
    return event is not None and event.hash == cp.hash
