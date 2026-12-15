"""Guided setup, registration verification and publishing (spec Part 5 'Guided setup', Part 10 control 3)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Protocol

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from audit.services import record
from practices.models import (
    AvailabilityRule,
    Practice,
    PracticeHost,
    PracticeScheme,
    PractitionerProfile,
    RegistrationCheck,
    Service,
)
from staff.models import Membership

RECHECK_DAYS = 90  # at least every 3 months
LOGO_TYPES = {"image/png", "image/jpeg", "image/webp"}
LOGO_MAX_BYTES = 512 * 1024


# ---------- Registration numbers and verification ----------

REGISTRATION_FORMATS = {
    # Format checks only; a correct format is not proof of registration.
    # Register prefix (e.g. MP) and digits. Deliberately loose: the RegC check is what counts.
    "hpcsa": re.compile(r"^[A-Z]{2,3}\s?\d{4,8}$", re.I),
    "sanc": re.compile(r"^\d{5,10}$"),
    "sapc": re.compile(r"^[A-Z]?\d{5,8}$", re.I),
    "ahpcsa": re.compile(r"^[A-Z]{1,4}\s?\d{3,8}$", re.I),
}


def check_registration_format(council: str, number: str) -> None:
    pattern = REGISTRATION_FORMATS.get(council)
    if pattern and not pattern.match(number.strip()):
        raise ValidationError("That registration number doesn't look right for this council. Please check it.")


class RegistrationVerifier(Protocol):
    """One verifier per council. Launch uses manual checks by a trained RegC admin (no public API)."""

    council: str

    def record(
        self, profile: PractitionerProfile, *, status: str, evidence: str, identity_confirmed: bool, checker: User
    ) -> RegistrationCheck: ...


class ManualRegisterVerifier:
    def __init__(self, council: str) -> None:
        self.council = council

    def record(
        self, profile: PractitionerProfile, *, status: str, evidence: str, identity_confirmed: bool, checker: User
    ) -> RegistrationCheck:
        if not (checker.is_regc_admin and checker.is_staff):
            raise ValidationError("Only a RegC admin can record a registration check.")
        if status == RegistrationCheck.Status.VERIFIED and not identity_confirmed:
            raise ValidationError("Confirm the person's identity (ID check and live video call) before verifying.")
        if status == RegistrationCheck.Status.VERIFIED and len(evidence.strip()) < 20:
            raise ValidationError("Describe what you compared on the register.")
        check: RegistrationCheck = RegistrationCheck.objects.create(
            practitioner=profile,
            status=status,
            evidence=evidence,
            identity_confirmed=identity_confirmed,
            checked_by=checker,
            method=f"manual-register:{self.council}",
            next_check_due=timezone.localdate() + timedelta(days=RECHECK_DAYS),
        )
        Membership.unscoped.filter(pk=profile.membership_id).update(
            is_registered_practitioner=status == RegistrationCheck.Status.VERIFIED
        )
        record(
            "registration.checked",
            target_type="practitioner",
            target_id=profile.public_id,
            details={"status": status, "council": profile.council},
        )
        if status in {
            RegistrationCheck.Status.SUSPENDED,
            RegistrationCheck.Status.NOT_FOUND,
            RegistrationCheck.Status.MISMATCH,
        }:
            _alert_owners(profile, status)
        return check


def verifier_for(council: str) -> RegistrationVerifier:
    return ManualRegisterVerifier(council)


def _alert_owners(profile: PractitionerProfile, status: str) -> None:
    from notifications.services import queue_email
    from staff.permissions import Role

    for owner in Membership.objects.filter(role=Role.OWNER, status=Membership.Status.ACTIVE).select_related("user"):
        queue_email(
            to=owner.user.email,
            subject="A practitioner's registration needs attention",
            text=(
                f"RegC's registration check for {profile.registered_name} returned: {status}.\n"
                "Signing and new bookings for this practitioner have stopped. Existing records stay available.\n"
                "Sign in to PracticeDesk for details."
            ),
            practice_id=profile.practice_id,
        )


def expire_due_checks(today: date | None = None) -> int:
    """Run in each practice's context: lapsed checks stop signing and publishing until re-verified."""
    today = today or timezone.localdate()
    count = 0
    for profile in PractitionerProfile.objects.all():
        c = profile.latest_check
        if c and c.status == RegistrationCheck.Status.VERIFIED and c.next_check_due < today:
            RegistrationCheck.objects.create(
                practitioner=profile,
                status=RegistrationCheck.Status.EXPIRED,
                method="scheduled-expiry",
                evidence="Recheck date passed.",
                next_check_due=today,
            )
            Membership.unscoped.filter(pk=profile.membership_id).update(is_registered_practitioner=False)
            record("registration.expired", target_type="practitioner", target_id=profile.public_id)
            count += 1
    return count


def recheck_warnings(today: date | None = None) -> list[tuple[PractitionerProfile, int]]:
    """Practitioners whose recheck is due in 30, 14 or 7 days."""
    today = today or timezone.localdate()
    out = []
    for profile in PractitionerProfile.objects.all():
        c = profile.latest_check
        if c and c.status == RegistrationCheck.Status.VERIFIED and (c.next_check_due - today).days in (30, 14, 7):
            out.append((profile, (c.next_check_due - today).days))
    return out


