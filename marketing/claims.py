from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Sum
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404

from finance import subledger
from finance.models import Account, OpenItem, PartyAccount, Period
from finance.services import audit, post
from finance.services import require as require_finance
from inventory.services import ReferenceConflict
from masterdata.models import Distributor, Supplier

from . import claim_sla
from .models import Claim, ClaimMapping, ClaimSLATimer, Upload
from .scope import campaign_for, require, require_entity
from .services import active_master, independent, verified_upload


def validate_mapping(tenant, entity, distributor, expense, party):
    active_master(Distributor, tenant, distributor)
    account = get_object_or_404(Account, pk=expense, tenant=tenant, entity_id=entity, kind="expense")
    payee = get_object_or_404(
        PartyAccount.objects.select_related("control"),
        pk=party, tenant=tenant, entity_id=entity, side=PartyAccount.Side.AP,
        control__tenant=tenant, control__entity_id=entity, control__kind="liability",
    )
    active_master(Supplier, tenant, payee.party_id)
    if PartyAccount.objects.filter(control=account).exists():
        raise ValidationError("The claim expense account cannot be a subledger control.")
    return payee


@transaction.atomic
def create_mapping(user, tenant, entity, distributor, revision, expense, party):
    require(user, tenant, "mapping_create")
    require_entity(user, tenant, entity)
    validate_mapping(tenant, entity, distributor, expense, party)
    obj, created = ClaimMapping.objects.get_or_create(
        entity_id=entity, distributor_id=distributor, revision=revision,
        defaults={"expense_id": expense, "party_id": party, "maker": user},
    )
    if not created and (obj.expense_id, obj.party_id, obj.maker_id) != (expense, party, user.pk):
        raise ReferenceConflict("This mapping revision already has different accounts.")
    if created:
        audit(user, tenant, "marketing.mapping.create", obj)
    return obj


@transaction.atomic
def approve_mapping(user, tenant, pk):
    require(user, tenant, "mapping_approve")
    require_finance(user, tenant, "configure")
    obj = get_object_or_404(ClaimMapping.objects.select_for_update(of=("self",)), pk=pk, entity__tenant=tenant)
    require_entity(user, tenant, obj.entity_id)
    independent(user, obj)
    if obj.checker_id is None:
        validate_mapping(tenant, obj.entity_id, obj.distributor_id, obj.expense_id, obj.party_id)
        obj.checker = user
        obj.save(update_fields=["checker"])
        audit(user, tenant, "marketing.mapping.approve", obj)
    return obj


def reserved_claims(campaign):
    return campaign.claims.filter(cancelled_at__isnull=True)


@transaction.atomic
def draft_claim(user, tenant, pk, reference, distributor, document, amount, period, day, due, evidence):
    require(user, tenant, "claim_create")
    campaign = campaign_for(user, tenant, pk, lock=True)
    prior = campaign.claims.filter(reference=reference).first()
    if prior:
        if (
            prior.distributor_id, prior.document, prior.amount, prior.period_id, prior.date,
            prior.due, prior.evidence_id, prior.maker_id,
        ) != (distributor, document, amount, period, day, due, evidence, user.pk):
            raise ReferenceConflict("The claim reference already has a different payload.")
        return prior
    if campaign.checker_id is None or not campaign.start <= day <= campaign.end or due < day:
        raise ValidationError("An approved campaign, eligible claim date and valid due date are required.")
    evidence_file = verified_upload(campaign, evidence, Upload.Purpose.CLAIM)
    mapping = ClaimMapping.objects.filter(
        entity=campaign.entity, distributor_id=distributor, checker__isnull=False,
    ).order_by("-revision").first()
    if mapping is None:
        raise ValidationError("No approved AP mapping exists for this distributor and legal entity.")
    validate_mapping(tenant, campaign.entity_id, distributor, mapping.expense_id, mapping.party_id)
    if not Period.objects.filter(
        pk=period, tenant=tenant, entity=campaign.entity, closed=False, start__lte=day, end__gte=day,
    ).exists():
        raise ValidationError("The claim must use an open period for its legal entity and date.")
    used = reserved_claims(campaign).aggregate(total=Sum("amount", default=Decimal("0.00")))["total"]
    if used + amount > campaign.budget:
        raise ValidationError("The claim exceeds the remaining campaign budget.")
    try:
        with transaction.atomic():
            result = Claim.objects.create(
                campaign=campaign, entity=campaign.entity, mapping=mapping, distributor_id=distributor,
                reference=reference, document=document, amount=amount, period_id=period,
                date=day, due=due, maker=user, evidence=evidence_file,
            )
    except IntegrityError as exc:
        raise ReferenceConflict("This active claim document or reference is already in use.") from exc
    claim_sla.on_submit(result)
    audit(user, tenant, "marketing.claim.draft", result)
    return result


