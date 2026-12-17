from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from django.db import IntegrityError, transaction
from django.db.models import F, Q, Sum
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404

from finance.models import Journal, OpenItem, PartyAccount
from finance.services import audit, require as require_finance
from fulfillment.models import DispatchAllocation
from inventory.services import ReferenceConflict
from sales.models import Order
from warehouse.models import Operation, ValuationSettings, ValuedMovement

from .metrics import promotion_roi
from .models import Record, VerifiedSale
from .scope import campaign_for, require


ZERO = Decimal("0.00")
CENT = Decimal("0.01")


def campaign_lines(campaign):
    return Q(agreement__campaign=campaign) | Q(scheme__marketing_offer__record__campaign=campaign)


def campaign_orders(campaign):
    return Order.objects.filter(
        tenant=campaign.tenant, entity=campaign.entity,
    ).filter(Q(lines__agreement__campaign=campaign)
             | Q(lines__scheme__marketing_offer__record__campaign=campaign)).distinct()


def posted_revenue(invoice, through):
    intent = invoice.intent
    journal = getattr(intent, "journal", None)
    if (
        journal is None or intent.date > through or timezone.localdate(journal.posted_at) > through
        or journal.tenant_id != invoice.tenant_id or journal.entity_id != invoice.entity_id
        or intent.reversal_of_id or reversed_by(journal, through)
    ):
        return None
    entries = journal.entries.select_related("account")
    control = revenue = ZERO
    for entry in entries:
        if entry.account_id == invoice.party.control_id:
            control += entry.debit - entry.credit
        elif entry.account.kind == "income":
            revenue += entry.credit - entry.debit
        else:
            return None
    return revenue if revenue == control == invoice.amount else None


def reversed_by(journal, through):
    return Journal.objects.filter(
        intent__reversal_of=journal, intent__date__lte=through, posted_at__date__lte=through,
    ).exists()


def posted_invoice(tenant, order, invoice):
    item = get_object_or_404(
        OpenItem.objects.select_for_update(of=("self",)).select_related("intent__journal", "party", "party__control"),
        pk=invoice, tenant=tenant, entity_id=order.entity_id,
        party__tenant=tenant, party__entity_id=order.entity_id, party__side=PartyAccount.Side.AR,
        intent__tenant=tenant, intent__entity_id=order.entity_id,
    )
    if order.outlet_id and item.party.party_id != order.outlet.customer_id:
        raise ValidationError("The posted invoice must bill the Sales order customer.")
    if posted_revenue(item, timezone.localdate()) is None:
        raise ValidationError("A posted, unreversed AR invoice with traceable Sales revenue is required.")
    return item


@transaction.atomic
def verify(user, tenant, pk, order, invoice, evidence):
    require(user, tenant, "read")
    require_finance(user, tenant, "verify_sales_link")
    campaign = campaign_for(user, tenant, pk)
    source = get_object_or_404(
        Order.objects.select_related("outlet").select_for_update(of=("self",)),
        pk=order, pk__in=campaign_orders(campaign).values("pk"),
    )
    if source.status != "confirmed":
        raise ValidationError("A confirmed Sales order is required.")
    item = posted_invoice(tenant, source, invoice)
    if item.intent.maker_id == user.pk:
        raise PermissionDenied("The invoice requires an independent verifier.")
    existing = source.marketing_invoice_links.filter(revoked_at__isnull=True).first()
    if existing:
        if existing.invoice_id != item.pk or existing.evidence != evidence:
            raise ReferenceConflict("Revoke the existing verification before changing the link.")
        return existing
    lines, _ = sales_details(source, timezone.localdate())
    if sum(lines.values(), ZERO) != item.amount:
        raise ValidationError("Posted invoice revenue must match the net Sales order amount.")
    try:
        with transaction.atomic():
            link = VerifiedSale.objects.create(order=source, invoice=item, verifier=user, evidence=evidence)
    except IntegrityError as error:
        raise ReferenceConflict("The invoice is already verified against another Sales order.") from error
    audit(user, tenant, "marketing.sale.verify", link)
    return link


@transaction.atomic
def revoke(user, tenant, pk, order, reason):
    require(user, tenant, "read")
    require_finance(user, tenant, "verify_sales_link")
    campaign = campaign_for(user, tenant, pk)
    source = get_object_or_404(Order.objects.select_for_update(), pk=order,
                               pk__in=campaign_orders(campaign).values("pk"))
    link = get_object_or_404(source.marketing_invoice_links, revoked_at__isnull=True)
    link.revoked_at, link.revoked_by, link.revocation_reason = timezone.now(), user, reason
    link.save(update_fields=["revoked_at", "revoked_by", "revocation_reason"])
    audit(user, tenant, "marketing.sale.revoke", link)
    return link


def sales_details(order, through):
    allocations = DispatchAllocation.objects.filter(
        order_line__order=order, dispatch__pick__order=order, dispatch__tenant_id=order.tenant_id,
        dispatch__posted_at__date__lte=through, movement__tenant_id=order.tenant_id,
        movement__entity_id=order.entity_id, movement__kind="issue", movement__posted_at__date__lte=through,
        movement__batch__product_id=F("order_line__product_id"),
    ).select_related("movement", "deliveryline__proof")
    pieces = defaultdict(list)
    for allocation in allocations:
        pieces[allocation.order_line_id].append(allocation)
    net = {}
    for line in order.lines.all():
        refused = sum(
            allocation.deliveryline.refused
            for allocation in pieces[line.pk]
            if hasattr(allocation, "deliveryline") and timezone.localdate(allocation.deliveryline.proof.created_at) <= through
        )
        net[line.pk] = (line.total * (line.quantity - refused) / line.quantity).quantize(CENT, rounding=ROUND_HALF_UP)
    return net, pieces


