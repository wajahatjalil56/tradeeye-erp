import time
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections
from supportdesk.services import sweep

class Command(BaseCommand):
    help = "Process persisted SLA timers once, or periodically in a dedicated development worker."
    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=500)
        parser.add_argument("--watch", action="store_true")
        parser.add_argument("--interval", type=int, default=60)
    def handle(self, *args, **options):
        if not 1<=options["limit"]<=10000 or not 5<=options["interval"]<=3600:
            raise CommandError("limit 1-10000 and interval 5-3600 required")
        try:
            while True:
                close_old_connections()
                self.stdout.write(f"Emitted {sweep(options['limit'])} SLA events")
                if not options["watch"]:
                    break
                time.sleep(options["interval"])
        except KeyboardInterrupt:
            self.stdout.write("SLA worker stopped")
