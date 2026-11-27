from decimal import Decimal
from json import dumps, loads

from django.db import transaction
from django.db.models import Max, Sum
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404

from identity.models import AuditEvent, LegalEntity
from identity.security import authorize
from inventory.models import Batch, LedgerEntry, WarehouseAssignment
from inventory.services import ReferenceConflict, locked_balances, post_movement
from masterdata.models import Location, Warehouse
from procurement.models import GoodsReceipt, GoodsReceiptLine, PurchaseOrder

from .models import AdjustmentPosting, ControlBin, CountSession, Operation, QuarantineCase, ReceivingPolicy, TransitShipment
from .scope import entity_warehouses, require_warehouses, restrict_operations


def require(user, tenant, action):
    if not authorize(user, tenant, "warehouse", action):
        raise PermissionDenied("Warehouse permission required.")


@transaction.atomic
def execute(user, tenant, command_kind, permission, command, reference, entity, **payload):
    require(user, tenant, permission)
    if not LegalEntity.objects.filter(pk=entity, tenant=tenant).exists():
        raise ValidationError({"entity": "Legal entity must belong to the tenant."})
    canonical = loads(dumps(payload, default=str))
    operation, created = Operation.objects.get_or_create(
        tenant=tenant, reference=reference,
        defaults={"kind": command_kind, "entity_id": entity, "actor": user, "payload": canonical},
    )
    if not created:
        if not restrict_operations(Operation.objects.filter(pk=operation.pk), user, tenant).exists():
            raise PermissionDenied("Warehouse access is required for this operation.")
        if (operation.kind, operation.entity_id, operation.payload) != (command_kind, entity, canonical):
            raise ReferenceConflict("Reference already used by a different warehouse operation.")
        return operation, False
    warehouses = command_warehouses(operation, command_kind, payload)
    require_warehouses(user, tenant, *warehouses)
    operation.warehouses.add(*warehouses)
    operation.result = command(operation, **payload)
    operation.save(update_fields=["result"])
    AuditEvent.objects.create(
        tenant=tenant, actor=user, action=f"warehouse.{command_kind}", target=str(operation.pk),
        details={"reference": str(reference), "entity": entity, **operation.result},
    )
    return operation, True


def command_warehouses(operation, kind, payload):
    from fulfillment.models import Pick
    from inventory.models import StockMovement

    from .models import DeliveryLine, DeliveryShipment, Packing

    tenant = operation.tenant
    entity = operation.entity_id
    warehouses = set(Location.objects.filter(
        tenant=tenant, pk__in=[payload[key] for key in ("source", "destination", "location", "transit") if payload.get(key)],
    ).values_list("warehouse_id", flat=True))

    scopes = {
        "close-order": (PurchaseOrder.objects.filter(tenant=tenant, entity_id=entity), "order", ["warehouse_id"]),
        "retain-rejected": (GoodsReceiptLine.objects.filter(receipt__tenant=tenant, receipt__order__entity_id=entity),
                            "grn_line", ["receipt__order__warehouse_id"]),
        "quarantine-disposition": (QuarantineCase.objects.filter(operation__tenant=tenant, operation__entity_id=entity),
                                  "case", ["receipt__destination__warehouse_id"]),
        "transit-receive": (TransitShipment.objects.filter(operation__tenant=tenant, operation__entity_id=entity),
                            "shipment", ["dispatch__source__warehouse_id", "destination__warehouse_id"]),
        "count-record": (CountSession.objects.filter(operation__tenant=tenant, operation__entity_id=entity),
                         "count", ["location__warehouse_id"]),
        "pack": (Pick.objects.filter(tenant=tenant, order__entity_id=entity), "pick", ["warehouse_id"]),
        "ship": (Packing.objects.filter(operation__tenant=tenant, operation__entity_id=entity), "packing", ["pick__warehouse_id"]),
        "delivery": (DeliveryShipment.objects.filter(operation__tenant=tenant, operation__entity_id=entity),
                     "shipment", ["packing__pick__warehouse_id"]),
        "inspect-return": (DeliveryLine.objects.filter(shipment__operation__tenant=tenant, shipment__operation__entity_id=entity),
                           "delivery_line", ["shipment__packing__pick__warehouse_id"]),
        "value-movement": (StockMovement.objects.filter(tenant=tenant, entity_id=entity),
                           "movement", ["source__warehouse_id", "destination__warehouse_id"]),
    }
    aliases = {"transit-discrepancy": "transit-receive", "count-approve": "count-record", "count-post": "count-record"}
    if kind in {"control-bin", "receiving-policy"}:
        warehouses.add(payload["warehouse"])
    elif kind == "adjust-post":
        draft = Operation.objects.filter(pk=payload["draft"], tenant=tenant, entity_id=entity, kind="adjust-draft").first()
        if draft is not None:
            warehouses.update(draft.warehouses.values_list("pk", flat=True))
            if not warehouses:
                warehouses.update(Location.objects.filter(
                    pk=draft.payload["location"], tenant=tenant
                ).values_list("warehouse_id", flat=True))
    elif item := scopes.get(aliases.get(kind, kind)):
        query, key, fields = item
        matching = query.filter(pk=payload[key]).values_list(*fields).first()
        if matching:
            warehouses.update(filter(None, matching))
    elif kind in {"valuation-config", "opening-draft", "opening-post", "bill-draft", "bill-match",
                  "payment-draft", "payment-approve", "payment-post", "carrier-resource"}:
        warehouses.update(entity_warehouses(tenant, entity))
    return warehouses


