from decimal import Decimal

from django.db import transaction
from django.db.models import Q, Sum
from rest_framework.exceptions import ValidationError

from identity.models import LegalEntity
from masterdata.models import Customer, Supplier

from .models import Account, Allocation, Intent, Line, OpenItem, PartyAccount, Period, Settlement
from .services import audit, require


ZERO = Decimal("0.00")
AR = PartyAccount.Side.AR
AP = PartyAccount.Side.AP


def posted_items():
    return OpenItem.objects.filter(intent__journal__isnull=False)


def with_paid(items, through=None):
    posted = Q(allocation__settlement__intent__journal__isnull=False)
    if through is not None:
        posted &= Q(allocation__settlement__intent__date__lte=through)
    return items.annotate(paid=Sum("allocation__amount", filter=posted, default=ZERO))


def exposure(party):
    return sum((item.amount - item.paid for item in with_paid(posted_items().filter(party=party))), ZERO)


@transaction.atomic
def credit_headroom(user, tenant, party_id):
    require(user, tenant, "read")
    party = PartyAccount.objects.select_for_update(no_key=True).filter(
        tenant=tenant, entity__tenant=tenant, pk=party_id, side=AR,
    ).first()
    if party is None:
        raise ValidationError("Unknown AR account")
    return party.credit_limit - exposure(party)


@transaction.atomic
def configure(user, tenant, entity, side, party_id, control, credit_limit):
    from warehouse.models import ValuationSettings

    require(user, tenant, "configure")
    if not LegalEntity.objects.filter(tenant=tenant, pk=entity).exists():
        raise ValidationError("Invalid entity")
    control = Account.objects.select_for_update(no_key=True).filter(tenant=tenant, entity_id=entity, pk=control).first()
    masters = {AR: (Customer, "asset"), AP: (Supplier, "liability")}
    if side not in masters:
        raise ValidationError("Invalid party type")
    model, kind = masters[side]
    if control is None or control.kind != kind or not model.objects.filter(
        tenant=tenant, pk=party_id, is_active=True, deleted_at__isnull=True,
    ).exists():
        raise ValidationError("Invalid party or control account")
    if credit_limit < ZERO or (side == AP and credit_limit != ZERO):
        raise ValidationError("Invalid credit limit")
    if any(control.pk in accounts.values() for accounts in ValuationSettings.objects.filter(
        entity_id=entity, operation__tenant=tenant,
    ).values_list("accounts", flat=True)):
        raise ValidationError("Use a dedicated subledger control account")
    if Line.objects.filter(account=control).exists() and not PartyAccount.objects.filter(control=control).exists():
        raise ValidationError("Use a new unused control account")
    party = PartyAccount.objects.create(
        tenant=tenant, entity_id=entity, side=side, party_id=party_id, control=control, credit_limit=credit_limit,
    )
    audit(user, tenant, "finance.party_create", party)
    return party


def validate_allocations(party, day, amount, allocations):
    amounts = {row["item"]: row["amount"] for row in allocations}
    if not amounts or sum(amounts.values(), ZERO) != amount or len(amounts) != len(allocations):
        raise ValidationError("Settlement must be fully allocated to distinct items")
    items = with_paid(posted_items().filter(
        party=party, intent__date__lte=day, pk__in=amounts,
    )).in_bulk()
    if items.keys() != amounts.keys() or any(
        value <= ZERO or value > items[key].amount - items[key].paid for key, value in amounts.items()
    ):
        raise ValidationError("Invalid allocation or amount exceeds outstanding balance")


def journal_entries(party, offset, amount, is_item):
    debit, credit = (amount, ZERO) if (party.side == AR) == is_item else (ZERO, amount)
    return [
        {"account": party.control_id, "debit": debit, "credit": credit},
        {"account": offset, "debit": credit, "credit": debit},
    ]


@transaction.atomic
def draft(user, tenant, party_id, period_id, day, reference, offset_id, amount, document_no=None, due=None, allocations=None):
    require(user, tenant, "draft")
    return draft_document(user, tenant, party_id, period_id, day, reference, offset_id, amount,
                          document_no=document_no, due=due, allocations=allocations)


