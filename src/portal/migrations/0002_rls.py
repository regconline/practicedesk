from django.db import migrations

from core.rls import tenant_policy

TABLES = ["portal_portalcode", "portal_documentshare"]


class Migration(migrations.Migration):
    dependencies = [("portal", "0001_initial")]
    operations = [tenant_policy(t) for t in TABLES]
