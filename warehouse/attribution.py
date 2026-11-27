from django.db import transaction
from django.db.models import Exists, OuterRef

from inventory.models import StockMovement
from masterdata.models import Location
from procurement.models import PurchaseOrder

from .models import CountSession, DeliveryLine, DeliveryShipment, Operation, Packing, QuarantineCase, ReceivingPolicy, TransitShipment
from .scope import entity_warehouses


ENTITY_WIDE = {
    "valuation-config", "opening-draft", "opening-post", "bill-draft", "bill-match",
    "payment-draft", "payment-approve", "payment-post", "carrier-resource",
}


def location_warehouses(operation, identifiers):
    identifiers = set(identifiers)
    rows = dict(Location.objects.filter(
        pk__in=identifiers, tenant_id=operation.tenant_id,
    ).values_list("pk", "warehouse_id"))
    return set(rows.values()) if rows.keys() == identifiers else set()


def linked_warehouses(operation):
    tenant, entity = operation.tenant_id, operation.entity_id
    context = {"operation__tenant_id": tenant, "operation__entity_id": entity}
    payload, kind = operation.payload, operation.kind
    if kind == "receiving-policy":
        return set(ReceivingPolicy.objects.filter(operation=operation).values_list("warehouse_id", flat=True))
    if kind == "control-bin":
        return location_warehouses(operation, [operation.result.get("location")])
    if kind == "close-order":
        return set(PurchaseOrder.objects.filter(
            pk=payload.get("order"), tenant_id=tenant, entity_id=entity,
        ).values_list("warehouse_id", flat=True))
    if kind in {"retain-rejected", "quarantine-disposition"}:
        cases = QuarantineCase.objects.filter(
            **context, grn_line__receipt__tenant_id=tenant, grn_line__receipt__order__tenant_id=tenant,
            grn_line__receipt__order__entity_id=entity,
            receipt__tenant_id=tenant, receipt__entity_id=entity, receipt__destination__tenant_id=tenant,
        )
        cases = cases.filter(operation=operation) if kind == "retain-rejected" else cases.filter(pk=payload.get("case"))
        row = cases.values_list("grn_line__receipt__order__warehouse_id", "receipt__destination__warehouse_id").first()
        return set(row) if row and None not in row else set()
    if kind in {"transit-dispatch", "transit-receive", "transit-discrepancy"}:
        shipments = TransitShipment.objects.filter(
            **context, dispatch__tenant_id=tenant, dispatch__entity_id=entity,
            dispatch__source__tenant_id=tenant, dispatch__destination__tenant_id=tenant, destination__tenant_id=tenant,
        )
        shipments = shipments.filter(operation=operation) if kind == "transit-dispatch" else shipments.filter(pk=payload.get("shipment"))
        row = shipments.values_list("dispatch__source__warehouse_id", "destination__warehouse_id").first()
        return set(row) if row and None not in row else set()
    if kind in {"count-open", "count-record", "count-approve", "count-post"}:
        counts = CountSession.objects.filter(**context, location__tenant_id=tenant)
        counts = counts.filter(operation=operation) if kind == "count-open" else counts.filter(pk=payload.get("count"))
        return set(counts.values_list("location__warehouse_id", flat=True))
    if kind == "pack":
        return set(Packing.objects.filter(
            operation=operation, pick__tenant_id=tenant, pick__order__tenant_id=tenant,
            pick__order__entity_id=entity,
        ).values_list("pick__warehouse_id", flat=True))
    if kind in {"ship", "delivery", "inspect-return"}:
        shipments = DeliveryShipment.objects.filter(
            **context, packing__pick__tenant_id=tenant, packing__pick__order__tenant_id=tenant,
            packing__pick__order__entity_id=entity, dispatch__tenant_id=tenant,
        )
        if kind == "ship":
            shipments = shipments.filter(operation=operation)
        elif kind == "delivery":
            shipments = shipments.filter(pk=payload.get("shipment"), delivery_lines__proof=operation)
        else:
            shipments = shipments.filter(delivery_lines__pk=payload.get("delivery_line"))
        warehouses = set(shipments.values_list("packing__pick__warehouse_id", flat=True))
        if kind == "inspect-return" and warehouses:
            destination = location_warehouses(operation, [payload.get("location")])
            return warehouses | destination if destination else set()
        return warehouses
    if kind == "adjust-draft":
        return location_warehouses(operation, [payload.get("location")])
    if kind in {"putaway", "adjust-post", "value-movement"}:
        movement = StockMovement.objects.filter(tenant_id=tenant, entity_id=entity)
        if kind == "value-movement":
            movement = movement.filter(pk=payload.get("movement"), valuation__operation=operation)
        else:
            movement = movement.filter(reference=operation.reference)
        row = movement.values_list("source_id", "destination_id").first()
        return location_warehouses(operation, set(row) - {None}) if row else set()
    return set()


def classify(operation):
    candidates = set(entity_warehouses(operation.tenant_id, operation.entity_id))
    if operation.entity.tenant_id != operation.tenant_id:
        return set(), "Operation and legal entity have different tenants."
    if operation.kind in ENTITY_WIDE:
        return candidates, "Entity-wide command has no authoritative single warehouse."
    warehouses = linked_warehouses(operation)
    if not warehouses:
        return candidates, "No valid tenant and entity transaction relationship identifies a warehouse."
    if not warehouses <= candidates:
        return warehouses & candidates, "A linked warehouse falls outside the operation tenant or legal entity."
    if len(warehouses) != 1:
        return warehouses, "The source transaction spans multiple warehouses."
    return warehouses, None


@transaction.atomic
def inventory_attribution(*, apply=False):
    through = Operation.warehouses.through
    linked = through.objects.filter(operation_id=OuterRef("pk"))
    operations = Operation.objects.filter(~Exists(linked)).select_related("entity").order_by("pk")
    if apply:
        operations = operations.select_for_update(of=("self",))
    rows = []
    for operation in operations.iterator(chunk_size=200):
        candidates, reason = classify(operation)
        row = {
            "model": "warehouse.Operation", "id": operation.pk, "kind": operation.kind,
            "candidate_warehouse_ids": sorted(candidates), "reason": reason,
        }
        if apply and reason is None:
            through.objects.get_or_create(operation=operation, warehouse_id=next(iter(candidates)))
        rows.append(row)
    return rows
