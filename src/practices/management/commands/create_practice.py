"""RegC: create a practice and email the owner a 48-hour invitation."""

from __future__ import annotations

from typing import Any

from django.core.management import BaseCommand, CommandError

from accounts.models import User
from practices.services import create_practice
from subscriptions.models import Plan


class Command(BaseCommand):
    help = "Create a practice and invite its owner."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--name", required=True)
        parser.add_argument("--slug", required=True)
        parser.add_argument("--plan", required=True, help="Plan code, e.g. solo or practice")
        parser.add_argument("--owner-name", required=True)
        parser.add_argument("--owner-email", required=True)
        parser.add_argument("--owner-does-not-consult", action="store_true")
        parser.add_argument("--created-by", required=True, help="Email of the RegC admin doing this")

    def handle(self, *args: object, **o: Any) -> None:
        admin = User.objects.filter(email=o["created_by"].lower()).first()
        plan = Plan.objects.filter(code=o["plan"]).first()
        if admin is None or plan is None:
            raise CommandError("Unknown RegC admin or plan.")
        practice, _ = create_practice(
            name=o["name"],
            slug=o["slug"],
            plan=plan,
            owner_name=o["owner_name"],
            owner_email=o["owner_email"],
            owner_practises=not o["owner_does_not_consult"],
            created_by=admin,
        )
        self.stdout.write(self.style.SUCCESS(f"Created {practice.name}; the owner was emailed an invitation."))
