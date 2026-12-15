"""Load an official ICD-10 file (CSV) as a new, inactive release. Activate it only after confirming its licence.

Expected columns (SA Master Industry Table style): ICD10_Code, WHO_Full_Desc, Valid_Clinical_Use, Valid_Primary.
"""

from __future__ import annotations

import csv
from typing import Any

from django.core.management import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from clinical.models import ICD10Code, ICD10Release


class Command(BaseCommand):
    help = "Import an ICD-10 CSV as a new release."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("path")
        parser.add_argument("--release", required=True, help="Release name, e.g. SA-MIT-2026-01")
        parser.add_argument("--source", required=True)
        parser.add_argument("--licence-confirmed-by", default="")
        parser.add_argument("--activate", action="store_true")

    @transaction.atomic
    def handle(self, *args: object, **o: Any) -> None:
        if ICD10Release.objects.filter(version=o["release"]).exists():
            raise CommandError("That version is already loaded.")
        if o["activate"] and not o["licence_confirmed_by"]:
            raise CommandError("Confirm the licence (--licence-confirmed-by) before activating.")
        release = ICD10Release.objects.create(
            version=o["release"],
            source=o["source"],
            licence_confirmed_by=o["licence_confirmed_by"],
            licence_confirmed_on=timezone.localdate() if o["licence_confirmed_by"] else None,
        )
        yes = {"Y", "YES", "TRUE", "1"}
        batch = []
        with open(o["path"], newline="", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                code = (row.get("ICD10_Code") or row.get("code") or "").strip()
                if not code:
                    continue
                batch.append(
                    ICD10Code(
                        release=release,
                        code=code,
                        description=(row.get("WHO_Full_Desc") or row.get("description") or "").strip()[:300],
                        valid_clinical=(row.get("Valid_Clinical_Use") or "Y").strip().upper() in yes,
                        valid_primary=(row.get("Valid_Primary") or "Y").strip().upper() in yes,
                    )
                )
        ICD10Code.objects.bulk_create(batch, batch_size=2000)
        release.code_count = len(batch)
        if o["activate"]:
            ICD10Release.objects.filter(is_active=True).update(is_active=False)
            release.is_active = True
        release.save()
        self.stdout.write(
            self.style.SUCCESS(
                f"Loaded {len(batch)} codes as {release.version}{' (active)' if release.is_active else ''}."
            )
        )
