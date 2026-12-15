from decimal import Decimal

from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404

from finance.services import audit
from identity.models import LegalEntity, Tenant
from identity.security import authorize
from inventory.models import Batch, StockBalance, StockMovement
from inventory.services import ReferenceConflict, locked_balances
from masterdata.models import Location, Product, Warehouse
from warehouse.models import ControlBin, Operation
from warehouse.scope import require_warehouses

from . import stock
from .models import BOM, Consumption, RecallLot, Run


def permit(user, tenant, action):
    if not authorize(user, tenant, "manufacturing", action):
        raise PermissionDenied("Manufacturing permission required.")


def independent(user, record):
    if record.maker_id == user.pk:
        raise PermissionDenied("An independent checker is required.")


def requirements(materials, quantity):
    return {int(product): units * quantity for product, units in materials.items()}


def products(tenant, ids):
    if Product.objects.filter(
        pk__in=ids, tenant=tenant, active=True, is_active=True, deleted_at__isnull=True,
    ).count() != len(ids):
        raise ValidationError("All BOM products must be active in the tenant.")


def get_bom(tenant, pk, *, approved=False, lock=False):
    rows = BOM.objects.filter(entity__tenant=tenant)
    if approved:
        rows = rows.filter(checker__isnull=False)
    if lock:
        rows = rows.select_for_update(of=("self",))
    return get_object_or_404(rows.select_related("entity"), pk=pk)


def get_run(user, tenant, pk, *, lock=False):
    rows = Run.objects.filter(bom__entity__tenant=tenant)
    if lock:
        rows = rows.select_for_update(of=("self",))
    run = get_object_or_404(rows.select_related("bom__entity", "receipt"), pk=pk)
    warehouse_for(user, tenant, run.bom.entity_id, run.warehouse_id)
    return run


def warehouse_for(user, tenant, entity, pk):
    require_warehouses(user, tenant, pk)
    return get_object_or_404(
        Warehouse, pk=pk, tenant=tenant, inventory_assignment__entity_id=entity,
        active=True, is_active=True, deleted_at__isnull=True,
    )


def balances(tenant, entity, warehouse, product_ids, day, *, lock=False):
    rows = locked_balances() if lock else StockBalance.objects.all()
    return rows.for_tenant(tenant).with_recall_status().filter(
        recalled=False,
        batch__entity_id=entity, batch__product_id__in=product_ids,
        batch__product__active=True, batch__product__is_active=True, batch__product__deleted_at__isnull=True,
        location__warehouse_id=warehouse, location__is_active=True, location__deleted_at__isnull=True,
        location__warehouse_control__isnull=True, quantity__gt=F("held_quantity"),
    ).filter(Q(batch__expiry_date__gte=day) | Q(batch__expiry_date__isnull=True))


def locations(run):
    return Location.objects.filter(
        warehouse_id=run.warehouse_id, tenant_id=run.bom.entity.tenant_id,
        is_active=True, deleted_at__isnull=True,
    )


@transaction.atomic
def create_bom(user, tenant, entity, product, revision, materials):
    permit(user, tenant, "draft")
    legal_entity = get_object_or_404(LegalEntity, tenant=tenant, pk=entity)
    rows = {str(row["product"]): row["quantity"] for row in materials}
    if len(rows) != len(materials) or str(product) in rows:
        raise ValidationError("BOM materials cannot repeat or include the output product.")
    products(tenant, {product, *(int(key) for key in rows)})
    bom, created = BOM.objects.get_or_create(
        entity=legal_entity, product_id=product, revision=revision,
        defaults={"materials": rows, "maker": user},
    )
    if not created and (bom.materials != rows or bom.maker_id != user.pk):
        raise ReferenceConflict("This BOM revision already has a different draft.")
    return bom


@transaction.atomic
def approve_bom(user, tenant, pk):
    permit(user, tenant, "approve")
    from .advanced import expansion_order, graph_for

    Tenant.objects.select_for_update(no_key=True).get(pk=tenant.pk)
    bom = get_bom(tenant, pk, lock=True)
    independent(user, bom)
    if bom.checker_id is None:
        expansion_order(graph_for(bom), bom.product_id)
        products(tenant, {bom.product_id, *(int(key) for key in bom.materials)})
        bom.checker = user
        bom.save(update_fields=["checker"])
        audit(user, tenant, "manufacturing.bom.approve", bom)
    return bom


