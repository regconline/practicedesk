"""Check every audit chain and checkpoint. Exits with an error if anything was changed."""

from __future__ import annotations

from django.core.management import BaseCommand, CommandError

from audit.models import ChainHead, Checkpoint
from audit.services import verify_chain, verify_checkpoint
from core.context import Actor, platform_audit_context, tenant_context


class Command(BaseCommand):
    help = "Verify the audit hash chains and signed checkpoints."

    def handle(self, *args: object, **options: object) -> None:
        problems: list[str] = []
        job = Actor(kind="job", label="verify-audit")
        for chain_key in ChainHead.objects.values_list("chain_key", flat=True):
            if chain_key == 0:
                with platform_audit_context():
                    report = verify_chain(0)
                    bad_cps = [cp for cp in Checkpoint.objects.filter(chain_key=0) if not verify_checkpoint(cp)]
            else:
                with tenant_context(chain_key, actor=job):
                    report = verify_chain(chain_key)
                    bad_cps = [cp for cp in Checkpoint.objects.filter(chain_key=chain_key) if not verify_checkpoint(cp)]
            if not report.ok:
                problems.append(f"chain {chain_key}: broken at entry {report.first_bad_seq}")
            problems += [f"chain {chain_key}: checkpoint {cp.day} does not match" for cp in bad_cps]
            if options.get("verbosity", 1):
                self.stdout.write(f"chain {chain_key}: {report.checked} entries {'OK' if report.ok else 'BROKEN'}")
        if problems:
            raise CommandError("; ".join(problems))
        self.stdout.write(self.style.SUCCESS("Audit trail intact."))
