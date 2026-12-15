"""Roles and capabilities (spec Part 3, 'Roles and permissions').

The matrix is product behaviour and lives in code; practices on the Practice and Group plans can
add custom permission sets in the database on top of it.
"""

from __future__ import annotations

from enum import StrEnum

from django.db import models


class Role(models.TextChoices):
    OWNER = "owner", "Owner"
    PRACTITIONER = "practitioner", "Practitioner"
    PRACTICE_MANAGER = "manager", "Practice manager"
    RECEPTION = "reception", "Reception"
    BILLING = "billing", "Billing"
    NURSE = "nurse", "Nurse or assistant"


PRACTITIONER_ROLES = frozenset({Role.PRACTITIONER})


class Cap(StrEnum):
    BOOKINGS_MANAGE = "bookings.manage"
    BOOKINGS_VIEW = "bookings.view"
    PATIENT_CONTACT = "patients.contact"
    CLINICAL_NOTES = "clinical.notes"
    CLINICAL_SIGN = "clinical.sign"
    VITALS = "clinical.vitals"
    INVOICES_ALL = "billing.all"
    INVOICES_OWN = "billing.own"
    PAYMENTS_RECORD = "billing.record_payment"
    REPORTS_ALL = "reports.all"
    REPORTS_OWN = "reports.own"
    REPORTS_DAILY = "reports.daily"
    REPORTS_FINANCIAL = "reports.financial"
    REPORTS_OPERATIONAL = "reports.operational"
    STAFF_MANAGE = "staff.manage"
    SECURITY_SETTINGS = "security.settings"
    AUDIT_VIEW = "audit.view"
    SUBSCRIPTION = "subscription.manage"
    EXPORT = "data.export"


# Capabilities that need a verified, registered practitioner, whatever the role or permission set.
REGISTERED_PRACTITIONER_ONLY = frozenset({Cap.CLINICAL_NOTES, Cap.CLINICAL_SIGN})

# Capabilities a custom permission set may never grant (owner-only by the spec).
OWNER_ONLY = frozenset({Cap.SUBSCRIPTION, Cap.EXPORT})

ROLE_CAPS: dict[str, frozenset[Cap]] = {
    Role.OWNER: frozenset(
        {
            Cap.BOOKINGS_MANAGE,
            Cap.BOOKINGS_VIEW,
            Cap.PATIENT_CONTACT,
            Cap.CLINICAL_NOTES,
            Cap.CLINICAL_SIGN,
            Cap.VITALS,
            Cap.INVOICES_ALL,
            Cap.PAYMENTS_RECORD,
            Cap.REPORTS_ALL,
            Cap.STAFF_MANAGE,
            Cap.SECURITY_SETTINGS,
            Cap.AUDIT_VIEW,
            Cap.SUBSCRIPTION,
            Cap.EXPORT,
        }
    ),
    Role.PRACTITIONER: frozenset(
        {
            Cap.BOOKINGS_MANAGE,
            Cap.BOOKINGS_VIEW,
            Cap.PATIENT_CONTACT,
            Cap.CLINICAL_NOTES,
            Cap.CLINICAL_SIGN,
            Cap.VITALS,
            Cap.INVOICES_OWN,
            Cap.REPORTS_OWN,
        }
    ),
    Role.PRACTICE_MANAGER: frozenset(
        {
            Cap.BOOKINGS_MANAGE,
            Cap.BOOKINGS_VIEW,
            Cap.PATIENT_CONTACT,
            Cap.INVOICES_ALL,
            Cap.PAYMENTS_RECORD,
            Cap.REPORTS_OPERATIONAL,
        }
    ),
    Role.RECEPTION: frozenset(
        {Cap.BOOKINGS_MANAGE, Cap.BOOKINGS_VIEW, Cap.PATIENT_CONTACT, Cap.PAYMENTS_RECORD, Cap.REPORTS_DAILY}
    ),
    Role.BILLING: frozenset(
        {Cap.BOOKINGS_VIEW, Cap.PATIENT_CONTACT, Cap.INVOICES_ALL, Cap.PAYMENTS_RECORD, Cap.REPORTS_FINANCIAL}
    ),
    Role.NURSE: frozenset({Cap.BOOKINGS_VIEW, Cap.PATIENT_CONTACT, Cap.VITALS}),
}

# Granted to a practice manager only when the owner ticks "Can manage staff and security".
MANAGER_GRANTABLE = frozenset({Cap.STAFF_MANAGE, Cap.SECURITY_SETTINGS, Cap.AUDIT_VIEW})

# Actions that ask for a fresh second factor first (spec Part 3, 'Staff sign-in').
STEP_UP_ACTIONS = frozenset({"export", "banking", "add_staff", "change_role", "batch_sign"})
