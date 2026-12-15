"""Seed the processing register with what PracticeDesk actually stores. RegC reviews and edits it in the console."""

from django.db import migrations

ROWS = [
    (
        "Patient records",
        "patients.Patient",
        "Identity, contact details, ID or passport number (encrypted)",
        "Providing care and running the practice",
        "PostgreSQL (private network)",
        "While a patient of the practice, then HPCSA retention",
    ),
    (
        "Family and carers",
        "patients.Relationship",
        "Names and contact details of parents, guardians and carers",
        "Booking and notices for dependants",
        "PostgreSQL (private network)",
        "As for the patient record",
    ),
    (
        "Consents",
        "patients.ConsentRecord",
        "Consent wording, version, time and person",
        "Proof of consent (POPIA s11, s27)",
        "PostgreSQL (private network)",
        "As for the patient record",
    ),
    (
        "Appointments",
        "bookings.Appointment",
        "Visit times, reasons given by the patient",
        "Scheduling",
        "PostgreSQL (private network)",
        "As for the patient record",
    ),
    (
        "Clinical encounters",
        "clinical.Encounter",
        "Consultation records",
        "Clinical care (POPIA s32)",
        "PostgreSQL (private network)",
        "HPCSA booklet 9: 6 years, minors to 21",
    ),
    (
        "Clinical notes",
        "clinical.ClinicalNote",
        "Notes, addenda (encrypted)",
        "Clinical care",
        "PostgreSQL (private network)",
        "HPCSA booklet 9",
    ),
    (
        "Issued documents",
        "clinical.ClinicalDocument",
        "Sick notes, prescriptions, referrals and their sealed PDFs",
        "Clinical care and verification",
        "Azure Blob Storage",
        "HPCSA booklet 9",
    ),
    (
        "Results",
        "clinical.Result",
        "Uploaded results and files",
        "Clinical care",
        "Azure Blob Storage",
        "HPCSA booklet 9",
    ),
    (
        "Invoices",
        "billing.Invoice",
        "Charges, ICD-10 codes, scheme membership",
        "Billing (Tax Administration Act)",
        "PostgreSQL (private network)",
        "5 years after submission (tax), or longer with the record",
    ),
    (
        "Payments",
        "billing.Payment",
        "Amounts, method, gateway references (no card numbers)",
        "Billing",
        "PostgreSQL (private network)",
        "5 years",
    ),
    (
        "Video visits",
        "telehealth.VideoSession",
        "Session times and connection events (no recordings)",
        "Telehealth",
        "PostgreSQL; media peer-to-peer or via a TURN relay in South Africa",
        "As for the patient record",
    ),
    (
        "Document delivery",
        "portal.DocumentShare",
        "Recipient, consent and delivery status",
        "Secure delivery",
        "PostgreSQL (private network)",
        "As for the patient record",
    ),
    (
        "Audit log",
        "audit.AuditEvent",
        "Who did what, when, from where",
        "Security and accountability (POPIA s19)",
        "PostgreSQL plus signed daily checkpoints in write-once storage",
        "7 years",
    ),
    (
        "Email outbox",
        "notifications.OutboxMessage",
        "Recipient address and notice text (no clinical details)",
        "Notices",
        "PostgreSQL; sent through Azure Communication Services email",
        "90 days",
    ),
]


def seed(apps, schema_editor):
    activity = apps.get_model("privacy", "ProcessingActivity")
    for name, label, cats, purpose, where, keep in ROWS:
        activity.objects.get_or_create(
            name=name,
            defaults={
                "model_label": label,
                "data_categories": cats,
                "purpose": purpose,
                "storage_location": where,
                "retention": keep,
                "region": "southafricanorth",
            },
        )


class Migration(migrations.Migration):
    dependencies = [("privacy", "0002_rls")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
