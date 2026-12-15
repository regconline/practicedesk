"""File storage adapter: Azure Blob (South Africa North, identity access) or a local folder in development."""

from __future__ import annotations

import hashlib
import os
import secrets
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


class FileStore(Protocol):
    def put(self, path: str, data: bytes) -> None: ...
    def get(self, path: str) -> bytes: ...


class LocalFileStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _p(self, path: str) -> Path:
        full = (self.root / path).resolve()
        if self.root.resolve() not in full.parents:
            raise ValueError("Invalid path")
        return full

    def put(self, path: str, data: bytes) -> None:
        full = self._p(path)
        full.parent.mkdir(parents=True, exist_ok=True)
        with open(full, "xb") as fh:  # never overwrite
            fh.write(data)

    def get(self, path: str) -> bytes:
        return self._p(path).read_bytes()


class AzureFileStore:
    def __init__(self, account: str, container: str) -> None:
        from azure.identity import DefaultAzureCredential
        from azure.storage.blob import BlobServiceClient

        cred = DefaultAzureCredential(managed_identity_client_id=os.environ.get("AZURE_CLIENT_ID") or None)
        self.container = BlobServiceClient(
            f"https://{account}.blob.core.windows.net", credential=cred
        ).get_container_client(container)

    def put(self, path: str, data: bytes) -> None:
        self.container.upload_blob(path, data, overwrite=False)

    def get(self, path: str) -> bytes:
        return bytes(self.container.download_blob(path).readall())


@lru_cache(maxsize=4)
def get_store(container: str = "documents") -> FileStore:
    if settings.IS_DEPLOYED:
        if not settings.AZURE_STORAGE_ACCOUNT:
            raise ImproperlyConfigured("AZURE_STORAGE_ACCOUNT is not set.")
        return AzureFileStore(settings.AZURE_STORAGE_ACCOUNT, container)
    return LocalFileStore(Path(settings.LOCAL_STORAGE_DIR) / container)


def new_path(practice_id: int, suffix: str) -> str:
    return f"p{practice_id}/{secrets.token_hex(16)}{suffix}"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
