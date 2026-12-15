from django.db import connection, transaction
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404

from identity.models import AuditEvent
from identity.security import authorize
from masterdata.models import Location
from warehouse.scope import require_locations

from .models import MAX_QUANTITY, Batch, LedgerEntry, StockBalance, StockHold, StockMovement, StockRelease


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


def locked_balances():
    return StockBalance.objects.select_for_update(of=("self",))


def lock_opening_valuation(product_id, *, exclusive=False):
    # Movements share this lock. An opening snapshot alone takes it exclusively.
    function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {function}(hashtextextended(%s, 0))", [f"warehouse-opening:{product_id}"])


def lock_recall(tenant_id, *, exclusive=False):
    # Recall takes the exclusive lock without taking stock-balance locks.
    sql = (
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))" if exclusive
        else "SELECT pg_advisory_xact_lock_shared(hashtextextended(%s, 0))"
    )
    with connection.cursor() as cursor:
        cursor.execute(sql, [f"manufacturing-recall:{tenant_id}"])


def require_unrecalled(batch_id):
    from manufacturing.models import RecallLot

    if RecallLot.objects.filter(lot_id=batch_id).exists():
        raise ValidationError("This stock lot is recalled.")


def audit_hold(user, hold, action, reason):
    AuditEvent.objects.create(
        tenant_id=hold.tenant_id, actor=user, action=f"inventory.{action}", target=str(hold.pk),
        details={"reference": str(hold.reference), "quantity": str(hold.quantity), "reason": reason},
    )


def retry_hold(hold, requested):
    balance = hold.balance
    original = (
        balance.batch.entity_id, balance.location.warehouse_id, balance.location_id,
        balance.batch_id, hold.quantity, hold.reason,
    )
    if original != requested:
        raise ReferenceConflict("Reference already used with a different hold payload.")
    return hold, False


@transaction.atomic
def hold_stock(user, tenant, reference, entity, warehouse, location, batch, quantity, reason):
    require(user, tenant, "hold")
    require_locations(user, tenant, location)
    requested = (entity, warehouse, location, batch, quantity, reason)
    existing = StockHold.for_tenant(tenant).filter(reference=reference).first()
    if existing is not None:
        return retry_hold(existing, requested)

    balance = locked_balances().for_tenant(tenant).filter(
        batch_id=batch, batch__entity_id=entity, batch__product__active=True,
        batch__product__is_active=True, batch__product__deleted_at__isnull=True,
        location_id=location, location__is_active=True, location__deleted_at__isnull=True,
        location__warehouse_control__isnull=True,
        location__warehouse_id=warehouse, location__warehouse__active=True,
        location__warehouse__is_active=True, location__warehouse__deleted_at__isnull=True,
    ).first()
    if balance is None:
        raise ValidationError({"balance": "Use an existing stock balance within the active warehouse, location and entity."})

    hold, created = StockHold.objects.get_or_create(
        tenant=tenant, reference=reference,
        defaults={"balance": balance, "quantity": quantity, "reason": reason, "held_by": user},
    )
    if not created:
        if not StockHold.for_tenant(tenant).filter(pk=hold.pk).exists():
            raise ReferenceConflict("Reference already used by another hold.")
        return retry_hold(hold, requested)
    lock_recall(tenant.pk)
    require_unrecalled(batch)
    if quantity > balance.available_quantity:
        raise ValidationError({"quantity": "Insufficient available stock."})
    balance.held_quantity += quantity
    balance.save(update_fields=["held_quantity"])
    audit_hold(user, hold, "hold", reason)
    return hold, True


@transaction.atomic
def release_stock(user, tenant, hold_id, reason):
    require(user, tenant, "release")
    hold = get_object_or_404(StockHold.for_tenant(tenant), pk=hold_id)
    require_locations(user, tenant, hold.balance.location_id)
    balance = get_object_or_404(locked_balances().for_tenant(tenant), pk=hold.balance_id)
    existing = StockRelease.objects.filter(hold=hold).first()
    if existing is not None:
        if existing.reason != reason:
            raise ReferenceConflict("This hold was already released with a different reason.")
        return existing
    release = StockRelease.objects.create(hold=hold, reason=reason, released_by=user)
    balance.held_quantity -= hold.quantity
    balance.save(update_fields=["held_quantity"])
    audit_hold(user, hold, "release", reason)
    return release


@transaction.atomic
def post_movement(user, tenant, reference, kind, entity, batch, quantity, source=None, destination=None, *,
                  controlled=False, manufacturing_release=False):
    require(user, tenant, "post")
    require_locations(user, tenant, source, destination)
    payload = {
        "kind": kind, "entity_id": entity, "batch_id": batch, "quantity": quantity,
        "source_id": source, "destination_id": destination,
    }
    existing = StockMovement.objects.filter(tenant=tenant, reference=reference).first()
    if existing is not None:
        return check_retry(existing, payload)

    product_id = Batch.objects.filter(
        pk=batch, entity_id=entity, entity__tenant=tenant, product__tenant=tenant,
        product__active=True, product__is_active=True, product__deleted_at__isnull=True,
    ).values_list("product_id", flat=True).first()
    if product_id is None:
        raise ValidationError({"batch": "Batch must belong to the legal entity and have an active product."})
    lock_recall(tenant.pk)
    require_unrecalled(batch)
    lock_opening_valuation(product_id)
    from manufacturing.models import Run

    if not manufacturing_release and Run.objects.filter(
        output_id=batch, release__isnull=True,
    ).exists():
        raise ValidationError("Finished goods require manufacturing quality release.")

    location_ids = {location for location in (source, destination) if location is not None}
    locations = Location.objects.filter(
        pk__in=location_ids, tenant=tenant, is_active=True, deleted_at__isnull=True,
        warehouse__tenant=tenant, warehouse__active=True, warehouse__is_active=True,
        warehouse__deleted_at__isnull=True, warehouse__inventory_assignment__entity_id=entity,
    )
    if not controlled:
        locations = locations.filter(warehouse_control__isnull=True)
    if locations.count() != len(location_ids):
        raise ValidationError({"locations": "Locations must be active, assigned to this legal entity and eligible for this movement."})

    movement, created = StockMovement.objects.get_or_create(
        tenant=tenant, reference=reference, defaults={**payload, "posted_by": user}
    )
    if not created:
        return check_retry(movement, payload)

    # Lock in the same order for receipts, issues and opposing transfers.
    balances = {}
    for location_id in sorted(location_ids):
        balance, _ = locked_balances().get_or_create(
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
        if balance.quantity < balance.held_quantity:
            raise ValidationError({"quantity": "Insufficient available stock."})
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