def stock_on_hand(tenant, entity, warehouse, products, day):
    rows = balances(tenant, entity, warehouse, products, day)
    return dict(rows.values("batch__product_id").annotate(
        total=Sum(F("quantity") - F("held_quantity")),
    ).values_list("batch__product_id", "total"))


def create_run(user, tenant, bom, warehouse, quantity):
    permit(user, tenant, "draft")
    bom = get_bom(tenant, bom, approved=True)
    warehouse = warehouse_for(user, tenant, bom.entity_id, warehouse)
    return Run.objects.create(bom=bom, warehouse=warehouse, quantity=quantity, maker=user)


def posting_date(tenant, day):
    if day > timezone.localdate() or Run.objects.filter(
        bom__entity__tenant=tenant, issued_on__gt=day,
    ).exists() or Run.objects.filter(
        bom__entity__tenant=tenant, finished_on__gt=day,
    ).exists() or Run.objects.filter(
        bom__entity__tenant=tenant, released_on__gt=day,
    ).exists():
        raise ValidationError("Future or backdated manufacturing stock operations are unsupported.")


@transaction.atomic
def issue(user, tenant, pk, date, period, wip):
    permit(user, tenant, "approve")
    Tenant.objects.select_for_update(no_key=True).get(pk=tenant.pk)
    run = get_run(user, tenant, pk, lock=True)
    independent(user, run)
    if run.issued_on:
        if (run.issued_on, run.issue_period_id, run.wip_id) != (date, period, wip):
            raise ReferenceConflict("Materials already issued with different inputs.")
        return run
    posting_date(tenant, date)
    stock.guard()
    entity = run.bom.entity
    wip_account = stock.account(tenant, entity, wip, "asset")
    stock.period_for(tenant, entity, period, date)
    needed = requirements(run.bom.materials, run.quantity)
    products(tenant, set(needed))
    candidates = list(balances(tenant, entity.pk, run.warehouse_id, needed, date, lock=True)
                      .select_related("batch").order_by("batch__product_id", "batch__code", "location_id"))
    inventory = stock.prepare_valuation(run, needed, date)
    if wip == inventory:
        raise ValidationError("WIP and inventory accounts must differ.")
    total = Decimal(0)
    for balance in sorted(candidates, key=lambda row: (
        row.batch.product_id, row.batch.expiry_date is None, row.batch.expiry_date, row.batch_id, row.location_id,
    )):
        product = balance.batch.product_id
        quantity = min(needed[product], balance.available_quantity)
        if not quantity:
            continue
        movement, delta = stock.move_and_value(
            user, run, StockMovement.Kind.ISSUE, balance.batch, quantity, date, period=period,
            wip=wip, inventory=inventory, source=balance.location_id,
        )
        Consumption.objects.create(run=run, movement=movement, lot=balance.batch, quantity=quantity, cost=-delta)
        total -= delta
        needed[product] -= quantity
    if any(needed.values()):
        raise ValidationError("Insufficient available materials.")
    if not 0 < total < 10**16:
        raise ValidationError("The production run must have a positive, supported material cost.")
    run.wip, run.checker, run.cost = wip_account, user, total
    run.issued_on, run.issue_period_id = date, period
    run.save(update_fields=["wip", "checker", "cost", "issued_on", "issue_period"])
    audit(user, tenant, "manufacturing.issue", run)
    return run


