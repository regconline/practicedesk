"""Write-once storage for audit checkpoints.

Azure: the ``audit-checkpoints`` container has a time-based immutability policy, so blobs cannot be
changed or deleted, even by app administrators. Local: files are created read-only and never overwritten.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


class ImmutableStore(Protocol):
    name: str

    def put(self, name: str, data: bytes) -> None: ...
    def get(self, name: str) -> bytes: ...


class AlreadyExistsError(Exception):
    pass


class LocalImmutableStore:
    name = "local"

    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, name: str) -> Path:
        path = (self.root / name).resolve()
        if self.root.resolve() not in path.parents:
            raise ValueError("Invalid name.")
        return path

    def put(self, name: str, data: bytes) -> None:
        path = self._path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o444)
        except FileExistsError as exc:
            raise AlreadyExistsError(name) from exc
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)

    def get(self, name: str) -> bytes:
        return self._path(name).read_bytes()


class AzureImmutableStore:
    name = "azure"

    def __init__(self, account: str, container: str, client_id: str | None) -> None:
        from azure.identity import DefaultAzureCredential
        from azure.storage.blob import BlobServiceClient

        service = BlobServiceClient(
            account_url=f"https://{account}.blob.core.windows.net",
            credential=DefaultAzureCredential(managed_identity_client_id=client_id or None),
        )
        self._container = service.get_container_client(container)

    def put(self, name: str, data: bytes) -> None:
        from azure.core.exceptions import ResourceExistsError

        try:
            self._container.upload_blob(name, data, overwrite=False)
        except ResourceExistsError as exc:
            raise AlreadyExistsError(name) from exc

    def get(self, name: str) -> bytes:
        return bytes(self._container.download_blob(name).readall())


@lru_cache(maxsize=1)
def get_immutable_store() -> ImmutableStore:
    if settings.IS_DEPLOYED:
        if not settings.AZURE_STORAGE_ACCOUNT:
            raise ImproperlyConfigured("AZURE_STORAGE_ACCOUNT is not set.")
        return AzureImmutableStore(
            settings.AZURE_STORAGE_ACCOUNT, "audit-checkpoints", os.environ.get("AZURE_CLIENT_ID")
        )
    return LocalImmutableStore(Path(settings.LOCAL_STORAGE_DIR) / "audit-checkpoints")
