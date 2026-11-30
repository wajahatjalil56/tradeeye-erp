from collections import defaultdict

from django.core.management.base import BaseCommand

from hr.bank_evidence import configured_scope
from hr.models import BankBatch


class Command(BaseCommand):
    help = "Report duplicate and unresolved bank evidence for review without modifying batches or journals."

    def handle(self, *args, **options):
        by_payment = defaultdict(list)
        for batch in BankBatch.objects.exclude(evidence={}).select_related("evidence_claim").order_by("pk").iterator():
            claim = getattr(batch, "evidence_claim", None)
            if claim:
                payment_id = claim.payment_id
                scope = (claim.provider, claim.debit_account)
            elif key := batch.evidence.get("payment_key"):
                payment_id = key["payment_id"]
                scope = (key["provider"], key["debit_account"])
            else:
                payment_id = batch.evidence.get("evidence_id")
                scope = configured_scope(batch.bank_id)
            if payment_id:
                by_payment[payment_id].append((batch, scope))

        duplicates = unresolved = 0
        for rows in by_payment.values():
            by_scope = defaultdict(list)
            for batch, scope in rows:
                by_scope[scope or (batch.bank_id,)].append(batch)
            for batches in by_scope.values():
                if len(batches) > 1:
                    duplicates += 1
                    self.report("Duplicate evidence", batches)
            if len(by_scope) > 1 and any(scope is None for _, scope in rows):
                unresolved += 1
                self.report("Possible cross-account duplicate with unresolved legacy scope", [batch for batch, _ in rows])
        self.stdout.write(f"Duplicate groups: {duplicates}. Unresolved cross-account groups: {unresolved}.")

    def report(self, label, batches):
        details = ", ".join(f"batch={batch.pk} journal={batch.journal_id or 'unposted'}" for batch in batches)
        self.stdout.write(f"{label}: {details}")
