from django.db import migrations

from core.rls import tenant_policy


class Migration(migrations.Migration):
    dependencies = [("staff", "0001_initial")]
    operations = [
        tenant_policy("staff_permissionset"),
        # A person may read their own memberships in every practice (for the practice switcher).
        tenant_policy("staff_membership", user_column="user_id"),
        # Holding an invitation token (its hash in app.invite_token_hash) lets you read that one invitation.
        tenant_policy(
            "staff_invitation",
            extra_select="token_hash = NULLIF(current_setting('app.invite_token_hash', true), '')",
        ),
    ]
