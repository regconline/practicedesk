from django.db import migrations

from core.rls import tenant_policy

TABLES = ["telehealth_videosession", "telehealth_participant", "telehealth_connectionevent", "telehealth_signal"]


class Migration(migrations.Migration):
    dependencies = [("telehealth", "0001_initial")]
    operations = [tenant_policy(t) for t in TABLES]
