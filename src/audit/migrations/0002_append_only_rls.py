from django.db import migrations

from core.rls import CURRENT_PRACTICE

SQL = f"""
ALTER TABLE audit_auditevent ADD CONSTRAINT audit_chain_matches_practice
    CHECK (chain_key = COALESCE(practice_id, 0));

ALTER TABLE audit_auditevent ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_auditevent FORCE ROW LEVEL SECURITY;
CREATE POLICY pd_select ON audit_auditevent FOR SELECT USING (
    practice_id = {CURRENT_PRACTICE}
    OR (practice_id IS NULL AND current_setting('app.platform_audit', true) = 'on')
);
CREATE POLICY pd_insert ON audit_auditevent FOR INSERT WITH CHECK (
    practice_id IS NULL OR practice_id = {CURRENT_PRACTICE}
);
-- No UPDATE or DELETE policy: with RLS forced, both are refused for every non-superuser role.

CREATE FUNCTION audit_block_changes() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'The audit trail is append-only';
END;
$$;
CREATE TRIGGER audit_no_update BEFORE UPDATE OR DELETE ON audit_auditevent
    FOR EACH ROW EXECUTE FUNCTION audit_block_changes();
-- TRUNCATE is revoked from the app role by deploy_database (row triggers do not fire on TRUNCATE).
CREATE TRIGGER checkpoint_no_update BEFORE UPDATE OR DELETE ON audit_checkpoint
    FOR EACH ROW EXECUTE FUNCTION audit_block_changes();
"""

REVERSE = """
DROP TRIGGER IF EXISTS checkpoint_no_update ON audit_checkpoint;
DROP TRIGGER IF EXISTS audit_no_update ON audit_auditevent;
DROP FUNCTION IF EXISTS audit_block_changes();
DROP POLICY IF EXISTS pd_insert ON audit_auditevent;
DROP POLICY IF EXISTS pd_select ON audit_auditevent;
ALTER TABLE audit_auditevent NO FORCE ROW LEVEL SECURITY;
ALTER TABLE audit_auditevent DISABLE ROW LEVEL SECURITY;
ALTER TABLE audit_auditevent DROP CONSTRAINT IF EXISTS audit_chain_matches_practice;
"""


class Migration(migrations.Migration):
    dependencies = [("audit", "0001_initial")]
    operations = [migrations.RunSQL(SQL, REVERSE)]
