from django.db import migrations

from core.rls import tenant_policy


class Migration(migrations.Migration):
    dependencies = [("practices", "0001_initial")]
    operations = [tenant_policy("practices_practicedatakey")]
