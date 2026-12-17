from django.core.management.base import BaseCommand,CommandError
from django.db import transaction
from django.contrib.auth import get_user_model
from django.utils import timezone
from identity.models import Tenant,Role,RolePermission,Membership
from intelligence.models import ScopeGrant,SCOPE_CHOICES
from intelligence.registry import DEFINITIONS,AGENT_CONFIG
from intelligence.security import validate_scope,RESOURCE
from intelligence.engine import audit

ACTIONS=["registry","refresh","publish","reconcile","lineage","export","sensitive_aggregate"]+[
    "read_"+k for k,v in DEFINITIONS.items() if v.status=="available"]+["agent_"+k for k in AGENT_CONFIG]

class Command(BaseCommand):
    help="Trusted maintenance: grant/revoke explicit role actions or a user's exact scope. Never auto-grants all."
    def add_arguments(self,p):
        p.add_argument("tenant_slug")
        group=p.add_mutually_exclusive_group(required=True)
        group.add_argument("--role")
        group.add_argument("--user")
        p.add_argument("--actions",nargs="+",choices=ACTIONS)
        p.add_argument("--kind",choices=[k for k,_ in SCOPE_CHOICES])
        p.add_argument("--scope-id",type=int)
        p.add_argument("--revoke",action="store_true")
    @transaction.atomic
    def handle(self,*args,**o):
        t=Tenant.objects.select_for_update().filter(slug=o["tenant_slug"],active=True).first()
        if not t:
            raise CommandError("Unknown active tenant")
        if o["role"]:
            if not o["actions"] or o["kind"] or o["scope_id"] is not None:
                raise CommandError("Role mode requires actions only")
            role=Role.objects.filter(tenant=t,code=o["role"]).first()
            if not role:
                raise CommandError("Unknown role")
            for action in set(o["actions"]):
                qs=RolePermission.objects.filter(tenant=t,role=role,resource=RESOURCE,action=action)
                if o["revoke"]:
                    qs.delete()
                else:
                    RolePermission.objects.get_or_create(tenant=t,role=role,resource=RESOURCE,action=action)
        else:
            if o["actions"] or o["kind"] is None or o["scope_id"] is None:
                raise CommandError("User mode requires --kind and --scope-id only")
            user=get_user_model().objects.filter(username=o["user"],is_active=True).first()
            if not user or not Membership.objects.filter(tenant=t,user=user,active=True,role__tenant=t).exists():
                raise CommandError("Active tenant membership required")
            validate_scope(t,o["kind"],o["scope_id"])
            if o["revoke"]:
                ScopeGrant.objects.filter(tenant=t,user=user,kind=o["kind"],scope_id=o["scope_id"]).update(active=False,changed_at=timezone.now())
            else:
                ScopeGrant.objects.update_or_create(tenant=t,user=user,kind=o["kind"],
                    scope_id=o["scope_id"],defaults={"active":True})
            # Command audit target is the affected user. The operator identity
            # is governed by shell/infra audit, not falsely attributed to user.
        self.stdout.write(self.style.SUCCESS("Explicit grant change applied; retain operator audit log"))
