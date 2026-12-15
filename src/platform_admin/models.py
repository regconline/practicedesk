"""Legal texts and acceptances. Text is edited in the RegC admin console and must be reviewed by a lawyer."""

from __future__ import annotations

from django.conf import settings
from django.db import models


class LegalDocument(models.Model):
    class Kind(models.TextChoices):
        CONFIDENTIALITY = "confidentiality", "Confidentiality undertaking (staff and RegC)"
        SUBSCRIPTION = "subscription", "Subscription terms (practice)"
        OPERATOR = "operator", "Operator agreement (POPIA)"
        PRIVACY_NOTICE = "privacy_notice", "Privacy notice (patients)"
        BOOKING_CONSENT = "booking_consent", "Booking consent (patients)"
        TELEHEALTH_CONSENT = "telehealth_consent", "Telehealth consent (patients)"
        PAIA = "paia", "PAIA information"

    kind = models.CharField(max_length=30, choices=Kind.choices)
    version = models.CharField(max_length=20)
    title = models.CharField(max_length=150)
    body = models.TextField()
    needs_legal_review = models.BooleanField(
        default=True, help_text="Shown with a 'Draft for legal review' banner until a lawyer approves it."
    )
    is_current = models.BooleanField(default=False)
    published_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["kind", "version"], name="uniq_legal_version"),
            models.UniqueConstraint(fields=["kind"], condition=models.Q(is_current=True), name="one_current_legal_doc"),
        ]
        ordering = ["kind", "-published_at"]

    def __str__(self) -> str:
        return f"{self.title} v{self.version}"


class LegalAcceptance(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="legal_acceptances")
    document = models.ForeignKey(LegalDocument, on_delete=models.PROTECT, related_name="acceptances")
    accepted_at = models.DateTimeField(auto_now_add=True)
    ip = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "document"], name="uniq_legal_acceptance")]

    def __str__(self) -> str:
        return f"{self.user} accepted {self.document}"
