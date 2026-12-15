"""Run by the migrate job before each release, as the owner (migration) role.

1. Creates or updates the app's login role: not a superuser, cannot bypass row-level security,
   owns nothing.
2. Applies migrations (which create tables and row-level security policies).
3. Grants the app role only the access it needs; the audit tables are insert-and-read only.
4. Loads the launch plans and a draft confidentiality undertaking if none exist yet.
"""

from __future__ import annotations

import os
import re

from django.core.management import BaseCommand, CommandError, call_command
from django.db import connection, transaction
from psycopg import sql

APPEND_ONLY_TABLES = ("audit_auditevent", "audit_checkpoint")


class Command(BaseCommand):
    help = "Create the app role, migrate, and apply grants."

    def handle(self, *args: object, **options: object) -> None:
        app_user = os.environ.get("APP_DB_USER", "pd_app")
        app_password = os.environ.get("APP_DB_PASSWORD", "")
        if not re.fullmatch(r"[a-z_][a-z0-9_]{1,30}", app_user):
            raise CommandError("APP_DB_USER is not a valid role name.")
        if connection.settings_dict["USER"] == app_user:
            raise CommandError("Run this as the migration role, not the app role.")

        self.ensure_app_role(app_user, app_password)
        call_command("migrate", interactive=False, verbosity=1)
        self.apply_grants(app_user)
        call_command("createcachetable", verbosity=0)
        self.apply_grants(app_user)  # cache table created after the first grant
        call_command("load_launch_data", verbosity=1)
        self.stdout.write(self.style.SUCCESS("Database ready."))

    def ensure_app_role(self, role: str, password: str) -> None:
        with connection.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [role])
            exists = cur.fetchone() is not None
            if not exists and not password:
                raise CommandError("APP_DB_PASSWORD is required to create the app role.")
            if not exists:
                cur.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS").format(
                        sql.Identifier(role), sql.Literal(password)
                    )
                )
                self.stdout.write(f"Created role {role}.")
            else:
                cur.execute(
                    "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname = %s", [role]
                )
                row = cur.fetchone()
                if row is None or any(row):
                    raise CommandError(
                        f"The app role {role} must not be a superuser, bypass row-level security, or create roles "
                        "or databases. Fix the role before deploying."
                    )
                if password:
                    cur.execute(
                        sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(password))
                    )

    @transaction.atomic
    def apply_grants(self, role: str) -> None:
        ident = sql.Identifier(role)
        db = sql.Identifier(connection.settings_dict["NAME"])
        with connection.cursor() as cur:
            cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(db, ident))
            cur.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(ident))
            cur.execute(sql.SQL("REVOKE CREATE ON SCHEMA public FROM {}").format(ident))
            cur.execute(
                sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(ident)
            )
            cur.execute(sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(ident))
            for table in APPEND_ONLY_TABLES:
                cur.execute(
                    sql.SQL("REVOKE UPDATE, DELETE, TRUNCATE ON {} FROM {}").format(sql.Identifier(table), ident)
                )
            # Migration bookkeeping is never changed by the app.
            cur.execute(sql.SQL("REVOKE INSERT, UPDATE, DELETE ON django_migrations FROM {}").format(ident))
