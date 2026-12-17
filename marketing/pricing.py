from decimal import Decimal

from .models import Record, SchemeOffer


def eligible_agreement(*, entity, customer, product, quantity, day):
    records = Record.objects.filter(
        kind=Record.Kind.AGREEMENT, approved__isnull=False,
        campaign__tenant_id=entity.tenant_id, campaign__entity=entity,
        campaign__checker__isnull=False, campaign__start__lte=day, campaign__end__gte=day,
        payload__customer=customer, payload__product=product,
        payload__start__lte=day.isoformat(), payload__end__gte=day.isoformat(),
    ).order_by("campaign_id", "series", "-revision").distinct("campaign_id", "series")
    return max(
        (record for record in records if record.payload["minimum_quantity"] <= quantity),
        key=lambda record: (Decimal(record.payload["discount_percent"]), -record.pk),
        default=None,
    )


def eligible_offer(scheme, *, entity, distributor, outlet, quantity, day):
    offer = getattr(scheme, "marketing_offer", None)
    if offer is None:
        return True
    record = offer.record
    if (
        record.approved is None or record.campaign.checker_id is None
        or record.campaign.entity_id != entity.pk
        or not record.campaign.start <= day <= record.campaign.end
        or (offer.distributor_id is not None and offer.distributor_id != distributor.pk)
        or (offer.outlet_id is not None and (outlet is None or offer.outlet_id != outlet.pk))
        or quantity < offer.minimum_quantity
    ):
        return False
    return not SchemeOffer.objects.filter(
        record__campaign=record.campaign, record__series=record.series, record__revision__gt=record.revision,
        record__approved__isnull=False, scheme__valid_from__lte=day, scheme__valid_to__gte=day,
    ).exists()
