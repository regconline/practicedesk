"""Field-level encryption with a data key per practice, wrapped by Key Vault (spec Part 3).

Ciphertext format:  pd1:<scope>:<key version>:<base64(nonce + AES-256-GCM ciphertext)>
  scope is "p<practice id>" or "platform".
The associated data binds each value to its scope and field, so a value copied into another
practice's row, or into another column, fails to decrypt instead of leaking.

Unwrapped keys are cached in memory for DATA_KEY_CACHE_SECONDS to stay within the Key Vault allowance.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import threading
import time
import unicodedata
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

from core.context import current_practice_id, require_practice_id
from core.keys import get_key_provider

PREFIX = "pd1"
PLATFORM = "platform"


class DecryptionError(Exception):
    pass


_cache: dict[tuple[str, int], tuple[float, bytes]] = {}
_active: dict[str, tuple[float, int]] = {}
_lock = threading.Lock()


def clear_key_cache() -> None:
    with _lock:
        _cache.clear()
        _active.clear()


def _scope_for(practice_id: int | None) -> str:
    return PLATFORM if practice_id is None else f"p{practice_id}"


def _key_model(scope: str) -> Any:
    if scope == PLATFORM:
        from core.models import PlatformDataKey

        return PlatformDataKey.objects
    from practices.models import PracticeDataKey

    return PracticeDataKey.objects  # filtered to the current practice by TenantManager and RLS


def _create_key(scope: str) -> tuple[int, bytes]:
    manager = _key_model(scope)
    with transaction.atomic():
        current = manager.select_for_update().filter(is_active=True).first()
        if current is not None:
            return current.version, get_key_provider().unwrap(bytes(current.wrapped_key), current.kek_id)
        last = manager.order_by("-version").first()
        version = (last.version + 1) if last else 1
        data_key = AESGCM.generate_key(bit_length=256)
        wrapped, kek_id = get_key_provider().wrap(data_key)
        manager.create(version=version, wrapped_key=wrapped, kek_id=kek_id, is_active=True)
    return version, data_key


def _get_key(scope: str, version: int) -> bytes:
    now = time.monotonic()
    with _lock:
        hit = _cache.get((scope, version))
        if hit and hit[0] > now:
            return hit[1]
    row = _key_model(scope).filter(version=version).first()
    if row is None:
        raise DecryptionError("The key for this value is not available.")
    key = get_key_provider().unwrap(bytes(row.wrapped_key), row.kek_id)
    with _lock:
        _cache[(scope, version)] = (now + settings.DATA_KEY_CACHE_SECONDS, key)
    return key


def _active_key(scope: str) -> tuple[int, bytes]:
    now = time.monotonic()
    with _lock:
        hit = _active.get(scope)
    if hit and hit[0] > now:
        return hit[1], _get_key(scope, hit[1])
    row = _key_model(scope).filter(is_active=True).first()
    if row is None:
        version, key = _create_key(scope)
    else:
        version, key = row.version, _get_key(scope, row.version)
    with _lock:
        _active[scope] = (now + settings.DATA_KEY_CACHE_SECONDS, version)
        _cache[(scope, version)] = (now + settings.DATA_KEY_CACHE_SECONDS, key)
    return version, key


def _aad(scope: str, purpose: str) -> bytes:
    return f"{PREFIX}|{scope}|{purpose}".encode()


def encrypt(plaintext: str, *, purpose: str, platform: bool = False) -> str:
    scope = PLATFORM if platform else _scope_for(require_practice_id())
    version, key = _active_key(scope)
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), _aad(scope, purpose))
    return f"{PREFIX}:{scope}:{version}:{base64.b64encode(nonce + ct).decode()}"


def is_ciphertext(value: object) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX + ":")


def decrypt(token: str, *, purpose: str) -> str:
    try:
        prefix, scope, version_s, payload = token.split(":", 3)
        version = int(version_s)
        raw = base64.b64decode(payload, validate=True)
    except (ValueError, TypeError) as exc:
        raise DecryptionError("Not an encrypted value.") from exc
    if prefix != PREFIX:
        raise DecryptionError("Unknown format.")
    if scope != PLATFORM and scope != _scope_for(current_practice_id()):
        raise DecryptionError("This value belongs to another practice.")
    key = _get_key(scope, version)
    try:
        return AESGCM(key).decrypt(raw[:12], raw[12:], _aad(scope, purpose)).decode("utf-8")
    except InvalidTag as exc:
        raise DecryptionError("The value was changed or moved.") from exc


def normalise_for_index(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().upper().replace(" ", "")


def blind_index(value: str, *, purpose: str) -> str:
    """Keyed hash for exact-match lookup of an encrypted value (e.g. SA ID numbers), per practice."""
    key = settings.FIELD_BLIND_INDEX_KEY.encode()
    if not key:
        raise RuntimeError("FIELD_BLIND_INDEX_KEY is not set.")
    msg = f"{_scope_for(require_practice_id())}|{purpose}|{normalise_for_index(value)}".encode()
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


class EncryptedTextField(models.TextField):
    """Stores ciphertext; Python code sees plain text. Never filter on it; use a blind index."""

    def __init__(self, *args: Any, platform: bool = False, **kwargs: Any) -> None:
        self.platform = platform
        super().__init__(*args, **kwargs)

    def deconstruct(self) -> Any:
        name, path, args, kwargs = super().deconstruct()
        if self.platform:
            kwargs["platform"] = True
        return name, path, args, kwargs

    @property
    def purpose(self) -> str:
        return f"{self.model._meta.label_lower}.{self.name}"

    def from_db_value(self, value: str | None, expression: Any, connection: Any) -> str | None:
        if value is None or value == "":
            return value
        return decrypt(value, purpose=self.purpose)

    def get_prep_value(self, value: Any) -> Any:
        value = super().get_prep_value(value)
        if value is None or value == "" or is_ciphertext(value):
            return value
        return encrypt(str(value), purpose=self.purpose, platform=self.platform)


def encrypted_fields(model: type[models.Model]) -> list[EncryptedTextField]:
    return [f for f in model._meta.concrete_fields if isinstance(f, EncryptedTextField)]


def rotate_practice_key(practice_id: int) -> int:
    """Create a new data key for the current practice and re-encrypt every encrypted field with it.

    Must run inside tenant_context(practice_id). Returns the new key version.
    """
    from django.apps import apps

    from core.models import TenantModel
    from practices.models import PracticeDataKey

    if current_practice_id() != practice_id:
        raise RuntimeError("Run key rotation inside the practice's context.")
    scope = _scope_for(practice_id)
    with transaction.atomic():
        old = PracticeDataKey.objects.select_for_update().filter(is_active=True).first()
        if old is not None:
            old.is_active = False
            old.retired_at = timezone.now()
            old.save(update_fields=["is_active", "retired_at"])
        with _lock:
            _active.pop(scope, None)
        version, _ = _create_key(scope)
        with _lock:
            _active.pop(scope, None)
        for model in apps.get_models():
            if not issubclass(model, TenantModel):
                continue
            fields = encrypted_fields(model)
            if not fields:
                continue
            for obj in model.objects.select_for_update().all():
                values = {f.attname: getattr(obj, f.attname) for f in fields}
                model.unscoped.filter(pk=obj.pk).update(
                    **{
                        f.attname: encrypt(values[f.attname], purpose=f.purpose)
                        if values[f.attname]
                        else values[f.attname]
                        for f in fields
                    }
                )
    return version


def rewrap_all_data_keys() -> int:
    """After rotating the Key Vault key: rewrap stored data keys with its new version (no data re-encryption)."""
    from core.context import tenant_context
    from core.models import PlatformDataKey
    from practices.models import Practice, PracticeDataKey

    provider = get_key_provider()
    count = 0

    def rewrap(rows: Any) -> int:
        n = 0
        for row in rows:
            plain = provider.unwrap(bytes(row.wrapped_key), row.kek_id)
            row.wrapped_key, row.kek_id = provider.wrap(plain)
            row.save(update_fields=["wrapped_key", "kek_id"])
            n += 1
        return n

    with transaction.atomic():
        count += rewrap(PlatformDataKey.objects.select_for_update())
    for practice_id in Practice.objects.values_list("id", flat=True):
        with tenant_context(practice_id):
            count += rewrap(PracticeDataKey.objects.select_for_update())
    clear_key_cache()
    return count
