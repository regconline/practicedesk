"""Scheduled job (every 5 minutes): send due email, finish delayed MFA resets, daily audit checkpoints.

Safe to run twice at once: emails use row locks, resets use row locks, checkpoints are unique per day.
"""

from __future__ import annotations

from datetime import timedelta

from django.core.management import BaseCommand
from django.db import transaction
from django.utils import timezone

from core.context import Actor, actor_context, tenant_context


class Command(BaseCommand):
    help = "Run the 5-minute scheduled work."

    def handle(self, *args: object, **options: object) -> None:
        from accounts.models import MfaReset
        from accounts.services import complete_mfa_reset
        from audit.models import ChainHead
        from audit.services import write_checkpoint
        from notifications.services import send_due

        job = Actor(kind="job", label="scheduled-jobs")
        with actor_context(job):
            sent = send_due()
            done = 0
            for reset_id in MfaReset.objects.filter(
                status=MfaReset.Status.APPROVED, not_before__lte=timezone.now()
            ).values_list("pk", flat=True):
                with transaction.atomic():
                    reset = MfaReset.objects.select_for_update(skip_locked=True).filter(pk=reset_id).first()
                    if reset and reset.status == MfaReset.Status.APPROVED and reset.approved_by:
                        with tenant_context(reset.practice_id, actor=job):
                            reset.not_before = None
                            complete_mfa_reset(reset, reset.approved_by)
                            done += 1
            # Checkpoint yesterday's chains once the day has closed.
            day = timezone.localdate() - timedelta(days=1)
            checkpoints = 0
            for chain_key in ChainHead.objects.values_list("chain_key", flat=True):
                with tenant_context(chain_key or None, actor=job):
                    if write_checkpoint(chain_key, day):
                        checkpoints += 1
        self.stdout.write(f"emails sent={sent} mfa_resets={done} checkpoints={checkpoints}")
