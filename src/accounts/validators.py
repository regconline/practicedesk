"""Breached-password check with the k-anonymity range API: only the first 5 characters of the
SHA-1 hash leave the server, never the password."""

from __future__ import annotations

import hashlib
import logging
import urllib.request
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError

logger = logging.getLogger(__name__)

RANGE_URL = "https://api.pwnedpasswords.com/range/"


def breach_count(password: str, timeout: float = 3.0) -> int | None:
    """How often the password appears in known breaches, or None if the service could not be reached."""
    digest = hashlib.sha1(password.encode("utf-8"), usedforsecurity=False).hexdigest().upper()
    prefix, suffix = digest[:5], digest[5:]
    request = urllib.request.Request(  # noqa: S310 - fixed https URL
        RANGE_URL + prefix, headers={"Add-Padding": "true", "User-Agent": "RegC-PracticeDesk"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310  # nosec B310
            body = response.read().decode("utf-8")
    except OSError:
        logger.warning("Breached-password service unreachable; length and common-password checks still applied.")
        return None
    for line in body.splitlines():
        candidate, _, count = line.partition(":")
        if candidate.strip() == suffix:
            return int(count.strip() or 0)
    return 0


class BreachedPasswordValidator:
    def validate(self, password: str, user: Any = None) -> None:
        if not settings.BREACHED_PASSWORD_CHECK:
            return
        count = breach_count(password)
        if count:
            raise ValidationError(
                "This password has appeared in a data breach elsewhere. Please choose a different one.",
                code="password_breached",
            )

    def get_help_text(self) -> str:
        return "Your password must not appear in known data breaches."
