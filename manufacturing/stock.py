from decimal import Decimal
from uuid import uuid4

from django.db import connection
from rest_framework.exceptions import ValidationError

from finance.models import Account, Intent, Period
from finance.services import post
from inventory.models import StockMovement
from inventory.services import ReferenceConflict, post_movement
from warehouse.accounting import locked_settings, money, pool_for_movement
from warehouse.models import Operation, ValuedMovement


def guard():
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT count(*) FROM pg_trigger
            WHERE tgname IN ('warehouse_operation_guard', 'warehouse_valuation_guard')
              AND tgrelid IN ('warehouse_operation'::regclass, 'warehouse_valuedmovement'::regclass)
              AND tgenabled IN ('O', 'A')
        """)
        if cursor.fetchone()[0] != 2:
            raise ValidationError("Warehouse posting guards are required.")


def account(tenant, entity, pk, kind):
    obj = Account.objects.filter(tenant=tenant, entity=entity, pk=pk, kind=kind).first()
    if obj is None:
        raise ValidationError("Account must match the legal entity and account type.")
    return obj


def operation(user, run, kind, **payload):
    entity = run.bom.entity
    obj = Operation.objects.create(
        tenant_id=entity.tenant_id, entity=entity, reference=uuid4(), kind=kind,
        actor=user, payload={"run": run.pk, **payload},
    )
    obj.warehouses.add(run.warehouse)
    return obj


def period_for(tenant, entity, pk, day):
    if not Period.objects.filter(
        pk=pk, tenant=tenant, entity=entity, closed=False, start__lte=day, end__gte=day,
    ).exists():
        raise ValidationError("The manufacturing date must be in the selected open period.")


def posting(op, run, period, day, debit, credit, amount):
    if debit == credit or not 0 < amount < 10**16:
        raise ValidationError("Manufacturing posting requires distinct accounts and a valid amount.")
    intent = Intent.objects.create(
        tenant=op.tenant, entity=op.entity, period_id=period, date=day,
        reference=op.reference, memo=op.kind, maker=run.maker,
        lines=[
            {"account": debit, "debit": str(amount), "credit": "0"},
            {"account": credit, "debit": "0", "credit": str(amount)},
        ],
    )
    return post(op.actor, op.tenant, intent.pk)


def prepare_valuation(run, products, day):
    entity = run.bom.entity
    settings = locked_settings(Operation(tenant_id=entity.tenant_id, entity=entity))
    with connection.cursor() as cursor:
        for product in sorted(set(products)):
            # Stock services may already hold the shared lock while waiting on a balance.
            # A failed upgrade request releases this transaction's balance locks for retry.
            cursor.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
                [f"warehouse-opening:{product}"],
            )
            if not cursor.fetchone()[0]:
                raise ReferenceConflict("Concurrent stock posting in progress. Retry manufacturing posting.")
    if StockMovement.objects.filter(
        entity=entity, batch__product_id__in=products, posted_at__date__gt=day,
    ).exists():
        raise ValidationError("Manufacturing cannot backdate behind posted stock movements for these products.")
    return settings.accounts["inventory"]


def move_and_value(user, run, kind, lot, quantity, day, *, period=None, wip=None,
                   inventory=None, cost=None, source=None, destination=None, evidence=None):
    op = operation(user, run, f"manufacturing-{kind}", date=day.isoformat())
    movement, _ = post_movement(
        user, op.tenant, op.reference, kind, op.entity_id, lot.pk, quantity,
        source=source, destination=destination, controlled=kind != StockMovement.Kind.ISSUE,
        manufacturing_release=kind == StockMovement.Kind.TRANSFER,
    )
    pool = pool_for_movement(op, movement)
    journal = None
    if kind == StockMovement.Kind.ISSUE:
        if pool.quantity < quantity:
            raise ValidationError("Reconcile earlier warehouse movements before issuing materials.")
        amount = money(pool.value * quantity / pool.quantity)
        pool.quantity -= quantity
        pool.value -= amount
        if amount:
            journal = posting(op, run, period, day, wip, inventory, amount)
        delta = -amount
    elif kind == StockMovement.Kind.RECEIPT:
        journal = posting(op, run, period, day, inventory, wip, cost)
        pool.quantity += quantity
        pool.value += cost
        delta = cost
    else:
        delta = Decimal("0.00")
    pool.save(update_fields=["quantity", "value"])
    ValuedMovement.objects.create(operation=op, movement=movement, value_delta=delta, journal=journal)
    op.result = {"movement": movement.pk, "value_delta": str(delta)}
    if evidence is not None:
        op.result["evidence"] = evidence
    op.save(update_fields=["result"])
    return movement, delta
