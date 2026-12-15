from django.db import migrations

from core.rls import tenant_policy


class Migration(migrations.Migration):
    dependencies = [("patients", "0001_initial")]
    operations = [
        tenant_policy(t)
        for t in (
            "patients_patient",
            "patients_relationship",
            "patients_patientmedicalaid",
            "patients_consentrecord",
            "patients_filenumbercounter",
        )
    ]
