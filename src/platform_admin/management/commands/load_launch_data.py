"""Load the launch plans and draft legal texts into an empty database. Never overwrites edits."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from django.core.management import BaseCommand
from django.db import transaction
from django.utils import timezone

from platform_admin.models import LegalDocument
from subscriptions.models import Plan, PlanPriceBand

DATA = Path(__file__).resolve().parents[2] / "launch_data.json"


class Command(BaseCommand):
    help = "Load launch plans and draft legal texts if none exist."

    @transaction.atomic
    def handle(self, *args: object, **options: object) -> None:
        data = json.loads(DATA.read_text())
        if not Plan.objects.exists():
            for p in data["plans"]:
                bands = p.pop("bands")
                p["vat_rate_percent"] = Decimal(p["vat_rate_percent"])
                plan = Plan.objects.create(**p)
                for up_to, price in bands:
                    PlanPriceBand.objects.create(plan=plan, up_to_consultations=up_to, price_cents=price)
            self.stdout.write("Loaded launch plans.")
        for doc in data["legal"]:
            if not LegalDocument.objects.filter(kind=doc["kind"]).exists():
                LegalDocument.objects.create(
                    **doc, needs_legal_review=True, is_current=True, published_at=timezone.now()
                )
                self.stdout.write(f"Loaded draft {doc['kind']} text (marked for legal review).")
