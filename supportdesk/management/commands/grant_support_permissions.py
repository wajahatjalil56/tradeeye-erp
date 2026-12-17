from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from identity.models import Tenant, Role, RolePermission
from supportdesk.services import ACTIONS, RESOURCE

class Command(BaseCommand):
    help = "Add explicitly selected support actions to an existing tenant role."
    def add_arguments(self, parser):
        parser.add_argument("tenant_slug")
        parser.add_argument("role_code")
        parser.add_argument("--actions", nargs="+", choices=ACTIONS, required=True)
    @transaction.atomic
    def handle(self, *args, **opts):
        tenant=Tenant.objects.filter(slug=opts["tenant_slug"],active=True).first()
        if tenant is None:
            raise CommandError("Unknown active tenant")
        role=Role.objects.filter(tenant=tenant,code=opts["role_code"]).first()
        if role is None:
            raise CommandError("Unknown role in this tenant")
        for action in set(opts["actions"]):
            RolePermission.objects.get_or_create(tenant=tenant,role=role,
                resource=RESOURCE,action=action)
        self.stdout.write(self.style.SUCCESS("Permissions assigned to selected role"))
