from collections import defaultdict
from hashlib import sha256
from json import dumps
from uuid import NAMESPACE_URL, uuid5

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404

from identity.models import AuditEvent, LegalEntity
from identity.security import authorize
from inventory.models import MAX_QUANTITY, Batch
from inventory.services import post_movement, require as require_inventory
from masterdata.models import Location, Product, Supplier, Warehouse
from warehouse.scope import require_warehouses, restrict

from .models import GoodsReceipt, GoodsReceiptLine, PurchaseOrder, PurchaseOrderLine


class RequestConflict(APIException):
    status_code = 409
    default_detail = "The reference already identifies a different request."
    default_code = "procurement_conflict"


def require(user, tenant, action):
    if not authorize(user, tenant, "procurement", action):
        raise PermissionDenied("Procurement permission required.")


def audit(user, tenant, action, record):
    AuditEvent.objects.create(
        tenant=tenant, actor=user, action=f"procurement.{action}",
        target=f"{record._meta.label}:{record.pk}", details={"reference": str(record.reference)},
    )


def fingerprint(**fields):
    return sha256(dumps(fields, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def retry(record, request_hash):
    if record.request_hash != request_hash:
        raise RequestConflict()
    return record, False


def active_master(model, tenant):
    return model.objects.filter(tenant=tenant, active=True, is_active=True, deleted_at__isnull=True)


def validate_products(tenant, lines):
    products = {line["product"] for line in lines}
    if active_master(Product, tenant).filter(pk__in=products).count() != len(products):
        raise ValidationError({"lines": "All products must be active in this tenant."})


def save_order_lines(order, lines):
    factors = dict(Product.objects.filter(
        tenant_id=order.tenant_id, pk__in=[line["product"] for line in lines]
    ).values_list("pk", "units_per_carton"))
    PurchaseOrderLine.objects.bulk_create([
        PurchaseOrderLine(
            order=order, product_id=line["product"], unit_cost=line.get("unit_cost"),
            ordered_quantity=base_quantity(line["quantity"], line.get("uom", "base"), factors[line["product"]]),
            input_uom=line.get("uom", "base"), input_quantity=line["quantity"],
            units_per_carton_snapshot=factors[line["product"]],
        )
        for line in lines
    ])


def base_quantity(quantity, uom, factor):
    if uom == "carton":
        if quantity != quantity.to_integral_value():
            raise ValidationError("Carton quantities must be whole cartons.")
        quantity *= factor
    if quantity > MAX_QUANTITY:
        raise ValidationError("Converted quantity exceeds the stock precision limit.")
    return quantity


def lock_order(user, tenant, order_id):
    orders = restrict(PurchaseOrder.objects.select_for_update(), user, tenant, "warehouse_id")
    return get_object_or_404(orders, tenant=tenant, pk=order_id)


@transaction.atomic
def create_order(user, tenant, reference, entity, supplier, warehouse, lines):
    require(user, tenant, "draft")
    require_warehouses(user, tenant, warehouse)
    request_hash = fingerprint(
        entity=entity, supplier=supplier, warehouse=warehouse,
        lines=sorted(lines, key=lambda line: line["product"]),
    )
    existing = PurchaseOrder.objects.filter(tenant=tenant, reference=reference).first()
    if existing is not None:
        return retry(existing, request_hash)

    if not LegalEntity.objects.filter(pk=entity, tenant=tenant).exists():
        raise ValidationError({"entity": "Entity must belong to this tenant."})
    if not active_master(Supplier, tenant).filter(pk=supplier).exists():
        raise ValidationError({"supplier": "Supplier must be active in this tenant."})
    if not active_master(Warehouse, tenant).filter(pk=warehouse, inventory_assignment__entity_id=entity).exists():
        raise ValidationError({"warehouse": "Warehouse must be active and assigned to this legal entity."})
    validate_products(tenant, lines)

    order, created = PurchaseOrder.objects.get_or_create(
        tenant=tenant, reference=reference,
        defaults={
            "entity_id": entity, "supplier_id": supplier, "warehouse_id": warehouse,
            "request_hash": request_hash, "created_by": user,
        },
    )
    if not created:
        return retry(order, request_hash)
    save_order_lines(order, lines)
    audit(user, tenant, "order.create", order)
    return order, True


@transaction.atomic
def replace_order_lines(user, tenant, order_id, lines):
    require(user, tenant, "draft")
    order = lock_order(user, tenant, order_id)
    if order.status != PurchaseOrder.Status.DRAFT:
        raise ValidationError("Only a draft order can be edited.")
    validate_products(tenant, lines)
    order.lines.all().delete()
    save_order_lines(order, lines)
    audit(user, tenant, "order.edit", order)
    return order


@transaction.atomic
def approve_order(user, tenant, order_id):
    require(user, tenant, "approve")
    order = lock_order(user, tenant, order_id)
    if order.status == PurchaseOrder.Status.APPROVED:
        return order
    if order.status != PurchaseOrder.Status.DRAFT:
        raise ValidationError("Only a draft order can be approved.")
    if order.created_by_id == user.pk and Warehouse.objects.filter(
        pk=order.warehouse_id, receiving_policy__isnull=False
    ).exists():
        raise PermissionDenied("An independent approver is required at this warehouse.")
    order.status = PurchaseOrder.Status.APPROVED
    order.save(update_fields=["status"])
    audit(user, tenant, "order.approve", order)
    return order


@transaction.atomic
def cancel_order(user, tenant, order_id):
    require(user, tenant, "cancel")
    order = lock_order(user, tenant, order_id)
    if order.status == PurchaseOrder.Status.CANCELLED:
        return order
    if order.status == PurchaseOrder.Status.CLOSED:
        raise ValidationError("A closed order cannot be cancelled.")
    if order.receipts.exists():
        raise ValidationError("An order with goods receipts cannot be cancelled.")
    order.status = PurchaseOrder.Status.CANCELLED
    order.save(update_fields=["status"])
    audit(user, tenant, "order.cancel", order)
    return order


@transaction.atomic
def receive_goods(user, tenant, reference, order, location, lines):
    require(user, tenant, "receive")
    request_hash = fingerprint(
        order=order, location=location,
        lines=sorted(lines, key=lambda line: (line["order_line"], line["lot_code"])),
    )
    existing = GoodsReceipt.objects.filter(tenant=tenant, reference=reference).first()
    if existing is not None:
        require_warehouses(user, tenant, existing.order.warehouse_id)
        return retry(existing, request_hash)

    purchase_order = lock_order(user, tenant, order)
    if purchase_order.status != PurchaseOrder.Status.APPROVED:
        raise ValidationError("Goods can only be received against an approved order.")
    if not Location.objects.filter(
        pk=location, tenant=tenant, is_active=True, deleted_at__isnull=True,
        warehouse_id=purchase_order.warehouse_id, warehouse__tenant=tenant,
        warehouse__active=True, warehouse__is_active=True, warehouse__deleted_at__isnull=True,
        warehouse__inventory_assignment__entity_id=purchase_order.entity_id,
    ).exists():
        raise ValidationError({"location": "Use an active location in the order's receiving warehouse."})

    receipt, created = GoodsReceipt.objects.get_or_create(
        tenant=tenant, reference=reference,
        defaults={
            "order": purchase_order, "location_id": location, "request_hash": request_hash,
            "created_by": user,
        },
    )
    if not created:
        return retry(receipt, request_hash)

    order_lines = purchase_order.lines.in_bulk({line["order_line"] for line in lines})
    quantities = defaultdict(int)
    receipt_lines = []
    for line in lines:
        order_line = order_lines.get(line["order_line"])
        if order_line is None:
            raise ValidationError({"lines": "All receipt lines must belong to the purchase order."})
        uom = line.get("uom", "base")
        if uom == "carton" and order_line.input_quantity is None:
            raise ValidationError("Carton conversion is unavailable on historical purchase order lines.")
        quantity = base_quantity(line["received_quantity"], uom, order_line.units_per_carton_snapshot)
        quantities[order_line.pk] += quantity
        receipt_lines.append(GoodsReceiptLine(
            receipt=receipt, order_line=order_line, lot_code=line["lot_code"], expiry_date=line["expiry_date"],
            received_quantity=quantity, input_uom=uom, input_quantity=line["received_quantity"],
        ))
    for line_id, quantity in quantities.items():
        line = order_lines.get(line_id)
        if line is None:
            raise ValidationError({"lines": "All receipt lines must belong to the purchase order."})
        if quantity > line.available_to_receive:
            raise ValidationError({"lines": f"Received quantity exceeds unreserved stock on order line {line_id}."})
        line.reserved_quantity += quantity
    PurchaseOrderLine.objects.bulk_update(order_lines.values(), ["reserved_quantity"])
    GoodsReceiptLine.objects.bulk_create(receipt_lines)
    audit(user, tenant, "grn.receive", receipt)
    return receipt, True


@transaction.atomic
def inspect_goods(user, tenant, receipt_id, lines):
    require(user, tenant, "inspect")
    receipts = restrict(GoodsReceipt.objects.select_for_update(of=("self",)), user, tenant, "order__warehouse_id")
    receipt = get_object_or_404(receipts, tenant=tenant, pk=receipt_id)
    splits = {line["line"]: (line["accepted_quantity"], line["rejected_quantity"]) for line in lines}
    receipt_lines = list(receipt.lines.all())
    if receipt.status != GoodsReceipt.Status.RECEIVED:
        original = {line.pk: (line.accepted_quantity, line.rejected_quantity) for line in receipt_lines}
        if original != splits:
            raise RequestConflict("This GRN already has a different inspection.")
        return receipt

    if receipt.created_by_id == user.pk and Warehouse.objects.filter(
        pk=receipt.order.warehouse_id, receiving_policy__isnull=False
    ).exists():
        raise PermissionDenied("An independent inspector is required at this warehouse.")

    if splits.keys() != {line.pk for line in receipt_lines}:
        raise ValidationError({"lines": "Provide accepted and rejected quantities for every GRN line."})
    for line in receipt_lines:
        accepted, rejected = splits[line.pk]
        if accepted + rejected != line.received_quantity:
            raise ValidationError({"lines": f"Inspection quantities must equal received quantity on line {line.pk}."})
        line.accepted_quantity = accepted
        line.rejected_quantity = rejected
    GoodsReceiptLine.objects.bulk_update(receipt_lines, ["accepted_quantity", "rejected_quantity"])
    receipt.status = GoodsReceipt.Status.INSPECTED
    receipt.save(update_fields=["status"])
    audit(user, tenant, "grn.inspect", receipt)
    return receipt


@transaction.atomic
def post_goods(user, tenant, receipt_id):
    require(user, tenant, "post")
    require_inventory(user, tenant, "post")
    scope = GoodsReceipt.objects.filter(tenant=tenant)
    order_id = get_object_or_404(scope.only("order_id"), pk=receipt_id).order_id
    order = lock_order(user, tenant, order_id)
    receipt = get_object_or_404(scope.select_for_update(), pk=receipt_id, order=order)
    if receipt.status == GoodsReceipt.Status.POSTED:
        return receipt
    if receipt.status != GoodsReceipt.Status.INSPECTED or order.status != PurchaseOrder.Status.APPROVED:
        raise ValidationError("Posting requires an inspected GRN and an approved order.")

    # Acquire inventory locks in a consistent order across multi-line receipts.
    lines = list(receipt.lines.select_related("order_line").order_by("order_line__product_id", "lot_code", "pk"))
    order_lines = {}
    for line in lines:
        order_line = order_lines.setdefault(line.order_line_id, line.order_line)
        if line.accepted_quantity > 0:
            batch, _ = Batch.objects.get_or_create(
                entity_id=order.entity_id, product_id=order_line.product_id, code=line.lot_code,
                defaults={"expiry_date": line.expiry_date},
            )
            if batch.expiry_date != line.expiry_date:
                raise ValidationError({"lines": f"Expiry does not match the existing batch for GRN line {line.pk}."})
            movement, created = post_movement(
                user, tenant, reference=uuid5(NAMESPACE_URL, f"tradeeye:procurement:grn:{receipt.reference}:{line.pk}"),
                kind="receipt", entity=order.entity_id, batch=batch.pk,
                quantity=line.accepted_quantity, destination=receipt.location_id,
            )
            if not created:
                raise RequestConflict("The GRN line's inventory reference is already in use.")
            line.stock_movement = movement
        order_line.reserved_quantity -= line.received_quantity
        order_line.received_quantity += line.received_quantity

    GoodsReceiptLine.objects.bulk_update(lines, ["stock_movement"])
    PurchaseOrderLine.objects.bulk_update(order_lines.values(), ["reserved_quantity", "received_quantity"])
    receipt.status = GoodsReceipt.Status.POSTED
    receipt.posted_at = timezone.now()
    receipt.save(update_fields=["status", "posted_at"])
    audit(user, tenant, "grn.post", receipt)
    return receipt