def cost_entry(valuation, account, through, *, receipt=False):
    if valuation is None or valuation.journal_id is None:
        return None
    journal = valuation.journal
    if (
        journal.tenant_id != valuation.movement.tenant_id or journal.entity_id != valuation.movement.entity_id
        or journal.intent.date > through or timezone.localdate(journal.posted_at) > through
        or reversed_by(journal, through)
    ):
        return None
    amount = sum((entry.debit - entry.credit for entry in journal.entries.filter(
        account_id=account, account__kind="expense",
    )), ZERO)
    if (receipt and amount >= ZERO) or (not receipt and amount <= ZERO) or amount != -valuation.value_delta:
        return None
    return amount


def costs(campaign, line_ids, order, allocations, through):
    cogs_account = ValuationSettings.objects.filter(entity=campaign.entity).values_list("accounts", flat=True).first()
    cogs_account = (cogs_account or {}).get("cogs")
    totals = ZERO
    journals = set()
    for line in order.lines.all():
        if line.pk not in line_ids:
            continue
        pieces = allocations[line.pk]
        if sum(part.movement.quantity for part in pieces) != line.quantity:
            return "dispatch_not_fully_posted", ZERO, []
        for part in pieces:
            valuation = getattr(part.movement, "valuation", None)
            amount = cost_entry(valuation, cogs_account, through)
            if amount is None:
                return "dispatch_cogs_unposted", ZERO, []
            totals += amount
            journals.add(valuation.journal_id)
            delivery = getattr(part, "deliveryline", None)
            if delivery:
                receipts = Operation.objects.filter(
                    tenant=campaign.tenant, entity=campaign.entity, kind="inspect-return",
                    created_at__date__lte=through, result__delivery_line=delivery.pk,
                ).values_list("result", flat=True)
                accepted = {row["movement"] for row in receipts if row.get("movement") is not None}
                returns = list(ValuedMovement.objects.filter(
                    movement_id__in=accepted, movement__tenant=campaign.tenant, movement__entity=campaign.entity,
                    movement__batch_id=part.movement.batch_id, movement__kind="receipt",
                ).select_related("movement", "journal__intent"))
                if len(returns) != len(accepted):
                    return "return_cogs_unposted", ZERO, []
                for returned in returns:
                    amount = cost_entry(returned, cogs_account, through, receipt=True)
                    if amount is None:
                        return "return_cogs_unposted", ZERO, []
                    totals += amount
                    journals.add(returned.journal_id)
    return None, totals, sorted(journals)


def sales_result(campaign, order, through):
    if order.status != "confirmed":
        return {"order": order.pk, "reason": "order_not_confirmed"}
    link = order.marketing_invoice_links.filter(verified_at__date__lte=through).filter(
        Q(revoked_at__isnull=True) | Q(revoked_at__date__gt=through),
    ).select_related("invoice__intent__journal", "invoice__party").first()
    if link is None:
        return {"order": order.pk, "reason": "invoice_link_unverified"}
    invoice = link.invoice
    total = posted_revenue(invoice, through)
    net, allocations = sales_details(order, through)
    attributable = set(order.lines.filter(campaign_lines(campaign)).values_list("pk", flat=True))
    if invoice.tenant_id != campaign.tenant_id or invoice.entity_id != campaign.entity_id or total is None:
        return {"order": order.pk, "reason": "invoice_unposted_or_reversed"}
    if total != sum(net.values(), ZERO):
        return {"order": order.pk, "reason": "invoice_does_not_match_net_sales"}
    reason, cogs, journals = costs(campaign, attributable, order, allocations, through)
    if reason:
        return {"order": order.pk, "reason": reason}
    return {
        "order": order.pk, "revenue": sum((net[pk] for pk in attributable), ZERO), "cogs": cogs,
        "invoice": invoice.pk, "invoice_journal": invoice.intent.journal.pk, "cogs_journals": journals,
    }


def campaign_sales_orders(campaign, through):
    return campaign_orders(campaign).filter(created_at__date__lte=through).prefetch_related("lines").order_by("pk")


def posted_campaign_claims(campaign, through):
    return campaign.claims.filter(
        open_item__intent__date__lte=through, open_item__intent__journal__posted_at__date__lte=through,
    )


def report(user, tenant, pk, through):
    require(user, tenant, "read")
    require_finance(user, tenant, "read")
    return campaign_summary(campaign_for(user, tenant, pk), through)


def campaign_summary(campaign, through, *, orders=None, claims=None):
    included, excluded = [], []
    if orders is None:
        orders = campaign_sales_orders(campaign, through)
    for order in orders:
        result = sales_result(campaign, order, through)
        (excluded if "reason" in result else included).append(result)
    revenue = sum((sale["revenue"] for sale in included), ZERO)
    cogs = sum((sale["cogs"] for sale in included), ZERO)
    baseline = campaign.records.filter(
        kind=Record.Kind.BASELINE, approved__date__lte=through,
    ).order_by("-approved", "-pk").first()
    baseline_profit = Decimal(baseline.payload["profit"]) if baseline else None
    investment = (
        posted_campaign_claims(campaign, through).aggregate(total=Sum("amount", default=ZERO))["total"]
        if claims is None else sum((claim.amount for claim in claims), ZERO)
    )
    actual_profit = revenue - cogs if included else None
    roi = (
        promotion_roi(actual_profit, baseline_profit, investment)
        if actual_profit is not None and baseline_profit is not None else None
    )
    return {
        "through": through, "revenue": revenue, "cogs": cogs, "actual_profit": actual_profit,
        "baseline": baseline.pk if baseline else None, "baseline_profit": baseline_profit,
        "investment": investment, "roi": roi, "included": included, "excluded": excluded,
    }