@transaction.atomic
def finish(user, tenant, pk, date, period, inventory, batch, expiry, quarantine_bin):
    permit(user, tenant, "approve")
    Tenant.objects.select_for_update(no_key=True).get(pk=tenant.pk)
    run = get_run(user, tenant, pk, lock=True)
    independent(user, run)
    if run.output_id:
        if (run.finished_on, run.finish_period_id, run.receipt.destination_id,
                run.output.code, run.output.expiry_date, run.inventory_id) != (
                date, period, quarantine_bin, batch, expiry, inventory):
            raise ReferenceConflict("Production already finished with different inputs.")
        return run
    if run.issued_on is None:
        raise ValidationError("Issue materials before finishing production.")
    if run.consumption.filter(lot__recall_memberships__isnull=False).exists():
        raise ValidationError("Production used a recalled input lot.")
    if run.charges.filter(date__gt=date).exists():
        raise ValidationError("Production cannot finish before a posted WIP charge.")
    posting_date(tenant, date)
    stock.guard()
    if expiry < date:
        raise ValidationError("Expiry cannot precede the production date.")
    unit_cost = run.cost / run.quantity
    if unit_cost <= 0 or unit_cost != unit_cost.quantize(Decimal("0.01")):
        raise ValidationError("Finished goods require a positive unit cost in exact cents.")
    entity = run.bom.entity
    stock.period_for(tenant, entity, period, date)
    configured = stock.prepare_valuation(run, [run.bom.product_id], date)
    if inventory != configured or inventory == run.wip_id:
        raise ValidationError("Use the configured inventory account, distinct from WIP.")
    get_object_or_404(locations(run), pk=quarantine_bin, warehouse_control__kind=ControlBin.Kind.QUARANTINE)
    output, created = Batch.objects.get_or_create(
        entity=entity, product_id=run.bom.product_id, code=batch, defaults={"expiry_date": expiry},
    )
    if not created:
        raise ReferenceConflict("The finished-goods lot code is already in use for this product.")
    receipt, _ = stock.move_and_value(
        user, run, StockMovement.Kind.RECEIPT, output, run.quantity, date, period=period,
        wip=run.wip_id, inventory=inventory, cost=run.cost, destination=quarantine_bin,
    )
    run.output, run.receipt = output, receipt
    run.finished_on, run.finish_period_id, run.inventory_id = date, period, inventory
    run.save(update_fields=["output", "receipt", "finished_on", "finish_period", "inventory"])
    audit(user, tenant, "manufacturing.finish", run)
    return run


@transaction.atomic
def release(user, tenant, pk, date, bin, decision, evidence, destination=None):
    if decision != "pass" or not isinstance(evidence, str) or not evidence.strip():
        raise ValidationError("Quality release requires a passing decision and evidence.")
    permit(user, tenant, "quality")
    Tenant.objects.select_for_update(no_key=True).get(pk=tenant.pk)
    run = get_run(user, tenant, pk, lock=True)
    independent(user, run)
    if run.receipt_id is None:
        raise ValidationError("Finish production before quality release.")
    if user.pk in {run.checker_id, run.receipt.posted_by_id}:
        raise PermissionDenied("Quality release requires a checker independent of issue and finish.")
    if bin != run.receipt.destination_id:
        raise ValidationError("Select the finished lot's quarantine bin.")
    if RecallLot.objects.filter(lot_id=run.output_id).exists():
        raise ValidationError("A recalled lot cannot be released.")
    if run.release_id:
        operation = Operation.objects.get(reference=run.release.reference, tenant=tenant)
        if (run.released_on != date or operation.result["evidence"] != evidence
                or (destination is not None and run.release.destination_id != destination)):
            raise ReferenceConflict("Finished goods already released with different inputs.")
        return run
    posting_date(tenant, date)
    stock.guard()
    if date > run.output.expiry_date:
        raise ValidationError("Expired finished goods cannot be released.")
    get_object_or_404(locations(run), pk=bin, warehouse_control__kind=ControlBin.Kind.QUARANTINE)
    regular = locations(run).filter(warehouse_control__isnull=True)
    if destination is None:
        choices = list(regular.order_by("pk")[:2])
        if len(choices) != 1:
            raise ValidationError({"destination": "Select a regular destination location in the same warehouse."})
        destination = choices[0].pk
    else:
        get_object_or_404(regular, pk=destination)
    balance = get_object_or_404(locked_balances(), batch_id=run.output_id, location_id=bin)
    if balance.quantity != run.quantity or balance.held_quantity:
        raise ValidationError("The entire finished lot must be in the original quarantine bin.")
    stock.prepare_valuation(run, [run.bom.product_id], date)
    run.release, _ = stock.move_and_value(
        user, run, StockMovement.Kind.TRANSFER, run.output, run.quantity, date,
        source=bin, destination=destination, evidence=evidence,
    )
    run.released_on = date
    run.save(update_fields=["release", "released_on"])
    audit(user, tenant, "manufacturing.release", run)
    return run


def trace(user, tenant, pk):
    permit(user, tenant, "read")
    run = get_run(user, tenant, pk)
    return list(run.consumption.order_by("pk").values("lot_id", "quantity", "cost"))
