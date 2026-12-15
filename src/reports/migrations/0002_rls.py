from django.db import migrations

from core.rls import tenant_policy

TABLES = ["reports_recall"]


class Migration(migrations.Migration):
    dependencies = [("reports", "0001_initial")]
    operations = [tenant_policy(t) for t in TABLES]
