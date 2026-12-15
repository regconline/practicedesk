"""Log redaction: email addresses, SA ID numbers, phone numbers and tokens never reach the logs."""

from __future__ import annotations

import logging
import re

PATTERNS = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[email]"),
    (re.compile(r"\b\d{13}\b"), "[id-number]"),
    (re.compile(r"(?:\+27|\b0)\d{9}\b"), "[phone]"),
    (re.compile(r"(?i)(token|key|password|code)=([^&\s]+)"), r"\1=[redacted]"),
]


def redact(text: str) -> str:
    for pattern, replacement in PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        record.msg = redact(message)
        record.args = ()
        return True