def locations(operation):
    return Location.objects.filter(
        tenant=operation.tenant, warehouse__tenant=operation.tenant,
        warehouse__inventory_assignment__entity_id=operation.entity_id,
        is_active=True, deleted_at__isnull=True, warehouse__active=True,
        warehouse__is_active=True, warehouse__deleted_at__isnull=True,
    )


def location_for(operation, pk, kind=None):
    scope = locations(operation)
    scope = scope.filter(warehouse_control__kind=kind) if kind else scope.filter(warehouse_control__isnull=True)
    result = scope.filter(pk=pk).first()
    if result is None:
        raise ValidationError({"location": "Location is outside the entity or has the wrong bin type."})
    return result


def batch_for(operation, pk):
    return get_object_or_404(Batch, pk=pk, entity_id=operation.entity_id, product__tenant=operation.tenant)


def move(operation, kind, batch, quantity, source=None, destination=None, *, controlled=False):
    movement, created = post_movement(
        operation.actor, operation.tenant, reference=operation.reference, kind=kind,
        entity=operation.entity_id, batch=batch, quantity=quantity,
        source=source, destination=destination, controlled=controlled,
    )
    if not created:
        raise ReferenceConflict("The inventory reference is already in use.")
    return movement


def create_control_bin(operation, warehouse, code, name, kind):
    assigned = get_object_or_404(
        Warehouse.objects.select_for_update(of=("self",)),
        pk=warehouse, tenant=operation.tenant, inventory_assignment__entity_id=operation.entity_id,
        active=True, is_active=True, deleted_at__isnull=True,
    )
    WarehouseAssignment.objects.select_for_update().get(warehouse=assigned)
    if Location.objects.filter(warehouse=assigned, code=code).exists():
        raise ValidationError({"code": "This location code is already used in this warehouse."})
    location = Location.objects.create(warehouse=assigned, tenant=operation.tenant, code=code, name=name)
    ControlBin.objects.create(location=location, kind=kind)
    return {"location": location.pk, "kind": kind}


def enroll_receiving(operation, warehouse):
    assigned = get_object_or_404(
        Warehouse.objects.select_for_update(of=("self",)),
        pk=warehouse, tenant=operation.tenant, inventory_assignment__entity_id=operation.entity_id,
    )
    if ReceivingPolicy.objects.filter(warehouse=assigned).exists():
        raise ValidationError("Independent approvals already apply at this warehouse.")
    ReceivingPolicy.objects.create(warehouse=assigned, operation=operation)
    return {"warehouse": warehouse, "independent_receiving": True}


def close_order(operation, order, reason):
    order = get_object_or_404(
        PurchaseOrder.objects.select_for_update(), pk=order, tenant=operation.tenant, entity_id=operation.entity_id
    )
    if order.status != PurchaseOrder.Status.APPROVED or order.lines.filter(reserved_quantity__gt=0).exists():
        raise ValidationError("Only an approved order without pending GRNs can be closed.")
    order.status = PurchaseOrder.Status.CLOSED
    order.save(update_fields=["status"])
    return {"order": order.pk, "status": order.status, "reason": reason}


