"""Create a RegC admin. The password is typed at the prompt; it is never passed on the command line or logged."""

from __future__ import annotations

import getpass
from typing import Any

from allauth.account.models import EmailAddress
from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError
from django.core.management import BaseCommand, CommandError

from accounts.models import User


class Command(BaseCommand):
    help = "Create a RegC Digital admin account (they must add a passkey or authenticator app at first sign-in)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--email", required=True)
        parser.add_argument("--name", required=True)

    def handle(self, *args: object, **o: Any) -> None:
        email = o["email"].strip().lower()
        if User.objects.filter(email=email).exists():
            raise CommandError("An account with that email already exists.")
        password = getpass.getpass("Password (12+ characters): ")
        if password != getpass.getpass("Repeat password: "):
            raise CommandError("The passwords don't match.")
        candidate = User(email=email, full_name=o["name"])
        try:
            password_validation.validate_password(password, candidate)
        except ValidationError as exc:
            raise CommandError(" ".join(exc.messages)) from exc
        user = User.objects.create_user(email, password, full_name=o["name"], is_staff=True, is_regc_admin=True)
        EmailAddress.objects.create(user=user, email=email, verified=True, primary=True)
        self.stdout.write(
            self.style.SUCCESS(f"Created RegC admin {user.full_name}. Sign in and add a passkey or authenticator app.")
        )
