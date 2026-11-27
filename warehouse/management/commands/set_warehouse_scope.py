from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from identity.models import AuditEvent, Membership
from masterdata.models import Warehouse
from warehouse.models import WarehouseScope


class Command(BaseCommand):
    help = "Restrict a membership to explicitly listed warehouses in its tenant"

    def add_arguments(self, parser):
        parser.add_argument("membership", type=int)
        parser.add_argument("warehouse", nargs="*", type=int)
        parser.add_argument("--actor", required=True, type=int)

    @transaction.atomic
    def handle(self, *args, **options):
        membership = Membership.objects.select_for_update().filter(pk=options["membership"], active=True).first()
        if membership is None:
            raise CommandError("Active membership not found.")
        actor = Membership.objects.filter(tenant=membership.tenant, user_id=options["actor"], active=True).first()
        if actor is None:
            raise CommandError("Actor must be an active member of the same tenant.")
        warehouses = list(Warehouse.objects.filter(pk__in=options["warehouse"], tenant=membership.tenant))
        if len(warehouses) != len(set(options["warehouse"])):
            raise CommandError("All warehouses must belong to this membership's tenant.")
        scope, _ = WarehouseScope.objects.get_or_create(membership=membership)
        scope.warehouses.set(warehouses)
        AuditEvent.objects.create(
            tenant=membership.tenant, actor=actor.user, action="warehouse.scope", target=str(membership.pk),
            details={"warehouses": sorted(warehouse.pk for warehouse in warehouses)},
        )
        self.stdout.write(f"Membership {membership.pk} restricted to {len(warehouses)} warehouses.")
