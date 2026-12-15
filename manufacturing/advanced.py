from collections import deque

from django.db import transaction
from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404

from finance.services import audit, require as require_finance
from identity.models import Tenant
from inventory.models import Batch
from inventory.services import ReferenceConflict, lock_recall
from warehouse.scope import entity_warehouses, require_warehouses

from . import services, stock
from .models import BOM, Consumption, CostCharge, Recall, RecallLot


def graph_for(bom):
    graph = {}
    rows = BOM.objects.filter(entity=bom.entity_id, checker__isnull=False).order_by("revision", "pk")
    for product, materials in rows.values_list("product_id", "materials"):
        graph[product] = services.requirements(materials, 1)
    graph[bom.product_id] = services.requirements(bom.materials, 1)
    return graph


def expansion_order(graph, product):
    # Iterative traversal keeps deep assemblies independent of Python's recursion limit.
    seen = set()
    active = {product}
    stack = [(product, iter(graph.get(product, {})))]
    order = []
    while stack:
        current, children = stack[-1]
        child = next(children, None)
        if child is None:
            stack.pop()
            order.append(current)
            active.remove(current)
            seen.add(current)
        elif child in active:
            raise ValidationError("Circular BOM.")
        elif child not in seen:
            active.add(child)
            stack.append((child, iter(graph.get(child, {}))))
    return order[::-1]


def explode(graph, product, quantity, available):
    demand = {product: quantity}
    rows = []
    for parent in expansion_order(graph, product):
        required = demand.get(parent, 0)
        if parent == product:
            shortage = quantity
        elif required:
            on_hand = available.get(parent, 0)
            shortage = max(0, required - on_hand)
            rows.append({"product": parent, "required": required, "available": on_hand, "shortage": shortage})
        else:
            continue
        if shortage:
            for child, units in graph.get(parent, {}).items():
                demand[child] = demand.get(child, 0) + shortage * units
    return sorted(rows, key=lambda row: row["product"])


def mrp(user, tenant, bom, warehouse, date, quantity):
    services.permit(user, tenant, "read")
    bom = services.get_bom(tenant, bom, approved=True)
    services.warehouse_for(user, tenant, bom.entity_id, warehouse)
    graph = graph_for(bom)
    products = expansion_order(graph, bom.product_id)[1:]
    available = services.stock_on_hand(tenant, bom.entity_id, warehouse, products, date)
    return explode(graph, bom.product_id, quantity, available)


@transaction.atomic
def charge(user, tenant, pk, key, kind, amount, credit, period, date):
    services.permit(user, tenant, "approve")
    require_finance(user, tenant, "post")
    Tenant.objects.select_for_update(no_key=True).get(pk=tenant.pk)
    run = services.get_run(user, tenant, pk, lock=True)
    services.independent(user, run)
    prior = CostCharge.objects.filter(run=run, key=key).first()
    if prior:
        if (prior.kind, prior.amount, prior.credit_id, prior.period_id, prior.date) != (
            kind, amount, credit, period, date,
        ):
            raise ReferenceConflict("This charge key already has a different payload.")
        return prior
    if run.issued_on is None or run.output_id is not None:
        raise ValidationError("Manual charges require an open WIP run.")
    if date < run.issued_on or CostCharge.objects.filter(run=run, date__gt=date).exists():
        raise ValidationError("A charge cannot predate material issue or a prior charge.")
    services.posting_date(tenant, date)
    entity = run.bom.entity
    stock.guard()
    stock.period_for(tenant, entity, period, date)
    selected = stock.account(tenant, entity, credit, "liability" if kind == CostCharge.Kind.LABOUR else "expense")
    if run.cost + amount >= 10**16:
        raise ValidationError("The resulting WIP cost exceeds the supported limit.")
    op = stock.operation(user, run, "manufacturing-charge", key=key, kind_of_charge=kind, date=date.isoformat())
    journal = stock.posting(op, run, period, date, run.wip_id, selected.pk, amount)
    record = CostCharge.objects.create(
        run=run, key=key, kind=kind, amount=amount, credit=selected, period_id=period,
        date=date, operation=op, journal=journal,
    )
    run.cost += amount
    run.save(update_fields=["cost"])
    op.result = {"charge": record.pk, "journal": journal.pk}
    op.save(update_fields=["result"])
    audit(user, tenant, "manufacturing.charge", record)
    return record


def descendants(root):
    seen = {root.pk}
    pending = deque([root.pk])
    while pending:
        frontier = [pending.popleft() for _ in range(min(len(pending), 500))]
        children = set(Consumption.objects.filter(
            lot_id__in=frontier, run__bom__entity_id=root.entity_id, run__output__isnull=False,
            run__output__entity_id=root.entity_id,
        ).values_list("run__output_id", flat=True)) - seen
        pending.extend(children)
        seen.update(children)
    return sorted(seen)


@transaction.atomic
def recall(user, tenant, lot, reason):
    services.permit(user, tenant, "quality")
    Tenant.objects.select_for_update(no_key=True).get(pk=tenant.pk)
    root = get_object_or_404(Batch, pk=lot, entity__tenant=tenant, product__tenant=tenant)
    require_warehouses(user, tenant, *entity_warehouses(tenant, root.entity_id))
    lock_recall(tenant.pk, exclusive=True)
    record = Recall.objects.create(root=root, reason=reason, actor=user)
    RecallLot.objects.bulk_create([RecallLot(recall=record, lot_id=pk) for pk in descendants(root)])
    audit(user, tenant, "manufacturing.recall", record)
    return record


def recall_report(user, tenant, pk):
    services.permit(user, tenant, "quality")
    record = get_object_or_404(Recall.objects.select_related("root"), pk=pk, root__entity__tenant=tenant)
    require_warehouses(user, tenant, *entity_warehouses(tenant, record.root.entity_id))
    return list(record.lots.order_by("lot_id").values_list("lot_id", flat=True))
