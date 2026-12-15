"""Queue and send outgoing email through the outbox."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import transaction
from django.template.exceptions import TemplateDoesNotExist
from django.template.loader import render_to_string
from django.utils import timezone

from notifications.models import OutboxMessage
from notifications.providers import Email, SendError, get_email_provider

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 8


def queue_email(
    *,
    to: str,
    subject: str,
    template: str | None = None,
    context: dict[str, Any] | None = None,
    text: str | None = None,
    html: str = "",
    practice_id: int | None = None,
    urgent: bool = True,
) -> OutboxMessage:
    """Write the message in the current transaction; try to send it straight after commit if urgent."""
    if template:
        ctx = {"base_url": settings.PUBLIC_BASE_URL, **(context or {})}
        text = render_to_string(f"{template}.txt", ctx)
        try:
            html = render_to_string(f"{template}.html", ctx)
        except TemplateDoesNotExist:
            html = ""
    if text is None:
        raise ValueError("An email needs text or a template.")
    msg = OutboxMessage.objects.create(
        to=to,
        subject=subject[:200],
        body_text=text,
        body_html=html,
        practice_id=practice_id,
        next_attempt_at=timezone.now(),
    )
    if urgent:
        transaction.on_commit(lambda: send_one(msg.pk))
    return msg


def _backoff(attempts: int) -> timedelta:
    return timedelta(minutes=min(5 * 2 ** max(attempts - 1, 0), 24 * 60))


def send_one(message_id: int) -> bool:
    """Send one message if it is still due. Safe to call twice: the row lock stops double sending."""
    provider = get_email_provider()
    with transaction.atomic():
        msg = (
            OutboxMessage.objects.select_for_update(skip_locked=True)
            .filter(pk=message_id, status__in=[OutboxMessage.Status.PENDING, OutboxMessage.Status.FAILED])
            .first()
        )
        if msg is None:
            return False
        if not provider.connected:
            msg.last_error = "Email sending is not connected."
            msg.save(update_fields=["last_error"])
            return False
        msg.attempts += 1
        try:
            msg.provider_message_id = provider.send(Email(msg.to, msg.subject, msg.body_text, msg.body_html))
        except SendError as exc:
            msg.status = OutboxMessage.Status.DEAD if msg.attempts >= MAX_ATTEMPTS else OutboxMessage.Status.FAILED
            msg.last_error = str(exc)[:300]
            msg.next_attempt_at = timezone.now() + _backoff(msg.attempts)
            msg.save(update_fields=["status", "last_error", "next_attempt_at", "attempts"])
            logger.warning("Email %s failed (attempt %s)", msg.public_id, msg.attempts)
            return False
        msg.status = OutboxMessage.Status.SENT
        msg.sent_at = timezone.now()
        msg.last_error = ""
        msg.save(update_fields=["status", "sent_at", "last_error", "attempts", "provider_message_id"])
        return True


def send_due(limit: int = 100) -> int:
    ids = list(
        OutboxMessage.objects.filter(
            status__in=[OutboxMessage.Status.PENDING, OutboxMessage.Status.FAILED], next_attempt_at__lte=timezone.now()
        )
        .order_by("next_attempt_at")
        .values_list("pk", flat=True)[:limit]
    )
    return sum(1 for pk in ids if send_one(pk))
