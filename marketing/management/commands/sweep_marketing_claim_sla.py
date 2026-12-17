from django.core.management.base import BaseCommand

from marketing.claim_sla import sweep


class Command(BaseCommand):
    help = "Record overdue marketing claim escalations in the claim timeline."

    def handle(self, *args, **options):
        self.stdout.write(f"Recorded {sweep()} marketing claim escalation(s).")
