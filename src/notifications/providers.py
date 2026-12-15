"""Email adapters. ``acs`` = Azure Communication Services (managed identity); ``console`` and ``memory`` are local."""

from __future__ import annotations

import json
import logging
import sys
import urllib.request
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

from django.conf import settings

logger = logging.getLogger(__name__)


@dataclass
class Email:
    to: str
    subject: str
    text: str
    html: str = ""


class SendError(Exception):
    pass


class EmailProvider(Protocol):
    name: str
    connected: bool

    def send(self, email: Email) -> str: ...


class NotConnectedProvider:
    name = "none"
    connected = False

    def send(self, email: Email) -> str:
        raise SendError("Email sending is not connected.")


class ConsoleProvider:
    """Local development: prints the message to the terminal."""

    name = "console"
    connected = True

    def send(self, email: Email) -> str:
        sys.stdout.write(f"\n--- email to {email.to}: {email.subject}\n{email.text}\n---\n")
        return "console"


class MemoryProvider:
    """Tests: keeps messages in memory."""

    name = "memory"
    connected = True
    outbox: list[Email] = []

    def send(self, email: Email) -> str:
        MemoryProvider.outbox.append(email)
        return f"memory-{len(MemoryProvider.outbox)}"


class AcsEmailProvider:
    """Azure Communication Services Email via REST, authenticated with the app's managed identity."""

    name = "acs"
    API_VERSION = "2023-03-31"

    def __init__(self, endpoint: str, sender: str) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.sender = sender
        self.connected = bool(endpoint and sender)

    def _token(self) -> str:
        import os

        from azure.identity import DefaultAzureCredential

        cred = DefaultAzureCredential(managed_identity_client_id=os.environ.get("AZURE_CLIENT_ID") or None)
        return str(cred.get_token("https://communication.azure.com/.default").token)

    def send(self, email: Email) -> str:
        if not self.endpoint.startswith("https://"):
            raise SendError("ACS endpoint must use https.")
        content: dict[str, str] = {"subject": email.subject, "plainText": email.text}
        if email.html:
            content["html"] = email.html
        body = json.dumps(
            {
                "senderAddress": self.sender,
                "content": content,
                "recipients": {"to": [{"address": email.to}]},
                "userEngagementTrackingDisabled": True,
            }
        ).encode()
        req = urllib.request.Request(  # noqa: S310 - https enforced above
            f"{self.endpoint}/emails:send?api-version={self.API_VERSION}",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self._token()}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310  # nosec B310
                return str(resp.headers.get("operation-location", "") or resp.headers.get("x-ms-request-id", "acs"))[
                    :200
                ]
        except OSError as exc:
            raise SendError(f"ACS rejected or could not be reached ({type(exc).__name__}).") from exc


@lru_cache(maxsize=1)
def get_email_provider() -> EmailProvider:
    name = settings.EMAIL_PROVIDER
    if name == "acs":
        from email.utils import parseaddr

        provider = AcsEmailProvider(settings.ACS_EMAIL_ENDPOINT, parseaddr(settings.DEFAULT_FROM_EMAIL)[1])
        return provider if provider.connected else NotConnectedProvider()
    if name == "console" and not settings.IS_DEPLOYED:
        return ConsoleProvider()
    if name == "memory" and not settings.IS_DEPLOYED:
        return MemoryProvider()
    return NotConnectedProvider()
