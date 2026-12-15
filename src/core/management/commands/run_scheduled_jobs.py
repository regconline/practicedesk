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
            # Per-practice work: booking holds, reminders and registration rechecks.
            from bookings import services as booking_services
            from operations.views import escalate_overdue
            from portal.models import DocumentShare, PortalCode
            from practices.models import Practice
            from practices.setup import expire_due_checks

            practice_work = 0
            for practice in Practice.objects.exclude(status=Practice.Status.CANCELLED):
                with tenant_context(practice.pk, actor=job):
                    practice_work += booking_services.expire_holds()
                    practice_work += booking_services.warn_staff_before_hold_ends()
                    practice_work += booking_services.send_reminders(practice)
                    practice_work += expire_due_checks()
                    practice_work += escalate_overdue()
                    practice_work += DocumentShare.objects.filter(
                        status__in=["sent", "opened"], expires_at__lte=timezone.now()
                    ).update(status="expired")
                    PortalCode.objects.filter(expires_at__lte=timezone.now() - timedelta(days=1)).delete()
            # RegC billing: last month's bills (idempotent) and the grace-period pause/resume.
            from subscriptions import services as subs

            last_month = subs.month_start(subs.month_start(timezone.localdate()) - timedelta(days=1))
            for practice in Practice.objects.exclude(status=Practice.Status.CANCELLED):
                subs.bill_month(practice, last_month)
            subs.apply_grace()
            # Checkpoint yesterday's chains once the day has closed.
            day = timezone.localdate() - timedelta(days=1)
            checkpoints = 0
            for chain_key in ChainHead.objects.values_list("chain_key", flat=True):
                with tenant_context(chain_key or None, actor=job):
                    if write_checkpoint(chain_key, day):
                        checkpoints += 1
        self.stdout.write(
            f"emails sent={sent} mfa_resets={done} practice_items={practice_work} checkpoints={checkpoints}"
        )
