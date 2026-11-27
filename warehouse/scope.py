from django.db.models import Q
from rest_framework.exceptions import PermissionDenied

from warehouse.models import WarehouseScope


def allowed_warehouses(user, tenant):
    scope = WarehouseScope.objects.filter(
        membership__tenant=tenant, membership__user=user, membership__active=True,
    ).first()
    if scope is None:
        return None
    return scope.warehouses.filter(tenant=tenant).values_list("pk", flat=True)


def restrict(queryset, user, tenant, path):
    allowed = allowed_warehouses(user, tenant)
    return queryset if allowed is None else queryset.filter(**{f"{path}__in": allowed})


def restrict_movements(queryset, user, tenant):
    allowed = allowed_warehouses(user, tenant)
    if allowed is not None:
        for endpoint in ("source", "destination"):
            queryset = queryset.filter(Q(**{f"{endpoint}__isnull": True}) | Q(**{f"{endpoint}__warehouse_id__in": allowed}))
    return queryset


def require_warehouses(user, tenant, *warehouses):
    allowed = allowed_warehouses(user, tenant)
    if allowed is not None:
        requested = set(warehouses)
        if not requested or allowed.filter(pk__in=requested).count() != len(requested):
            raise PermissionDenied("Warehouse access is required for every location in the operation.")


def require_locations(user, tenant, *locations):
    from masterdata.models import Location

    allowed = allowed_warehouses(user, tenant)
    if allowed is None:
        return
    ids = set(locations) - {None}
    if Location.objects.filter(tenant=tenant, warehouse_id__in=allowed, pk__in=ids).count() != len(ids):
        raise PermissionDenied("Warehouse access is required for every location in the operation.")


def restrict_operations(queryset, user, tenant):
    allowed = allowed_warehouses(user, tenant)
    if allowed is None:
        return queryset
    through = queryset.model.warehouses.through.objects
    return queryset.filter(pk__in=through.filter(warehouse_id__in=allowed).values("operation_id")).exclude(
        pk__in=through.exclude(warehouse_id__in=allowed).values("operation_id")
    )


def entity_warehouses(tenant, entity):
    from masterdata.models import Warehouse

    return Warehouse.objects.filter(tenant=tenant, inventory_assignment__entity_id=entity).values_list("pk", flat=True)
