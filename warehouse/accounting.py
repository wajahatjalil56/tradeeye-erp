from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from uuid import NAMESPACE_URL, uuid5

from django.db.models import Max, Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404

from finance.models import Account, Intent, PartyAccount, Period
from finance.services import post
from inventory.models import StockBalance, StockMovement
from inventory.services import ReferenceConflict, lock_opening_valuation
from masterdata.models import Product, Supplier
from procurement.models import GoodsReceiptLine

from .models import (
    CostPool, OpeningValue, Operation, QuarantineCase, SupplierBill, SupplierBillLine,
    ValuationSettings, ValuedMovement,
)
from .services import require


ACCOUNT_KINDS = {
    "inventory": "asset", "grni": "liability", "ap": "liability", "cogs": "expense",
    "variance": "expense", "opening": "equity",
}


def money(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def configure(operation, accounts, price_tolerance):
    if ValuationSettings.objects.filter(entity_id=operation.entity_id).exists():
        raise ValidationError("Valuation accounts are already configured.")
    if set(accounts) != ACCOUNT_KINDS.keys() or len(set(accounts.values())) != len(ACCOUNT_KINDS):
        raise ValidationError("Supply distinct inventory, grni, ap, cogs, variance and opening accounts.")
    selected = Account.objects.filter(
        tenant=operation.tenant, entity_id=operation.entity_id, pk__in=accounts.values()
    ).select_for_update(no_key=True).order_by("pk").in_bulk()
    if any(selected.get(pk) is None or selected[pk].kind != ACCOUNT_KINDS[key] for key, pk in accounts.items()):
        raise ValidationError("Accounts must match the legal entity and configured account kinds.")
    if PartyAccount.objects.filter(control_id__in=selected).exists():
        raise ValidationError("Warehouse accounts must be separate from manual subledger control accounts.")
    settings = ValuationSettings.objects.create(
        operation=operation, entity_id=operation.entity_id, accounts=accounts, price_tolerance=price_tolerance
    )
    return {"configuration": settings.pk}


def locked_settings(operation):
    return get_object_or_404(
        ValuationSettings.objects.select_for_update(of=("self",)), entity_id=operation.entity_id,
        operation__tenant=operation.tenant,
    )


def journal(operation, maker_id, day, memo, amounts):
    rows = [
        {"account": account, "debit": str(max(Decimal(0), amount)), "credit": str(max(Decimal(0), -amount))}
        for account, amount in amounts.items() if amount
    ]
    if not rows:
        return None
    periods = list(Period.objects.filter(
        tenant=operation.tenant, entity_id=operation.entity_id, start__lte=day, end__gte=day, closed=False
    )[:2])
    if len(periods) != 1:
        raise ValidationError("Posting date must belong to exactly one open fiscal period.")
    intent = Intent.objects.create(
        tenant=operation.tenant, entity_id=operation.entity_id, period=periods[0],
        reference=uuid5(NAMESPACE_URL, f"tradeeye:warehouse:journal:{operation.reference}"),
        date=day, memo=memo, maker_id=maker_id, lines=rows,
    )
    return post(operation.actor, operation.tenant, intent.pk)


def pool_for_movement(operation, stock):
    scope = StockMovement.objects.filter(tenant=operation.tenant, entity_id=operation.entity_id)
    product_id = stock.batch.product_id
    pool, _ = CostPool.objects.get_or_create(entity_id=operation.entity_id, product_id=product_id)
    opening = getattr(pool, "opening", None)
    watermark = opening.through_movement if opening else 0
    if stock.pk <= watermark:
        raise ValidationError("This movement is included in the approved opening valuation.")
    if scope.filter(batch__product_id=product_id, pk__gt=watermark, pk__lt=stock.pk, valuation__isnull=True).exists():
        raise ValidationError("Value earlier movements for this SKU first. Missing costs must remain unvalued.")
    return pool


def value_movement(operation, movement, unit_cost=None, evidence=""):
    settings = locked_settings(operation)
    stock = get_object_or_404(
        StockMovement.objects.filter(tenant=operation.tenant, entity_id=operation.entity_id).select_related("batch"),
        pk=movement,
    )
    if ValuedMovement.objects.filter(movement=stock).exists():
        raise ValidationError("Stock movement already has a valuation.")
    lock_opening_valuation(stock.batch.product_id, exclusive=True)
    pool = pool_for_movement(operation, stock)
    accounts = settings.accounts
    amount = Decimal("0.00")
    offset = accounts["variance"]
    linked = Operation.objects.filter(tenant=operation.tenant, reference=stock.reference).first()
    source_case = None
    if linked and linked.kind == "quarantine-disposition":
        source_case = QuarantineCase.objects.get(pk=linked.result["case"])

    owned_increase = stock.kind == "receipt"
    supplier_excluded = QuarantineCase.objects.filter(receipt=stock, ownership="supplier").exists()
    if source_case and source_case.ownership == "supplier":
        owned_increase = stock.kind == "transfer"
        supplier_excluded = not owned_increase

    if owned_increase and not supplier_excluded:
        receipt_line = GoodsReceiptLine.objects.filter(stock_movement=stock).select_related("order_line").first()
        if receipt_line:
            unit_cost = receipt_line.order_line.base_unit_cost
            offset = accounts["grni"]
        elif linked and linked.kind == "inspect-return":
            from .models import DeliveryLine

            original_issue = DeliveryLine.objects.get(pk=linked.result["delivery_line"]).allocation.movement
            original_value = ValuedMovement.objects.filter(movement=original_issue).first()
            if original_value is None:
                raise ValidationError("Value the original dispatch issue first.")
            unit_cost = -original_value.value_delta / original_issue.quantity
            offset = accounts["cogs"]
        elif not evidence.strip():
            raise ValidationError("Enter documented cost evidence for this receipt or title transfer.")

        if unit_cost is None or unit_cost < 0:
            raise ValidationError("A documented receipt unit cost is required.")
        amount = money(unit_cost * stock.quantity)
        pool.quantity += stock.quantity
        pool.value += amount
    elif stock.kind == "issue" and not supplier_excluded:
        if pool.quantity < stock.quantity:
            raise ValidationError("Valued stock quantity is insufficient. Reconcile earlier movements first.")
        amount = -money(pool.value * stock.quantity / pool.quantity)
        pool.quantity -= stock.quantity
        pool.value += amount
        if hasattr(stock, "dispatchallocation"):
            offset = accounts["cogs"]

    pool.save(update_fields=["quantity", "value"])
    posted = journal(
        operation, stock.posted_by_id, timezone.localdate(stock.posted_at),
        f"Warehouse stock movement {stock.pk}", {accounts["inventory"]: amount, offset: -amount},
    )
    ValuedMovement.objects.create(operation=operation, movement=stock, value_delta=amount, journal=posted)
    return {"movement": stock.pk, "value_delta": str(amount), "journal": posted.pk if posted else None}


def draft_bill(operation, supplier, number, invoice_date, lines):
    supplier = get_object_or_404(Supplier, pk=supplier, tenant=operation.tenant)
    number = number.strip().upper()
    if not number:
        raise ValidationError("Invoice number is required.")
    lines_by_id = {row["grn_line"]: row for row in lines}
    if len(lines_by_id) != len(lines):
        raise ValidationError("Duplicate GRN lines are not allowed.")
    grn_lines = GoodsReceiptLine.objects.filter(
        receipt__tenant=operation.tenant, receipt__order__entity_id=operation.entity_id,
        receipt__order__supplier=supplier, receipt__status="posted",
        stock_movement__isnull=False, pk__in=lines_by_id,
    ).in_bulk()
    if len(grn_lines) != len(lines_by_id):
        raise ValidationError("Use accepted, posted GRN lines from this supplier and entity.")
    bill, created = SupplierBill.objects.get_or_create(
        supplier=supplier, number=number, defaults={"operation": operation, "invoice_date": invoice_date}
    )
    if not created:
        raise ReferenceConflict("This supplier invoice number already exists.")
    SupplierBillLine.objects.bulk_create([
        SupplierBillLine(bill=bill, grn_line_id=pk, quantity=row["quantity"], unit_price=row["unit_price"])
        for pk, row in lines_by_id.items()
    ])
    return {"bill": bill.pk, "number": number}


def match_bill(operation, bill, exception_reason=""):
    settings = locked_settings(operation)
    bill = get_object_or_404(
        SupplierBill.objects.select_for_update(of=("self",)), pk=bill,
        operation__tenant=operation.tenant, operation__entity_id=operation.entity_id,
    )
    if bill.journal_id:
        raise ValidationError("This supplier bill has already posted.")
    accrual = invoice = Decimal("0.00")
    for line in bill.lines.select_related("grn_line__order_line").order_by("grn_line_id"):
        grn = line.grn_line
        cost = grn.order_line.base_unit_cost
        if cost is None or not ValuedMovement.objects.filter(movement_id=grn.stock_movement_id).exists():
            raise ValidationError("Value the accepted GRN at its PO price before matching.")
        billed = SupplierBillLine.objects.filter(grn_line=grn, bill__journal__isnull=False).aggregate(
            q=Sum("quantity", default=0)
        )["q"]
        if billed + line.quantity > grn.accepted_quantity:
            raise ValidationError("Invoice quantity exceeds the remaining accepted GRN quantity.")
        if abs(line.unit_price - cost) > settings.price_tolerance:
            require(operation.actor, operation.tenant, "price_exception")
            if not exception_reason.strip():
                raise ValidationError("Price variance exceeds tolerance. Record an exception reason.")
        accrual += money((billed + line.quantity) * cost) - money(billed * cost)
        invoice += money(line.quantity * line.unit_price)
    if not invoice:
        raise ValidationError("Invoice amount must round to a positive amount.")
    accounts = settings.accounts
    posted = journal(operation, bill.operation.actor_id, bill.invoice_date, f"Supplier invoice {bill.pk}", {
        accounts["grni"]: accrual, accounts["variance"]: invoice - accrual, accounts["ap"]: -invoice,
    })
    bill.journal = posted
    bill.save(update_fields=["journal"])
    return {"bill": bill.pk, "journal": posted.pk, "invoice_amount": str(invoice), "price_variance": str(invoice - accrual)}


def draft_opening(operation, product, quantity, value, evidence):
    get_object_or_404(Product, tenant=operation.tenant, pk=product)
    return {"product": product, "quantity": str(quantity), "value": str(value), "evidence": evidence}


def post_opening(operation, draft):
    settings = locked_settings(operation)
    draft = get_object_or_404(
        Operation, tenant=operation.tenant, entity_id=operation.entity_id, pk=draft, kind="opening-draft"
    )
    product = draft.payload["product"]
    lock_opening_valuation(product, exclusive=True)
    scope = StockMovement.objects.filter(tenant=operation.tenant, entity_id=operation.entity_id, batch__product_id=product)
    if scope.filter(valuation__isnull=False).exists() or CostPool.objects.filter(entity_id=operation.entity_id, product_id=product).exists():
        raise ValidationError("An opening requires a SKU with no existing valuation.")
    owned = StockBalance.objects.for_tenant(operation.tenant).filter(
        batch__entity_id=operation.entity_id, batch__product_id=product,
    ).aggregate(q=Sum("quantity", default=0))["q"]
    supplier_stock = QuarantineCase.objects.filter(
        operation__tenant=operation.tenant, operation__entity_id=operation.entity_id,
        receipt__batch__product_id=product, ownership="supplier",
    ).aggregate(q=Sum("remaining", default=0))["q"]
    owned -= supplier_stock
    if owned != Decimal(draft.payload["quantity"]):
        raise ValidationError("Opening quantity does not match current company-owned on-hand stock.")
    value = Decimal(draft.payload["value"])
    accounts = settings.accounts
    posted = journal(operation, draft.actor_id, timezone.localdate(), f"Opening inventory valuation for product {product}", {
        accounts["inventory"]: value, accounts["opening"]: -value,
    })
    pool = CostPool.objects.create(entity_id=operation.entity_id, product_id=product, quantity=owned, value=value)
    opening = OpeningValue.objects.create(
        operation=operation, draft=draft, pool=pool, through_movement=scope.aggregate(n=Max("pk"))["n"] or 0,
        opening_quantity=owned, opening_value=value, journal=posted,
    )
    return {"opening": opening.pk, "quantity": str(owned), "value": str(value), "journal": posted.pk}
