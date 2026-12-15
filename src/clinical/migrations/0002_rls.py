from django.db import migrations

from core.rls import tenant_policy

TABLES = (
    "clinical_encounter",
    "clinical_clinicalnote",
    "clinical_noteaddendum",
    "clinical_vitalset",
    "clinical_allergy",
    "clinical_condition",
    "clinical_medication",
    "clinical_immunisation",
    "clinical_clinicalhistory",
    "clinical_diagnosis",
    "clinical_storedfile",
    "clinical_result",
    "clinical_clinicaldocument",
    "clinical_cancellationapproval",
    "clinical_suspiciousreport",
)


class Migration(migrations.Migration):
    dependencies = [("clinical", "0001_initial")]
    operations = [tenant_policy(t) for t in TABLES]
