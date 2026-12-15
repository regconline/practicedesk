from django.db import migrations

from core.rls import tenant_policy

TABLES = ["privacy_incident", "privacy_privacyrequest"]


class Migration(migrations.Migration):
    dependencies = [("privacy", "0001_initial")]
    operations = [tenant_policy(t) for t in TABLES]
