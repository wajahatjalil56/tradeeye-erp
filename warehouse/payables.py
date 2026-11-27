from decimal import Decimal

from django.db.models import Sum
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404

from finance.models import Account, Line
from inventory.services import ReferenceConflict

from .accounting import journal, locked_settings
from .models import PaymentAllocation, SupplierBill, SupplierPayment, ValuationSettings


def posted_bills(tenant, entity):
    return SupplierBill.objects.filter(
        operation__tenant=tenant, operation__entity_id=entity, operation__entity__tenant=tenant,
        supplier__tenant=tenant, journal__tenant=tenant, journal__entity_id=entity,
    )


def ledger_amount(lines):
    totals = lines.aggregate(credit=Sum("credit", default=0), debit=Sum("debit", default=0))
    return totals["credit"] - totals["debit"]


def payment_draft(operation, supplier, external_reference, payment_date, bank_account, allocations, proof):
    settings = locked_settings(operation)
    accounts = Account.objects.filter(
        tenant=operation.tenant, entity_id=operation.entity_id, kind="asset"
    ).exclude(pk__in=settings.accounts.values())
    account = get_object_or_404(accounts, pk=bank_account)
    amounts = {line["bill"]: line["amount"] for line in allocations}
    if len(amounts) != len(allocations):
        raise ValidationError("An invoice may only appear once in a payment.")
    bills = posted_bills(operation.tenant, operation.entity_id).filter(supplier_id=supplier, pk__in=amounts).in_bulk()
    if len(bills) != len(amounts):
        raise ValidationError("Allocate only to posted bills for this supplier and entity.")
    if any(payment_date < bill.invoice_date for bill in bills.values()):
        raise ValidationError("Payment date cannot precede an allocated invoice.")
    payment, created = SupplierPayment.objects.get_or_create(
        entity_id=operation.entity_id, external_reference=external_reference.upper(),
        defaults={"operation": operation, "supplier_id": supplier, "payment_date": payment_date, "bank_account": account},
    )
    if not created:
        raise ReferenceConflict("Payment reference is already in use.")
    PaymentAllocation.objects.bulk_create(
        [PaymentAllocation(payment=payment, bill_id=key, amount=amount) for key, amount in amounts.items()]
    )
    return {"payment": payment.pk, "amount": str(sum(amounts.values())), "proof": proof}


def lock_payment(operation, payment):
    return get_object_or_404(
        SupplierPayment.objects.select_for_update(of=("self",)),
        pk=payment, entity_id=operation.entity_id, operation__tenant=operation.tenant,
    )


def payment_approve(operation, payment, reason):
    payment = lock_payment(operation, payment)
    if payment.operation.actor_id == operation.actor_id:
        raise PermissionDenied("A separate Treasury reviewer is required.")
    if payment.journal_id or payment.treasury_approval_id:
        raise ReferenceConflict("This payment has already received Treasury approval.")
    payment.treasury_approval = operation
    payment.save(update_fields=["treasury_approval"])
    return {"payment": payment.pk, "status": "treasury-approved", "reason": reason}


def payment_post(operation, payment):
    settings = locked_settings(operation)
    payment = lock_payment(operation, payment)
    if payment.journal_id:
        raise ReferenceConflict("Payment is already posted.")
    if payment.operation.actor_id == operation.actor_id:
        raise PermissionDenied("The payment maker cannot authorize settlement.")
    if payment.treasury_approval_id is None:
        raise ValidationError("Treasury approval is required before financial posting.")
    if payment.treasury_approval.actor_id == operation.actor_id:
        raise PermissionDenied("The Treasury reviewer cannot authorize settlement.")
    ap = settings.accounts["ap"]
    total = Decimal("0.00")
    for allocation in payment.allocations.select_related("bill").order_by("bill_id"):
        bill = allocation.bill
        invoiced = ledger_amount(Line.objects.filter(journal_id=bill.journal_id, account_id=ap))
        paid = bill.payment_allocations.filter(payment__journal__isnull=False).aggregate(
            amount=Sum("amount", default=0)
        )["amount"]
        if allocation.amount > invoiced - paid:
            raise ValidationError("Payment exceeds an invoice's remaining balance.")
        total += allocation.amount
    posted = journal(
        operation, payment.operation.actor_id, payment.payment_date,
        f"Supplier payment {payment.pk}", {ap: total, payment.bank_account_id: -total},
    )
    payment.journal = posted
    payment.save(update_fields=["journal"])
    return {"payment": payment.pk, "journal": posted.pk, "amount": str(total)}


def reconcile(tenant, entity, through=None):
    settings = get_object_or_404(
        ValuationSettings, entity_id=entity, operation__tenant=tenant, entity__tenant=tenant,
    )
    ap = settings.accounts["ap"]
    bills = posted_bills(tenant, entity)
    lines = Line.objects.filter(account_id=ap, journal__tenant=tenant, journal__entity_id=entity)
    if through:
        bills = bills.filter(journal__intent__date__lte=through)
        lines = lines.filter(journal__intent__date__lte=through)
    open_items = []
    balance = Decimal("0.00")
    for bill in bills.order_by("supplier_id", "pk"):
        face = ledger_amount(lines.filter(journal_id=bill.journal_id))
        allocations = bill.payment_allocations.filter(payment__journal__isnull=False)
        if through:
            allocations = allocations.filter(payment__journal__intent__date__lte=through)
        paid = allocations.aggregate(amount=Sum("amount", default=0))["amount"]
        remaining = face - paid
        balance += remaining
        open_items.append({
            "bill": bill.pk, "supplier": bill.supplier_id, "number": bill.number,
            "invoiced": str(face), "paid": str(paid), "remaining": str(remaining),
            "status": "settled" if not remaining else "partial" if paid else "open",
        })
    gl = ledger_amount(lines)
    return {"items": open_items, "subledger": str(balance), "gl_ap": str(gl), "difference": str(balance - gl)}
