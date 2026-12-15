"""Row-level security policies, created in migrations.

Every practice-owned table gets ENABLE + FORCE row level security, so even the table owner is
filtered (only superusers and BYPASSRLS roles are not, and the app never uses either).
"""

from __future__ import annotations

from django.db import migrations

CURRENT_PRACTICE = "NULLIF(current_setting('app.practice_id', true), '')::bigint"
CURRENT_USER = "NULLIF(current_setting('app.user_id', true), '')::bigint"


def tenant_policy(
    table: str,
    *,
    user_column: str | None = None,
    nullable_practice_insert: bool = False,
    extra_select: str | None = None,
) -> migrations.RunSQL:
    """Isolation policy for a table with a ``practice_id`` column.

    user_column: also let a person SELECT their own rows across practices (e.g. their memberships,
        to show the practice switcher). Writes still need the practice context.
    nullable_practice_insert: allow INSERT of rows with practice_id NULL (platform audit events).
    extra_select: another SELECT condition, e.g. holding an invitation token's hash.
    """
    select_using = f"practice_id = {CURRENT_PRACTICE}"
    if user_column:
        select_using = f"({select_using}) OR ({user_column} = {CURRENT_USER})"
    if extra_select:
        select_using = f"({select_using}) OR ({extra_select})"
    insert_check = f"practice_id = {CURRENT_PRACTICE}"
    if nullable_practice_insert:
        insert_check = f"practice_id IS NULL OR {insert_check}"
    sql = f"""
        ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
        CREATE POLICY pd_select ON {table} FOR SELECT USING ({select_using});
        CREATE POLICY pd_insert ON {table} FOR INSERT WITH CHECK ({insert_check});
        CREATE POLICY pd_update ON {table} FOR UPDATE
            USING (practice_id = {CURRENT_PRACTICE}) WITH CHECK (practice_id = {CURRENT_PRACTICE});
        CREATE POLICY pd_delete ON {table} FOR DELETE USING (practice_id = {CURRENT_PRACTICE});
    """
    reverse = f"""
        DROP POLICY IF EXISTS pd_select ON {table};
        DROP POLICY IF EXISTS pd_insert ON {table};
        DROP POLICY IF EXISTS pd_update ON {table};
        DROP POLICY IF EXISTS pd_delete ON {table};
        ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;
        ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;
    """
    return migrations.RunSQL(sql, reverse)
