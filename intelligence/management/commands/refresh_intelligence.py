from datetime import date
import uuid
from django.core.management.base import BaseCommand,CommandError
from django.contrib.auth import get_user_model
from identity.models import Tenant
from intelligence.registry import DEFINITIONS
from intelligence.engine import refresh

class Command(BaseCommand):
    help="Refresh explicitly selected KPIs as an existing authorized service principal."
    def add_arguments(self,p):
        p.add_argument("tenant_slug")
        p.add_argument("username")
        p.add_argument("--kind",required=True)
        p.add_argument("--scope-id",required=True,type=int)
        p.add_argument("--start",required=True,type=date.fromisoformat)
        p.add_argument("--end",required=True,type=date.fromisoformat)
        p.add_argument("--metrics",required=True,nargs="+",choices=[k for k,v in DEFINITIONS.items() if v.status=="available"])
    def handle(self,*args,**o):
        t=Tenant.objects.filter(slug=o["tenant_slug"],active=True).first()
        u=get_user_model().objects.filter(username=o["username"],is_active=True).first()
        if not t or not u:
            raise CommandError("Unknown active tenant or service principal")
        for metric in dict.fromkeys(o["metrics"]):
            obj=refresh(u,t,metric,o["kind"],o["scope_id"],o["start"],o["end"],uuid.uuid4())
            self.stdout.write(f"{metric}: snapshot={obj.pk} revision={obj.revision} status={obj.payload['status']}")
