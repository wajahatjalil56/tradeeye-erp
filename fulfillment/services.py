from collections import defaultdict
from datetime import date
from decimal import Decimal
from hashlib import sha256
from json import dumps
from uuid import NAMESPACE_URL, uuid5

from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils import timezone
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404

from identity.models import AuditEvent
from identity.security import authorize
from inventory.models import StockBalance
from inventory.services import lock_recall, locked_balances, post_movement, require as require_inventory
from masterdata.models import Location, Warehouse
from sales.models import Order
from warehouse.scope import allowed_warehouses, require_warehouses

from .models import Dispatch, DispatchAllocation, Pick, PickLine


class ReferenceConflict(APIException):
    status_code = 409
    default_detail = "This reference identifies a different request."
    default_code = "dispatch_conflict"


def require(user, tenant, action):
    if not authorize(user, tenant, "fulfillment", action):
        raise PermissionDenied("Fulfillment permission required.")


def audit(user, record, action, **details):
    AuditEvent.objects.create(
        tenant_id=record.tenant_id, actor=user, action=f"fulfillment.{action}",
        target=str(record.pk), details={"reference": str(record.reference), **details},
    )


def fingerprint(lines, **fields):
    if lines is not None:
        lines = sorted((row["product"], format(row["quantity"], ".3f")) for row in lines)
    payload = dumps({"lines": lines, **fields}, sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()


def retry(record, request_hash):
    if record.request_hash != request_hash:
        raise ReferenceConflict()
    return record, False


def scoped_orders(tenant):
    return Order.objects.filter(tenant=tenant, entity__tenant=tenant)


def require_order_access(user, tenant, order):
    # Fulfillment totals span every warehouse that has picked this order.
    if allowed_warehouses(user, tenant) is not None:
        warehouses = Pick.objects.filter(order=order, tenant=tenant).values_list("warehouse_id", flat=True).distinct()
        require_warehouses(user, tenant, *warehouses)


def order_lines(order):
    return order.lines.filter(tenant_id=order.tenant_id, product__tenant_id=order.tenant_id).annotate(
        fulfilled_quantity=Sum("dispatch_allocations__movement__quantity", default=0)
    ).order_by("pk")


def outstanding(line):
    return Decimal(line.quantity) - line.fulfilled_quantity


def validate_scope(order, warehouse, location):
    if order.status != "confirmed":
        raise ValidationError({"order": "Only a confirmed sales order can be picked or dispatched."})
    warehouses = Warehouse.objects.filter(
        pk=warehouse, tenant_id=order.tenant_id, active=True, is_active=True, deleted_at__isnull=True,
        inventory_assignment__entity_id=order.entity_id,
    )
    if not warehouses.exists():
        raise ValidationError({"warehouse": "Use an active warehouse assigned to the order's legal entity."})
    if location is not None and not Location.objects.filter(
        pk=location, warehouse__in=warehouses, tenant_id=order.tenant_id,
        is_active=True, deleted_at__isnull=True,
    ).exists():
        raise ValidationError({"location": "Use an active location in the selected warehouse."})


def requested_lines(order, lines, pick=None):
    products = {line.product_id: line for line in order_lines(order)}
    if pick is None:
        limits = {product: outstanding(line) for product, line in products.items()}
    else:
        limits = {
            line.order_line.product_id: line.requested_quantity
            for line in pick.lines.select_related("order_line")
        }
    quantities = (
        {product: quantity for product, quantity in limits.items() if quantity > 0}
        if lines is None else {row["product"]: row["quantity"] for row in lines}
    )
    if not quantities:
        raise ValidationError({"lines": "No quantities to fulfill."})
    result = []
    for product, quantity in sorted(quantities.items()):
        line = products.get(product)
        if line is None or product not in limits:
            raise ValidationError({"lines": f"Product {product} is outside the order or pick scope."})
        if quantity > outstanding(line) or quantity > limits[product]:
            raise ValidationError({"lines": f"Requested quantity exceeds the remaining order or pick quantity for product {product}."})
        result.append((line, quantity))
    return result


def allocate(order, warehouse, location, requests, *, lock=False):
    today = timezone.localdate()
    rows = locked_balances() if lock else StockBalance.objects.all()
    balances = rows.with_recall_status().select_related("batch").filter(
        recalled=False, batch__entity_id=order.entity_id, batch__product_id__in=[line.product_id for line, _ in requests],
        batch__product__tenant_id=order.tenant_id, batch__product__active=True,
        batch__product__is_active=True, batch__product__deleted_at__isnull=True,
        quantity__gt=F("held_quantity"), location__warehouse_id=warehouse, location__tenant_id=order.tenant_id,
        location__is_active=True, location__deleted_at__isnull=True, location__warehouse_control__isnull=True,
    ).filter(Q(batch__expiry_date__gte=today) | Q(batch__expiry_date__isnull=True))
    if location is not None:
        balances = balances.filter(location_id=location)
    if lock:
        # Match procurement's product/lot order and Inventory's location lock order.
        balances = balances.order_by("batch__product_id", "batch__code", "location_id")

    candidates = defaultdict(list)
    for balance in balances:
        candidates[balance.batch.product_id].append(balance)
    for line, requested in requests:
        remaining = requested
        allocations = []
        eligible = sorted(
            candidates[line.product_id],
            key=lambda row: (
                row.batch.expiry_date is None, row.batch.expiry_date or date.max,
                row.batch.code, row.location_id,
            ),
        )
        for balance in eligible:
            quantity = min(remaining, balance.available_quantity)
            allocations.append((balance, quantity))
            remaining -= quantity
            if remaining == 0:
                break
        yield line, requested, allocations, remaining


@transaction.atomic
def create_pick(user, tenant, reference, order, warehouse, location=None, lines=None):
    require(user, tenant, "pick")
    require_warehouses(user, tenant, warehouse)
    request_hash = fingerprint(lines, order=order, warehouse=warehouse, location=location)
    existing = Pick.objects.filter(tenant=tenant, reference=reference).first()
    if existing is not None:
        return retry(existing, request_hash)

    sales_order = get_object_or_404(scoped_orders(tenant).select_for_update(of=("self",)), pk=order)
    validate_scope(sales_order, warehouse, location)
    pick, created = Pick.objects.get_or_create(
        tenant=tenant, reference=reference,
        defaults={
            "order": sales_order, "warehouse_id": warehouse, "location_id": location,
            "request_hash": request_hash, "created_by": user,
        },
    )
    if not created:
        return retry(pick, request_hash)

    lock_recall(tenant.pk)
    requests = requested_lines(sales_order, lines)
    PickLine.objects.bulk_create([
        PickLine(
            pick=pick, order_line=line, requested_quantity=requested,
            planned=[
                {
                    "batch": balance.batch_id, "location": balance.location_id,
                    "expiry_date": balance.batch.expiry_date.isoformat() if balance.batch.expiry_date else None,
                    "quantity": format(quantity, ".3f"),
                }
                for balance, quantity in allocations
            ],
        )
        for line, requested, allocations, _ in allocate(sales_order, warehouse, location, requests)
    ])
    audit(user, pick, "pick", order=order, warehouse=warehouse)
    return pick, True


def require_unrecalled_pick(pick, products):
    from manufacturing.models import RecallLot

    plans = pick.lines.filter(order_line__product_id__in=products).values_list("planned", flat=True)
    batches = {allocation["batch"] for plan in plans for allocation in plan}
    if RecallLot.objects.filter(lot_id__in=batches).exists():
        raise ValidationError("The pick includes a recalled lot. Review it before packing or shipment.")


@transaction.atomic
def post_dispatch(user, tenant, pick_id, reference, lines=None):
    require(user, tenant, "dispatch")
    require_inventory(user, tenant, "post")
    request_hash = fingerprint(lines, pick=int(pick_id))
    existing = Dispatch.objects.filter(tenant=tenant, reference=reference).first()
    if existing is not None:
        require_warehouses(user, tenant, existing.pick.warehouse_id)
        return retry(existing, request_hash)

    pick = get_object_or_404(Pick.objects.filter(tenant=tenant), pk=pick_id)
    require_warehouses(user, tenant, pick.warehouse_id)
    order = get_object_or_404(scoped_orders(tenant).select_for_update(of=("self",)), pk=pick.order_id)
    existing = Dispatch.objects.filter(tenant=tenant, reference=reference).first()
    if existing is not None:
        return retry(existing, request_hash)
    if Dispatch.objects.filter(pick=pick).exists():
        raise ReferenceConflict("This pick already has a posted dispatch.")
    validate_scope(order, pick.warehouse_id, pick.location_id)

    dispatch, created = Dispatch.objects.get_or_create(
        tenant=tenant, reference=reference,
        defaults={"pick": pick, "request_hash": request_hash, "posted_by": user},
    )
    if not created:
        return retry(dispatch, request_hash)
    lock_recall(tenant.pk)
    requests = requested_lines(order, lines, pick)
    from warehouse.models import Packing

    if Packing.objects.filter(pick=pick).exists():
        require_unrecalled_pick(pick, [line.product_id for line, _ in requests])
    plans = list(allocate(order, pick.warehouse_id, pick.location_id, requests, lock=True))
    for line, _, _, remaining in plans:
        if remaining:
            raise ValidationError({"lines": f"Insufficient eligible stock for product {line.product_id}."})

    posted = []
    for line, _, allocations, _ in plans:
        for balance, quantity in allocations:
            movement, created = post_movement(
                user, tenant, kind="issue", entity=order.entity_id,
                reference=uuid5(NAMESPACE_URL, f"tradeeye:dispatch:{reference}:{line.pk}:{balance.pk}"),
                batch=balance.batch_id, source=balance.location_id, quantity=quantity,
            )
            if not created:
                raise ReferenceConflict("A dispatch inventory reference is already in use.")
            posted.append(DispatchAllocation(dispatch=dispatch, order_line=line, movement=movement))
    DispatchAllocation.objects.bulk_create(posted)
    audit(user, dispatch, "dispatch", order=order.pk, pick=pick.pk)
    return dispatch, True
