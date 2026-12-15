"""Key Vault adapters. Keys never leave Key Vault; the app asks it to wrap, unwrap and sign.

``azure``  wraps with the Key Vault key ``practice-kek`` (RSA-OAEP-256) and signs audit
           checkpoints with ``audit-checkpoint`` (ES256), using the app's managed identity.
``local``  development and tests only: AES key wrap and Ed25519 from LOCAL_KEK. Refused when deployed.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from functools import lru_cache
from typing import Protocol

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


class KeyProvider(Protocol):
    name: str

    def wrap(self, data_key: bytes) -> tuple[bytes, str]: ...
    def unwrap(self, wrapped: bytes, kek_id: str) -> bytes: ...
    def sign(self, message: bytes) -> tuple[str, str]: ...
    def verify(self, message: bytes, signature: str, key_id: str) -> bool: ...


class LocalKeyProvider:
    name = "local"

    def __init__(self, master: bytes) -> None:
        if len(master) != 32:
            raise ImproperlyConfigured("LOCAL_KEK must be 32 bytes (base64).")
        self._master = master

    def _sub(self, label: str) -> bytes:
        return hmac.new(self._master, label.encode(), hashlib.sha256).digest()

    def wrap(self, data_key: bytes) -> tuple[bytes, str]:
        from cryptography.hazmat.primitives.keywrap import aes_key_wrap

        return aes_key_wrap(self._sub("kek"), data_key), "local"

    def unwrap(self, wrapped: bytes, kek_id: str) -> bytes:
        from cryptography.hazmat.primitives.keywrap import aes_key_unwrap

        if kek_id != "local":
            raise ValueError("This data key was not wrapped by the local key provider.")
        return aes_key_unwrap(self._sub("kek"), wrapped)

    def _signing_key(self) -> Ed25519PrivateKey:

        return Ed25519PrivateKey.from_private_bytes(self._sub("audit-signing"))

    def sign(self, message: bytes) -> tuple[str, str]:
        return base64.b64encode(self._signing_key().sign(message)).decode(), "local-ed25519"

    def verify(self, message: bytes, signature: str, key_id: str) -> bool:
        from cryptography.exceptions import InvalidSignature

        if key_id != "local-ed25519":
            return False
        try:
            self._signing_key().public_key().verify(base64.b64decode(signature), message)
        except (InvalidSignature, ValueError):
            return False
        return True


class AzureKeyVaultProvider:
    name = "azure"

    def __init__(self, vault_url: str, kek_name: str, client_id: str | None) -> None:
        from azure.identity import DefaultAzureCredential
        from azure.keyvault.keys import KeyClient

        self._credential = DefaultAzureCredential(managed_identity_client_id=client_id or None)
        self._keys = KeyClient(vault_url=vault_url, credential=self._credential)
        self._kek_name = kek_name

    def _crypto(self, key_id: str):  # type: ignore[no-untyped-def]
        from azure.keyvault.keys.crypto import CryptographyClient

        return CryptographyClient(key_id, credential=self._credential)

    def wrap(self, data_key: bytes) -> tuple[bytes, str]:
        from azure.keyvault.keys.crypto import KeyWrapAlgorithm

        key = self._keys.get_key(self._kek_name)
        result = self._crypto(str(key.id)).wrap_key(KeyWrapAlgorithm.rsa_oaep_256, data_key)
        return result.encrypted_key, str(result.key_id or key.id)

    def unwrap(self, wrapped: bytes, kek_id: str) -> bytes:
        from azure.keyvault.keys.crypto import KeyWrapAlgorithm

        return bytes(self._crypto(kek_id).unwrap_key(KeyWrapAlgorithm.rsa_oaep_256, wrapped).key)

    def sign(self, message: bytes) -> tuple[str, str]:
        from azure.keyvault.keys.crypto import SignatureAlgorithm

        key = self._keys.get_key("audit-checkpoint")
        digest = hashlib.sha256(message).digest()
        result = self._crypto(str(key.id)).sign(SignatureAlgorithm.es256, digest)
        return base64.b64encode(result.signature).decode(), str(key.id)

    def verify(self, message: bytes, signature: str, key_id: str) -> bool:
        from azure.keyvault.keys.crypto import SignatureAlgorithm

        digest = hashlib.sha256(message).digest()
        return bool(self._crypto(key_id).verify(SignatureAlgorithm.es256, digest, base64.b64decode(signature)).is_valid)


@lru_cache(maxsize=1)
def get_key_provider() -> KeyProvider:
    if settings.KEY_PROVIDER == "azure":
        if not settings.AZURE_KEY_VAULT_URL:
            raise ImproperlyConfigured("AZURE_KEY_VAULT_URL is not set.")
        import os

        return AzureKeyVaultProvider(
            settings.AZURE_KEY_VAULT_URL, settings.KEY_VAULT_KEK_NAME, os.environ.get("AZURE_CLIENT_ID")
        )
    if settings.KEY_PROVIDER == "local":
        if settings.IS_DEPLOYED:
            raise ImproperlyConfigured("The local key provider cannot be used in staging or production.")
        raw = settings.LOCAL_KEK
        master = base64.b64decode(raw) if raw else hashlib.sha256(b"practicedesk-local-development-only").digest()
        return LocalKeyProvider(master)
    raise ImproperlyConfigured(f"Unknown KEY_PROVIDER {settings.KEY_PROVIDER!r}")
