from django.db import migrations

from core.rls import tenant_policy


class Migration(migrations.Migration):
    dependencies = [("practices", "0003_setup")]
    operations = [
        tenant_policy(t)
        for t in (
            "practices_room",
            "practices_practitionerprofile",
            "practices_registrationcheck",
            "practices_service",
            "practices_availabilityrule",
            "practices_timeoff",
            "practices_practicescheme",
        )
    ]