def retain_rejected(operation, grn_line, location, quantity, ownership, reason):
    line = get_object_or_404(
        GoodsReceiptLine.objects.select_for_update(of=("self",)).select_related("receipt__order", "order_line"),
        pk=grn_line, receipt__tenant=operation.tenant, receipt__order__entity_id=operation.entity_id,
        receipt__status=GoodsReceipt.Status.POSTED,
    )
    quarantine = location_for(operation, location, ControlBin.Kind.QUARANTINE)
    if quarantine.warehouse_id != line.receipt.order.warehouse_id:
        raise ValidationError({"location": "Use a quarantine bin in the receiving warehouse."})
    retained = QuarantineCase.objects.filter(grn_line=line).aggregate(q=Sum("receipt__quantity", default=0))["q"]
    if quantity + retained > line.rejected_quantity:
        raise ValidationError({"quantity": "Quantity exceeds the unretained rejected quantity."})
    batch, _ = Batch.objects.get_or_create(
        entity_id=operation.entity_id, product_id=line.order_line.product_id, code=line.lot_code,
        defaults={"expiry_date": line.expiry_date},
    )
    if batch.expiry_date != line.expiry_date:
        raise ValidationError("Lot expiry differs from the GRN inspection.")
    receipt = move(operation, "receipt", batch.pk, quantity, destination=location, controlled=True)
    case = QuarantineCase.objects.create(
        operation=operation, grn_line=line, receipt=receipt, ownership=ownership, remaining=quantity
    )
    return {"case": case.pk, "movement": receipt.pk, "ownership": ownership, "reason": reason}


def dispose_quarantine(operation, case, quantity, disposition, reason, destination=None, accept_ownership=False):
    case = get_object_or_404(
        QuarantineCase.objects.select_for_update(of=("self",)).select_related("receipt"),
        pk=case, operation__tenant=operation.tenant, operation__entity_id=operation.entity_id,
    )
    if operation.actor_id == case.operation.actor_id:
        raise PermissionDenied("A different operator must approve quarantine disposition.")
    if quantity > case.remaining:
        raise ValidationError({"quantity": "Quantity exceeds this quarantine case's remaining stock."})
    receipt = case.receipt
    location_for(operation, receipt.destination_id, ControlBin.Kind.QUARANTINE)
    if disposition == "release":
        if case.ownership == QuarantineCase.Ownership.SUPPLIER and not accept_ownership:
            raise ValidationError("Supplier stock requires explicit acceptance of ownership.")
        target = location_for(operation, destination)
        if target.warehouse_id != receipt.destination.warehouse_id:
            raise ValidationError("Release must stay in the quarantine bin's warehouse.")
        movement = move(operation, "transfer", receipt.batch_id, quantity, receipt.destination_id, target.pk, controlled=True)
    else:
        if destination is not None or accept_ownership:
            raise ValidationError("Return and disposal do not accept a destination or title transfer.")
        movement = move(operation, "issue", receipt.batch_id, quantity, receipt.destination_id, controlled=True)
    case.remaining -= quantity
    case.save(update_fields=["remaining"])
    return {
        "case": case.pk, "movement": movement.pk, "disposition": disposition,
        "quantity": str(quantity), "remaining": str(case.remaining), "reason": reason,
    }


def putaway(operation, batch, quantity, source, destination):
    start, end = location_for(operation, source), location_for(operation, destination)
    if start.pk == end.pk or start.warehouse_id != end.warehouse_id:
        raise ValidationError("Putaway requires different bins in the same warehouse.")
    movement = move(operation, "transfer", batch, quantity, source, destination)
    return {"movement": movement.pk}


def dispatch_transit(operation, batch, quantity, source, destination, transit):
    start, end = location_for(operation, source), location_for(operation, destination)
    intermediate = location_for(operation, transit, ControlBin.Kind.TRANSIT)
    if start.warehouse_id == end.warehouse_id or intermediate.warehouse_id != start.warehouse_id:
        raise ValidationError("Transit requires separate warehouses and a transit bin at the sending warehouse.")
    movement = move(operation, "transfer", batch, quantity, source, transit, controlled=True)
    shipment = TransitShipment.objects.create(
        operation=operation, dispatch=movement, destination=end, remaining=quantity,
    )
    return {"shipment": shipment.pk, "movement": movement.pk, "remaining": str(quantity)}


