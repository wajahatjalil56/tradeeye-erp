from django.db import transaction
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from identity.models import AuditEvent
from identity.security import authorize
from masterdata.models import Location

from .models import MAX_QUANTITY, Batch, LedgerEntry, StockBalance, StockMovement


class ReferenceConflict(APIException):
    status_code = 409
    default_detail = "Reference already used with a different movement payload."
    default_code = "reference_conflict"


def require(user, tenant, action):
    if not authorize(user, tenant, "inventory", action):
        raise PermissionDenied("Inventory permission required.")


def check_retry(movement, payload):
    if any(getattr(movement, field) != value for field, value in payload.items()):
        raise ReferenceConflict()
    return movement, False


@transaction.atomic
def post_movement(user, tenant, reference, kind, entity, batch, quantity, source=None, destination=None):
    require(user, tenant, "post")
    payload = {
        "kind": kind, "entity_id": entity, "batch_id": batch, "quantity": quantity,
        "source_id": source, "destination_id": destination,
    }
    existing = StockMovement.objects.filter(tenant=tenant, reference=reference).first()
    if existing is not None:
        return check_retry(existing, payload)

    if not Batch.objects.filter(
        pk=batch, entity_id=entity, entity__tenant=tenant, product__tenant=tenant,
        product__active=True, product__is_active=True, product__deleted_at__isnull=True,
    ).exists():
        raise ValidationError({"batch": "Batch must belong to the legal entity and have an active product."})

    location_ids = {location for location in (source, destination) if location is not None}
    locations = Location.objects.filter(
        pk__in=location_ids, tenant=tenant, is_active=True, deleted_at__isnull=True,
        warehouse__tenant=tenant, warehouse__active=True, warehouse__is_active=True,
        warehouse__deleted_at__isnull=True, warehouse__inventory_assignment__entity_id=entity,
    )
    if locations.count() != len(location_ids):
        raise ValidationError({"locations": "Locations must be active and assigned to this legal entity."})

    movement, created = StockMovement.objects.get_or_create(
        tenant=tenant, reference=reference, defaults={**payload, "posted_by": user}
    )
    if not created:
        return check_retry(movement, payload)

    # Lock in the same order for receipts, issues and opposing transfers.
    balances = {}
    for location_id in sorted(location_ids):
        balance, _ = StockBalance.objects.select_for_update().get_or_create(
            batch_id=batch, location_id=location_id, defaults={"quantity": 0}
        )
        balances[location_id] = balance

    entries = []
    for location_id, delta in ((source, -quantity), (destination, quantity)):
        if location_id is None:
            continue
        balance = balances[location_id]
        balance.quantity += delta
        if balance.quantity < 0:
            raise ValidationError({"quantity": "Insufficient stock."})
        if balance.quantity > MAX_QUANTITY:
            raise ValidationError({"quantity": "Resulting location balance exceeds the supported limit."})
        balance.save(update_fields=["quantity"])
        entries.append(
            LedgerEntry(movement=movement, location_id=location_id, delta=delta, balance_after=balance.quantity)
        )
    LedgerEntry.objects.bulk_create(entries)
    AuditEvent.objects.create(
        tenant=tenant, actor=user, action=f"inventory.{kind}", target=str(movement.pk),
        details={"reference": str(reference), "entity": entity, "batch": batch},
    )
    return movement, True
