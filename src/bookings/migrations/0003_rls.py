from django.db import migrations

from core.rls import tenant_policy


class Migration(migrations.Migration):
    dependencies = [("bookings", "0002_initial")]
    operations = [
        tenant_policy(t) for t in ("bookings_appointment", "bookings_statusevent", "bookings_waitinglistentry")
    ]
