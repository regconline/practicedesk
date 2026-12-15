from django.db import migrations

from core.rls import tenant_policy


class Migration(migrations.Migration):
    dependencies = [("operations", "0001_initial")]
    operations = [tenant_policy(t) for t in ("operations_task", "operations_importbatch")]