def draft_document(user, tenant, party_id, period_id, day, reference, offset_id, amount,
                   document_no=None, due=None, allocations=None):
    # Callers authorize their workflow and keep the draft in the same transaction.
    party = PartyAccount.objects.filter(tenant=tenant, entity__tenant=tenant, pk=party_id).first()
    if party is None:
        raise ValidationError("Unknown party")
    period = Period.objects.filter(
        tenant=tenant, entity_id=party.entity_id, pk=period_id, closed=False, start__lte=day, end__gte=day,
    ).first()
    offset = Account.objects.filter(tenant=tenant, entity_id=party.entity_id, pk=offset_id).first()
    if period is None or offset is None or PartyAccount.objects.filter(control=offset).exists():
        raise ValidationError("Invalid period or offset account")
    is_item = allocations is None
    expected_kind = ("income" if party.side == AR else "expense") if is_item else "asset"
    if amount <= ZERO or offset.kind != expected_kind:
        raise ValidationError("Invalid amount or offset account kind")
    if is_item:
        if not document_no or due is None or due < day:
            raise ValidationError("Invalid document number or due date")
    else:
        validate_allocations(party, day, amount, allocations)

    entries = journal_entries(party, offset_id, amount, is_item)
    intent = Intent.objects.create(
        tenant=tenant, entity_id=party.entity_id, period=period, date=day, reference=reference, maker=user,
        memo="Subledger document" if is_item else "Subledger settlement",
        lines=[{"account": row["account"], "debit": str(row["debit"]), "credit": str(row["credit"])} for row in entries],
    )
    scope = {"tenant": tenant, "entity_id": party.entity_id, "party": party, "intent": intent, "amount": amount}
    if is_item:
        record = OpenItem.objects.create(**scope, document_no=document_no, due=due)
    else:
        record = Settlement.objects.create(**scope)
        Allocation.objects.bulk_create([
            Allocation(settlement=record, item_id=row["item"], amount=row["amount"]) for row in allocations
        ])
    audit(user, tenant, "finance.subledger_draft", record)
    return intent


def reject_subledger_reversal(journal):
    from warehouse.models import SupplierBill, SupplierPayment

    if (
        OpenItem.objects.filter(intent_id=journal.intent_id).exists()
        or Settlement.objects.filter(intent_id=journal.intent_id).exists()
        or SupplierBill.objects.filter(journal=journal).exists()
        or SupplierPayment.objects.filter(journal=journal).exists()
    ):
        raise ValidationError("Subledger reversal workflow is unavailable")


def validate_post(intent, entries):
    if intent.reversal_of_id:
        reject_subledger_reversal(intent.reversal_of)
    ids = {row["account"] for row in entries}
    accounts = {
        account.pk: account for account in Account.objects.select_for_update(no_key=True).filter(pk__in=ids).order_by("pk")
    }
    controls = set(PartyAccount.objects.filter(control_id__in=ids).values_list("control_id", flat=True))
    item = OpenItem.objects.filter(intent=intent).first()
    settlement = Settlement.objects.filter(intent=intent).first()
    record = item or settlement
    if record is None:
        if controls:
            raise ValidationError("Control accounts require subledger posting")
        return
    party = PartyAccount.objects.select_for_update(no_key=True).get(pk=record.party_id)
    if (
        (item and settlement) or len(ids) != 2 or controls != {party.control_id}
        or party.tenant_id != intent.tenant_id or party.entity_id != intent.entity_id
        or record.tenant_id != intent.tenant_id or record.entity_id != intent.entity_id
    ):
        raise ValidationError("Invalid subledger scope")
    offset, = ids - controls
    expected_kind = ("income" if party.side == AR else "expense") if item else "asset"
    if accounts[offset].kind != expected_kind or entries != journal_entries(party, offset, record.amount, bool(item)):
        raise ValidationError("Journal does not match the subledger draft")
    if item and party.side == AR and exposure(party) + item.amount > party.credit_limit:
        raise ValidationError("Credit limit exceeded")
    if settlement:
        allocations = list(settlement.allocations.values("item", "amount"))
        validate_allocations(party, intent.date, settlement.amount, allocations)


def ageing(user, tenant, entity_id, day):
    require(user, tenant, "read")
    items = posted_items().filter(tenant=tenant, entity_id=entity_id, entity__tenant=tenant)
    return age_items(items, day)


def age_items(items, day):
    items = with_paid(items.filter(intent__date__lte=day), through=day).select_related("party").order_by("pk")
    result = []
    for item in items:
        balance = item.amount - item.paid
        if balance:
            days = (day - item.due).days
            bucket = next(label for upper, label in (
                (0, "current"), (30, "1-30"), (60, "31-60"), (90, "61-90"), (None, "90+"),
            ) if upper is None or days <= upper)
            result.append({
                "item": item.pk, "party": item.party_id, "side": item.party.side,
                "document": item.document_no, "balance": str(balance), "bucket": bucket,
            })
    return result


@transaction.atomic
def reconcile(user, tenant, entity_id):
    require(user, tenant, "read")
    accounts = Account.objects.select_for_update(no_key=True).filter(
        tenant=tenant, entity_id=entity_id, entity__tenant=tenant,
    ).order_by("pk")
    result = []
    for account in accounts:
        parties = list(PartyAccount.objects.filter(tenant=tenant, entity_id=entity_id, control=account))
        if not parties:
            continue
        expected = sum((exposure(party) if party.side == AR else -exposure(party) for party in parties), ZERO)
        totals = Line.objects.filter(
            account=account, journal__tenant=tenant, journal__entity_id=entity_id,
        ).aggregate(debit=Sum("debit", default=ZERO), credit=Sum("credit", default=ZERO))
        actual = totals["debit"] - totals["credit"]
        result.append({
            "account": account.pk, "subledger": str(expected), "gl": str(actual),
            "difference": str(actual - expected), "matched": actual == expected,
        })
    return result