def resolve_transit(operation, shipment, quantity, reason=None, discrepancy=False):
    shipment = get_object_or_404(
        TransitShipment.objects.select_for_update(of=("self",)).select_related("dispatch"),
        pk=shipment, operation__tenant=operation.tenant, operation__entity_id=operation.entity_id,
    )
    if quantity > shipment.remaining:
        raise ValidationError({"quantity": "Quantity exceeds stock in transit."})
    movement = shipment.dispatch
    location_for(operation, movement.destination_id, ControlBin.Kind.TRANSIT)
    if discrepancy:
        if shipment.operation.actor_id == operation.actor_id:
            raise PermissionDenied("A different operator must approve a transit discrepancy.")
        posted = move(operation, "issue", movement.batch_id, quantity, movement.destination_id, controlled=True)
    else:
        location_for(operation, shipment.destination_id)
        posted = move(operation, "transfer", movement.batch_id, quantity, movement.destination_id, shipment.destination_id, controlled=True)
    shipment.remaining -= quantity
    shipment.save(update_fields=["remaining"])
    return {"shipment": shipment.pk, "movement": posted.pk, "remaining": str(shipment.remaining), "reason": reason}


def count_snapshot(batch, location):
    balance, _ = locked_balances().get_or_create(batch_id=batch, location_id=location, defaults={"quantity": 0})
    cursor = LedgerEntry.objects.filter(movement__batch_id=batch, location_id=location).aggregate(n=Max("pk"))["n"] or 0
    return balance, cursor


def open_count(operation, batch, location):
    batch_for(operation, batch)
    location_for(operation, location)
    balance, cursor = count_snapshot(batch, location)
    session = CountSession.objects.create(
        operation=operation, batch_id=batch, location_id=location, expected=balance.quantity, ledger_cursor=cursor
    )
    return {"count": session.pk, "expected": str(balance.quantity)}


def locked_count(operation, count):
    return get_object_or_404(
        CountSession.objects.select_for_update(of=("self",)), pk=count,
        operation__tenant=operation.tenant, operation__entity_id=operation.entity_id,
    )


def record_count(operation, count, counted, reason):
    session = locked_count(operation, count)
    if session.state != CountSession.State.OPEN:
        raise ValidationError("Only an open count can be recorded.")
    session.counted = counted
    session.counted_by = operation.actor
    session.reason = reason
    session.state = CountSession.State.COUNTED
    session.save(update_fields=["counted", "counted_by", "reason", "state"])
    return {"count": session.pk, "variance": str(counted - session.expected)}


def approve_count(operation, count):
    session = locked_count(operation, count)
    if session.state != CountSession.State.COUNTED:
        raise ValidationError("Only a recorded count can be approved.")
    if session.counted_by_id == operation.actor_id:
        raise PermissionDenied("A different operator must approve a count.")
    session.approval = operation
    session.state = CountSession.State.APPROVED
    session.save(update_fields=["state", "approval"])
    return {"count": session.pk, "state": session.state}


def post_count(operation, count):
    session = locked_count(operation, count)
    if session.state != CountSession.State.APPROVED:
        raise ValidationError("Only an approved count can post.")
    _, cursor = count_snapshot(session.batch_id, session.location_id)
    if cursor != session.ledger_cursor:
        raise ValidationError("Stock moved after opening this count. Open a fresh count.")
    variance = session.counted - session.expected
    if variance:
        session.variance_movement = move(
            operation, "receipt" if variance > 0 else "issue", session.batch_id, abs(variance),
            source=session.location_id if variance < 0 else None,
            destination=session.location_id if variance > 0 else None,
        )
    session.state = CountSession.State.POSTED
    session.save(update_fields=["state", "variance_movement"])
    return {"count": session.pk, "variance": str(variance), "movement": session.variance_movement_id}


def draft_adjustment(operation, batch, location, quantity, direction, classification, reason):
    batch_for(operation, batch)
    location_for(operation, location)
    if classification in {"damage", "expiry"} and direction != "issue":
        raise ValidationError("Damaged and expired stock adjustments must be write-offs.")
    return {"batch": batch, "location": location, "quantity": str(quantity), "classification": classification}


def post_adjustment(operation, draft):
    draft = get_object_or_404(
        Operation.objects.select_for_update(of=("self",)), pk=draft,
        tenant=operation.tenant, entity_id=operation.entity_id, kind="adjust-draft",
    )
    if draft.actor_id == operation.actor_id:
        raise PermissionDenied("A different operator must approve an adjustment.")
    if AdjustmentPosting.objects.filter(draft=draft).exists():
        raise ValidationError("This adjustment has already posted.")
    payload = draft.payload
    inbound = payload["direction"] == "receipt"
    movement = move(
        operation, payload["direction"], payload["batch"], Decimal(payload["quantity"]),
        source=None if inbound else payload["location"],
        destination=payload["location"] if inbound else None,
    )
    AdjustmentPosting.objects.create(draft=draft, operation=operation, movement=movement)
    return {"movement": movement.pk, "draft": draft.pk, "classification": payload["classification"]}
