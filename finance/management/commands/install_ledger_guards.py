from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction


class Command(BaseCommand):
    help = "Install PostgreSQL ledger integrity triggers after migrations"

    @transaction.atomic
    def handle(self, *args, **options):
        if connection.vendor != "postgresql":
            raise CommandError("Ledger guards require PostgreSQL")
        sql = Path(__file__).resolve().parents[2] / "ledger_guards.sql"
        with connection.cursor() as cursor:
            cursor.execute(sql.read_text(encoding="utf-8"))
        if options["verbosity"]:
            self.stdout.write("Ledger guards installed")
