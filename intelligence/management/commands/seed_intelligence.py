from django.core.management.base import BaseCommand
from intelligence.engine import seed_registry
from intelligence.registry import DEFINITIONS,AGENT_CONFIG

class Command(BaseCommand):
    help="Load immutable versioned KPI and agent catalog from source."
    def handle(self,*args,**options):
        seed_registry()
        self.stdout.write(self.style.SUCCESS(f"{len(DEFINITIONS)} KPI definitions; {len(AGENT_CONFIG)} agent profiles"))
