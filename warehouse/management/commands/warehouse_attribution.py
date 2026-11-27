import json
from collections import Counter

from django.core.management.base import BaseCommand

from warehouse.attribution import inventory_attribution


class Command(BaseCommand):
    help = "List warehouse operation attribution and optionally backfill single-warehouse matches"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Persist only deterministic single-warehouse links")

    def handle(self, *args, **options):
        rows = inventory_attribution(apply=options["apply"])
        counts = Counter(row["model"] for row in rows)
        matched = sum(row["reason"] is None for row in rows)
        self.stdout.write(json.dumps({
            "missing_by_model": dict(counts),
            "deterministic": matched,
            "applied": matched if options["apply"] else 0,
            "matches": [row for row in rows if row["reason"] is None],
            "review": [row for row in rows if row["reason"] is not None],
        }, indent=2))