# ---------- Branding ----------


def _luminance(hex_colour: str) -> float:
    rgb = [int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast_ratio(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return round((la + 0.05) / (lb + 0.05), 2)


def check_brand_colours(primary: str, accent: str) -> list[str]:
    """WCAG AA needs 4.5:1 for normal text. Buttons use white text on these colours."""
    problems = []
    for label, colour in (("Main colour", primary), ("Accent colour", accent)):
        ratio = contrast_ratio(colour, "#FFFFFF")
        if ratio < 4.5:
            problems.append(f"{label} {colour} has contrast {ratio}:1 with white text; it needs at least 4.5:1.")
    return problems


def validate_image(data: bytes, content_type: str) -> None:
    if content_type not in LOGO_TYPES:
        raise ValidationError("Upload a PNG, JPEG or WebP image.")
    if len(data) > LOGO_MAX_BYTES:
        raise ValidationError("The image must be under 512 KB.")
    signatures = {b"\x89PNG": "image/png", b"\xff\xd8\xff": "image/jpeg", b"RIFF": "image/webp"}
    if not any(data.startswith(sig) and kind == content_type for sig, kind in signatures.items()):
        raise ValidationError("The file is not the image type it claims to be.")


# ---------- Checklist and publishing ----------


@dataclass
class Step:
    key: str
    title: str
    done: bool
    url: str


def checklist(practice: Practice) -> list[Step]:
    practitioners = list(PractitionerProfile.objects.all())
    accepted = practice.terms_accepted or {}
    progress = practice.setup_progress or {}
    return [
        Step(
            "details",
            "Practice details",
            bool(practice.phone and practice.address and practice.information_officer),
            "setup-details",
        ),
        Step(
            "terms",
            "Accept subscription terms and operator agreement",
            {"subscription", "operator"} <= set(accepted),
            "setup-terms",
        ),
        Step("practitioners", "Add practitioners", bool(practitioners), "setup-practitioners"),
        Step("mode", "How you work and booking rules", bool(progress.get("mode")), "setup-mode"),
        Step("services", "Services and prices", Service.objects.filter(is_active=True).exists(), "setup-services"),
        Step("hours", "Working hours", AvailabilityRule.objects.exists(), "setup-hours"),
        Step("payments", "Medical aids and payment methods", bool(progress.get("payments")), "setup-schemes"),
        Step("branding", "Booking page and branding", bool(practice.welcome_line), "setup-branding"),
        Step(
            "policies",
            "Policies, consent and messages",
            bool(practice.cancellation_policy and practice.emergency_notice),
            "setup-policies",
        ),
        Step(
            "staff",
            "Invite staff (optional)",
            bool(progress.get("staff")) or Membership.objects.count() > 1,
            "staff-list",
        ),
        Step("test", "Run a test booking", bool(progress.get("test_booking")), "setup-publish"),
    ]


def publish_blockers(practice: Practice) -> list[str]:
    blockers = [f"Finish: {s.title}" for s in checklist(practice) if not s.done and s.key != "staff"]
    shown = list(PractitionerProfile.objects.filter(show_on_booking_page=True))
    if not shown:
        blockers.append("Show at least one practitioner on the booking page.")
    unverified = [p.registered_name for p in shown if not p.is_verified]
    if unverified:
        blockers.append(
            "RegC must verify the registration of: "
            + ", ".join(unverified)
            + ". We'll contact you to arrange the check."
        )
    if practice.status in {Practice.Status.CANCELLED}:
        blockers.append("This practice is closed.")
    return blockers


@transaction.atomic
def publish(practice: Practice) -> PracticeHost:
    blockers = publish_blockers(practice)
    if blockers:
        raise ValidationError(blockers)
    practice.published_at = timezone.now()
    practice.bookings_paused = False
    practice.save(update_fields=["published_at", "bookings_paused"])
    host, _ = PracticeHost.objects.get_or_create(
        hostname=f"{practice.slug}.{settings.BOOKING_BASE_DOMAIN}",
        defaults={"practice": practice, "kind": PracticeHost.Kind.REGC_SUBDOMAIN, "verified_at": timezone.now()},
    )
    record("practice.published", target_type="practice", target_id=practice.public_id)
    return host


def accept_terms(practice: Practice, user: User, kind: str, version: str) -> None:
    accepted = dict(practice.terms_accepted or {})
    accepted[kind] = {"version": version, "name": user.full_name, "user_id": user.pk, "at": timezone.now().isoformat()}
    practice.terms_accepted = accepted
    practice.save(update_fields=["terms_accepted"])
    record("legal.practice_accepted", target_type="legal_document", target_id=f"{kind}:{version}")


def mark_step(practice: Practice, key: str) -> None:
    progress = dict(practice.setup_progress or {})
    progress[key] = timezone.now().isoformat()
    practice.setup_progress = progress
    practice.save(update_fields=["setup_progress"])


def scheme_choices() -> list[PracticeScheme]:
    return list(PracticeScheme.objects.filter(is_active=True).select_related("scheme"))
