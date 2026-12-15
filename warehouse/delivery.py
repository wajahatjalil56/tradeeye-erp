from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404

from fulfillment.models import Dispatch, Pick
from fulfillment.services import post_dispatch, require_unrecalled_pick
from inventory.services import lock_recall

from .models import CarrierResource, DeliveryLine, DeliveryShipment, Packing
from .services import location_for, move, require


def register_resource(operation, kind, code, name):
    resource, created = CarrierResource.objects.get_or_create(
        entity_id=operation.entity_id, kind=kind, code=code,
        defaults={"tenant": operation.tenant, "name": name},
    )
    if not created:
        raise ValidationError("This carrier code is already registered.")
    return {"resource": resource.pk}


def pack(operation, pick, lines, route="", trip="", driver_reference="", vehicle_reference="", promised_date=None,
         driver=None, vehicle=None):
    pick = get_object_or_404(
        Pick.objects.select_for_update(of=("self",)),
        pk=pick, tenant=operation.tenant, order__entity_id=operation.entity_id,
    )
    if Packing.objects.filter(pick=pick).exists() or Dispatch.objects.filter(pick=pick).exists():
        raise ValidationError("This pick is already packed or dispatched.")
    requested = {line.order_line.product_id: line.requested_quantity for line in pick.lines.select_related("order_line")}
    if len({line["product"] for line in lines}) != len(lines):
        raise ValidationError("Duplicate products are not allowed.")
    for line in lines:
        if line["quantity"] > requested.get(line["product"], 0):
            raise ValidationError("Packed quantity exceeds the pick quantity.")
    lock_recall(operation.tenant_id)
    require_unrecalled_pick(pick, (line["product"] for line in lines))
    resources = CarrierResource.objects.filter(tenant=operation.tenant, entity_id=operation.entity_id, active=True)
    driver = get_object_or_404(resources, pk=driver, kind="driver") if driver else None
    vehicle = get_object_or_404(resources, pk=vehicle, kind="vehicle") if vehicle else None
    packing = Packing.objects.create(
        pick=pick, operation=operation, lines=operation.payload["lines"], route=route, trip=trip,
        driver=driver, vehicle=vehicle,
        driver_reference=driver.code if driver else driver_reference,
        vehicle_reference=vehicle.code if vehicle else vehicle_reference,
        promised_date=promised_date,
    )
    return {"packing": packing.pk, "pick": pick.pk}


def ship(operation, packing):
    packing = get_object_or_404(
        Packing.objects.select_for_update(of=("self",)),
        pk=packing, operation__tenant=operation.tenant, operation__entity_id=operation.entity_id,
    )
    if DeliveryShipment.objects.filter(packing=packing).exists():
        raise ValidationError("This packing record has already shipped.")
    lines = [{"product": row["product"], "quantity": Decimal(row["quantity"])} for row in packing.lines]
    dispatch, created = post_dispatch(
        operation.actor, operation.tenant, packing.pick_id,
        uuid5(NAMESPACE_URL, f"tradeeye:warehouse:shipment:{operation.reference}"), lines=lines,
    )
    if not created:
        raise ValidationError("The dispatch reference already exists.")
    shipment = DeliveryShipment.objects.create(operation=operation, packing=packing, dispatch=dispatch)
    return {"shipment": shipment.pk, "dispatch": dispatch.pk}


def capture_delivery(operation, shipment, proof, lines):
    shipment = get_object_or_404(
        DeliveryShipment.objects.select_for_update(of=("self",)),
        pk=shipment, operation__tenant=operation.tenant, operation__entity_id=operation.entity_id,
    )
    if shipment.delivery_lines.exists():
        raise ValidationError("Delivery outcome has already been captured.")
    allocations = {row.pk: row for row in shipment.dispatch.allocations.select_related("movement")}
    outcomes = {row["allocation"]: row for row in lines}
    if outcomes.keys() != allocations.keys() or len(outcomes) != len(lines):
        raise ValidationError("Report a delivery result for each dispatch allocation.")
    records = []
    for pk, allocation in allocations.items():
        row = outcomes[pk]
        if row["delivered"] + row["refused"] != allocation.movement.quantity:
            raise ValidationError("Delivered and refused quantities must equal dispatched quantity.")
        records.append(DeliveryLine(
            shipment=shipment, allocation=allocation, proof=operation, delivered=row["delivered"], refused=row["refused"]
        ))
    DeliveryLine.objects.bulk_create(records)
    delivered = sum(line.delivered for line in records)
    refused = sum(line.refused for line in records)
    outcome = "full" if not refused else "partial" if delivered else "failed"
    return {"shipment": shipment.pk, "outcome": outcome, "delivered": str(delivered), "refused": str(refused), "proof": proof}


def inspect_return(operation, delivery_line, accepted, rejected, location, reason):
    line = get_object_or_404(
        DeliveryLine.objects.select_for_update(of=("self",)).select_related("allocation__movement"),
        pk=delivery_line, shipment__operation__tenant=operation.tenant,
        shipment__operation__entity_id=operation.entity_id,
    )
    quantity = accepted + rejected
    if not quantity or quantity + line.returned > line.refused:
        raise ValidationError("Return quantity must be positive and within the refused quantity.")
    target = location_for(operation, location)
    issue = line.allocation.movement
    if target.warehouse_id != issue.source.warehouse_id:
        raise ValidationError("Return must be received into the dispatch warehouse.")
    if rejected:
        require(operation.actor, operation.tenant, "disposition")
    movement = None
    if accepted:
        movement = move(operation, "receipt", issue.batch_id, accepted, destination=location)
    line.returned += quantity
    line.save(update_fields=["returned"])
    return {
        "delivery_line": line.pk, "movement": movement.pk if movement else None, "accepted": str(accepted),
        "rejected": str(rejected), "returned": str(line.returned), "reason": reason,
        "rejected_disposition": "dock-disposal" if rejected else None,
    }
