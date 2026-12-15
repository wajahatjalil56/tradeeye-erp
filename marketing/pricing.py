from .models import SchemeOffer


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
