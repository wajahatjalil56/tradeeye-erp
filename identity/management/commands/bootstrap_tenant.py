from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from identity.models import Tenant, Role, RolePermission, Membership

class Command(BaseCommand):
    help = "Create initial tenant and admin membership (development only)"
    def add_arguments(self, parser):
        parser.add_argument("--slug", required=True)
        parser.add_argument("--name", required=True)
        parser.add_argument("--username", required=True)
        parser.add_argument("--password", required=True)
    @transaction.atomic
    def handle(self, *args, **opts):
        if Tenant.objects.filter(slug=opts["slug"]).exists():
            raise CommandError("Tenant slug already exists")
        User = get_user_model()
        if User.objects.filter(username=opts["username"]).exists():
            raise CommandError("Username already exists")
        tenant = Tenant.objects.create(slug=opts["slug"], name=opts["name"])
        user = User.objects.create_user(username=opts["username"], password=opts["password"])
        role = Role.objects.create(tenant=tenant, code="tenant-admin", name="Tenant Administrator")
        for resource in ("membership", "role"):
            RolePermission.objects.create(tenant=tenant, role=role, resource=resource, action="read")
        Membership.objects.create(tenant=tenant, user=user, role=role)
        self.stdout.write(self.style.SUCCESS(f"Created tenant {tenant.slug} and user {user.username}"))