def locked_claim(user, tenant, pk):
    claim = get_object_or_404(Claim.objects.only("campaign"), pk=pk, campaign__tenant=tenant)
    campaign = campaign_for(user, tenant, claim.campaign_id, lock=True)
    return get_object_or_404(
        campaign.claims.select_for_update(of=("self",)).select_related("mapping", "open_item"),
        pk=pk,
    )


@transaction.atomic
def cancel_claim(user, tenant, pk, reason):
    require(user, tenant, "claim_cancel")
    claim = locked_claim(user, tenant, pk)
    if claim.open_item_id:
        raise ValidationError("A posted claim requires a coordinated AP correction.")
    if claim.cancelled_at:
        if claim.cancellation_reason != reason:
            raise ReferenceConflict("The claim was already cancelled with a different reason.")
        return claim
    claim.cancelled_at = timezone.now()
    claim.cancelled_by = user
    claim.cancellation_reason = reason
    claim.save(update_fields=["cancelled_at", "cancelled_by", "cancellation_reason"])
    claim_sla.on_cancel(claim, claim.cancelled_at)
    audit(user, tenant, "marketing.claim.cancel", claim)
    return claim


@transaction.atomic
def post_claim(user, tenant, pk):
    require(user, tenant, "claim_post")
    require_finance(user, tenant, "post")
    claim = locked_claim(user, tenant, pk)
    independent(user, claim)
    if claim.cancelled_at:
        raise ValidationError("Cancelled claims cannot be posted.")
    if claim.open_item_id:
        return post(user, tenant, claim.open_item.intent_id, marketing_claim_id=claim.pk)
    timer = claim_sla.approval_timer(claim)
    mapping = claim.mapping
    validate_mapping(tenant, claim.entity_id, claim.distributor_id, mapping.expense_id, mapping.party_id)
    reference = uuid5(NAMESPACE_URL, f"tradeeye:marketing:claim:{tenant.pk}:{claim.pk}:{claim.reference}")
    try:
        with transaction.atomic():
            intent = subledger.draft_document(
                claim.maker, tenant, mapping.party_id, claim.period_id, claim.date, reference,
                mapping.expense_id, claim.amount, document_no=claim.document, due=claim.due,
            )
            claim.open_item = OpenItem.objects.get(intent=intent)
            claim.save(update_fields=["open_item"])
            journal = post(user, tenant, intent.pk, marketing_claim_id=claim.pk)
    except IntegrityError as exc:
        raise ReferenceConflict("The AP document or Finance reference already exists.") from exc
    claim_sla.finish_timer(timer, journal.posted_at, user)
    audit(user, tenant, "marketing.claim.post", claim)
    return journal


def claim_post_allowed(user, tenant, claim, marketing_claim_id):
    if marketing_claim_id != claim.pk or claim.cancelled_at:
        raise PermissionDenied("Use the authorized marketing claim posting workflow.")
    require(user, tenant, "claim_post")
    campaign_for(user, tenant, claim.campaign_id)


def ageing(user, tenant, pk, day):
    require(user, tenant, "read")
    require_finance(user, tenant, "read")
    campaign = campaign_for(user, tenant, pk)
    items = subledger.posted_items().filter(tenant=tenant, entity=campaign.entity, claim__campaign=campaign)
    return subledger.age_items(items, day)


def list_for(user, tenant, pk):
    require(user, tenant, "read")
    campaign = campaign_for(user, tenant, pk)
    timers = ClaimSLATimer.objects.select_related("policy").order_by("pk")
    rows = campaign.claims.select_related("open_item__intent__journal").prefetch_related(
        Prefetch("sla_timers", queryset=timers),
    ).order_by("pk")
    now = timezone.now()
    return [{
        "id": row.pk, "reference": row.reference, "document": row.document, "amount": str(row.amount),
        "distributor": row.distributor_id, "evidence": row.evidence_id, "due": row.due,
        "status": "cancelled" if row.cancelled_at else "posted" if row.open_item_id else "reserved",
        "sla": [claim_sla.describe(timer, now) for timer in row.sla_timers.all()],
        "ap_item": row.open_item_id, "journal": row.open_item.intent.journal.pk if row.open_item_id else None,
    } for row in rows]
