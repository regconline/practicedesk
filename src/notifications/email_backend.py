"""Django email backend that writes to the outbox, so account emails (password reset, email
confirmation) follow the same retry and audit path as everything else."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from django.core.mail.backends.base import BaseEmailBackend
from django.core.mail.message import EmailMessage


class OutboxEmailBackend(BaseEmailBackend):
    def send_messages(self, email_messages: Sequence[EmailMessage]) -> int:
        from notifications.services import queue_email

        sent = 0
        for message in email_messages:
            html = ""
            alternatives: Any = getattr(message, "alternatives", [])
            for content, mimetype in alternatives:
                if mimetype == "text/html":
                    html = str(content)
            for recipient in message.recipients():
                queue_email(to=recipient, subject=str(message.subject), text=str(message.body), html=html)
                sent += 1
        return sent
