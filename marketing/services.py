import hashlib
import hmac
import json

from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404

from finance.services import audit
from inventory.services import ReferenceConflict
from masterdata.models import Customer, Distributor, Outlet, Product
from sales.models import Scheme

from .models import Campaign, CustodyEvent, POSAsset, ProjectAccess, Record, SchemeOffer, Upload
from .scope import campaign_for, require, require_entity
from .serializers import RECORD_INPUTS


MAX_UPLOAD_BYTES = 5 * 1024 * 1024
FILE_SIGNATURES = (
    (b"%PDF-", "application/pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
)
PARENT_KIND = {
    Record.Kind.PROOF: Record.Kind.ARTWORK,
    Record.Kind.PRINT_JOB: Record.Kind.PROOF,
    Record.Kind.PRINT_MILESTONE: Record.Kind.PRINT_JOB,
    Record.Kind.POSM: Record.Kind.PRINT_JOB,
}
RECORD_PROOF = {
    Record.Kind.ARTWORK: Upload.Purpose.ARTWORK,
    Record.Kind.PROOF: Upload.Purpose.PROOF,
    Record.Kind.PRINT_MILESTONE: Upload.Purpose.PROOF,
}


def active_master(model, tenant, pk):
    return get_object_or_404(model, tenant=tenant, pk=pk, active=True, is_active=True, deleted_at__isnull=True)


def independent(user, obj):
    from rest_framework.exceptions import PermissionDenied

    if obj.maker_id == user.pk:
        raise PermissionDenied("An independent checker is required.")


@transaction.atomic
def create_campaign(user, tenant, entity, code, title, start, end, budget):
    require(user, tenant, "create")
    grant = require_entity(user, tenant, entity)
    if end < start:
        raise ValidationError("Campaign end cannot precede its start.")
    campaign, created = Campaign.objects.get_or_create(
        tenant=tenant, code=code.lower(),
        defaults={"entity_id": entity, "title": title, "start": start, "end": end, "budget": budget, "maker": user},
    )
    fingerprint = (campaign.entity_id, campaign.title, campaign.start, campaign.end, campaign.budget, campaign.maker_id)
    if not created and (fingerprint != (entity, title, start, end, budget, user.pk)
                        or not ProjectAccess.objects.filter(campaign=campaign, grant=grant).exists()):
        raise ReferenceConflict("The campaign code is already in use.")
    if created:
        ProjectAccess.objects.create(campaign=campaign, grant=grant)
        audit(user, tenant, "marketing.campaign.create", campaign)
    return campaign


@transaction.atomic
def approve_campaign(user, tenant, pk):
    require(user, tenant, "approve")
    campaign = campaign_for(user, tenant, pk, lock=True)
    independent(user, campaign)
    if campaign.checker_id is None:
        campaign.checker = user
        campaign.save(update_fields=["checker"])
        audit(user, tenant, "marketing.campaign.approve", campaign)
    return campaign


def verified_upload(campaign, pk, purpose):
    return get_object_or_404(Upload.objects.defer("content"), pk=pk, campaign=campaign, purpose=purpose)


@transaction.atomic
def upload_document(user, tenant, pk, reference, purpose, sha256, file):
    require(user, tenant, "upload")
    campaign = campaign_for(user, tenant, pk, lock=True)
    if file.size > MAX_UPLOAD_BYTES:
        raise ValidationError("Marketing uploads are limited to 5 MiB.")
    content = file.read(MAX_UPLOAD_BYTES + 1)
    if not content or len(content) > MAX_UPLOAD_BYTES:
        raise ValidationError("Invalid marketing upload size.")
    digest = hashlib.sha256(content).hexdigest()
    if not hmac.compare_digest(sha256.lower(), digest):
        raise ValidationError("The upload does not match the supplied SHA-256 checksum.")
    media = next((kind for signature, kind in FILE_SIGNATURES if content.startswith(signature)), None)
    if media is None:
        raise ValidationError("Marketing uploads accept PDF, PNG and JPEG files.")
    obs = Upload.objects.defer("content").filter(campaign=campaign, reference=reference).first()
    if obs:
        if (obs.sha256, obs.purpose, obs.name, obs.uploader_id) != (digest, purpose, file.name, user.pk):
            raise ReferenceConflict("The upload reference already has different contents or metadata.")
        return obs
    obj = Upload.objects.create(
        campaign=campaign, reference=reference, purpose=purpose, sha256=digest,
        name=file.name, media_type=media, content=content, uploader=user,
    )
    audit(user, tenant, "marketing.upload.verify", obj)
    return obj


def parse_record(kind, payload):
    serializer_class = RECORD_INPUTS.get(kind)
    if serializer_class is None:
        raise ValidationError("Unknown marketing record type.")
    serializer = serializer_class(data=payload)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


def validate_record(campaign, kind, attrs):
    parent = None
    upload = None
    if kind in PARENT_KIND:
        parent = get_object_or_404(
            Record, campaign=campaign, pk=attrs["parent"], kind=PARENT_KIND[kind], approved__isnull=False,
        )
    if kind in RECORD_PROOF:
        upload = verified_upload(campaign, attrs["upload"], RECORD_PROOF[kind])
    if "customer" in attrs:
        active_master(Customer, campaign.tenant, attrs["customer"])
    outlet = active_master(Outlet, campaign.tenant, attrs["outlet"]) if "outlet" in attrs else None
    if kind in {Record.Kind.AGREEMENT, Record.Kind.SCHEME}:
        active_master(Product, campaign.tenant, attrs["product"])
        if not campaign.start <= attrs["start"] <= attrs["end"] <= campaign.end:
            raise ValidationError("Commercial terms dates must be within the campaign.")
    if kind == Record.Kind.SCHEME:
        if "distributor" in attrs:
            active_master(Distributor, campaign.tenant, attrs["distributor"])
            if outlet and outlet.distributor_id != attrs["distributor"]:
                raise ValidationError("The outlet must belong to the eligible distributor.")
    if kind == Record.Kind.POSM and not parent.record_set.filter(
        kind=Record.Kind.PRINT_MILESTONE, payload__stage="completed", approved__isnull=False,
    ).exists():
        raise ValidationError("POS materials require a completed print job.")
    return parent, upload


@transaction.atomic
def create_record(user, tenant, pk, key, kind, payload):
    require(user, tenant, "create")
    campaign = campaign_for(user, tenant, pk, lock=True)
    if campaign.checker_id is None:
        raise ValidationError("Campaign approval is required.")
    attrs = parse_record(kind, payload)
    canonical = json.loads(json.dumps(attrs, cls=DjangoJSONEncoder))
    prior = campaign.records.filter(key=key).first()
    if prior:
        if (prior.kind, prior.payload, prior.maker_id) != (kind, canonical, user.pk):
            raise ReferenceConflict("The record key already has a different payload.")
        return prior
    parent, upload = validate_record(campaign, kind, attrs)
    series, revision = attrs.get("code", "").lower(), attrs.get("revision")
    if revision is not None:
        latest = campaign.records.filter(kind=kind, series=series).order_by("-revision").first()
        if revision != (latest.revision + 1 if latest else 1):
            raise ValidationError("Use the next revision number in this series.")
        if latest is not None and latest.approved is None:
            raise ValidationError("Approve the previous revision before creating the next one.")
        if latest is not None and kind == Record.Kind.AGREEMENT and (
            latest.payload["customer"] != attrs["customer"]
            or latest.payload.get("product", attrs["product"]) != attrs["product"]
        ):
            raise ValidationError("An agreement revision must keep the same customer and SKU.")
    result = campaign.records.create(
        key=key, kind=kind, payload=canonical, series=series, revision=revision, parent=parent, upload=upload, maker=user,
    )
    audit(user, tenant, "marketing.record.create", result)
    return result


def publish_scheme(record, attrs):
    campaign = record.campaign
    # The native scheme stores the exact approved discount and is priced by Sales.
    scheme = Scheme.objects.create(
        tenant=campaign.tenant, code=f"mkt-{campaign.pk}-{record.pk}", version=record.revision,
        product_id=attrs["product"], percent=attrs["discount_percent"],
        valid_from=attrs["start"], valid_to=attrs["end"],
    )
    return SchemeOffer.objects.create(
        record=record, scheme=scheme, distributor_id=attrs.get("distributor"), outlet_id=attrs.get("outlet"),
        minimum_quantity=attrs["minimum_quantity"],
    )


@transaction.atomic
def approve_record(user, tenant, pk):
    require(user, tenant, "approve")
    record = get_object_or_404(Record.objects.filter(campaign__tenant=tenant), pk=pk)
    campaign = campaign_for(user, tenant, record.campaign_id, lock=True)
    record = get_object_or_404(campaign.records.select_for_update(of=("self",)), pk=pk)
    require(user, tenant, f"approve_{record.kind}")
    independent(user, record)
    if record.approved is not None:
        return record
    attrs = parse_record(record.kind, record.payload)
    parent, _ = validate_record(campaign, record.kind, attrs)
    if record.kind == Record.Kind.PRINT_MILESTONE:
        stages = set(parent.record_set.filter(
            kind=Record.Kind.PRINT_MILESTONE, approved__isnull=False,
        ).values_list("payload__stage", flat=True))
        if attrs["stage"] in stages or (attrs["stage"] == "completed" and "started" not in stages):
            raise ValidationError("Approve each print milestone once, in order.")
    if record.kind == Record.Kind.POSM:
        allocated = parent.record_set.filter(
            kind=Record.Kind.POSM, approved__isnull=False,
        ).values_list("payload__quantity", flat=True)
        if sum(allocated) + attrs["quantity"] > parent.payload["quantity"]:
            raise ValidationError("POS allocation exceeds the approved print quantity.")
    record.checker = user
    record.approved = timezone.now()
    record.save(update_fields=["checker", "approved"])
    if record.kind == Record.Kind.SCHEME:
        publish_scheme(record, attrs)
    audit(user, tenant, "marketing.record.approve", record)
    return record


@transaction.atomic
def register_asset(user, tenant, pk, registration, tag):
    require(user, tenant, "custody")
    campaign = campaign_for(user, tenant, pk, lock=True)
    record = get_object_or_404(campaign.records, pk=registration, kind=Record.Kind.POSM, approved__isnull=False)
    tag = tag.lower()
    asset = POSAsset.objects.filter(campaign=campaign, tag=tag).first()
    if asset:
        if asset.registration_id != registration:
            raise ReferenceConflict("The POS tag belongs to a different registration.")
        return asset
    if POSAsset.objects.filter(registration=record).count() >= record.payload["quantity"]:
        raise ValidationError("All assets in this approved POS allocation have been registered.")
    asset = POSAsset.objects.create(campaign=campaign, registration=record, tag=tag, created_by=user)
    audit(user, tenant, "marketing.pos.register", asset)
    return asset


@transaction.atomic
def record_custody(user, tenant, pk, reference, kind, outlet, evidence, condition):
    require(user, tenant, "custody")
    asset = get_object_or_404(POSAsset.objects.filter(campaign__tenant=tenant), pk=pk)
    campaign = campaign_for(user, tenant, asset.campaign_id, lock=True)
    asset = get_object_or_404(POSAsset.objects.select_related("registration"), pk=pk, campaign=campaign)
    existing = asset.history.filter(reference=reference).first()
    if existing:
        if (existing.kind, existing.outlet_id, existing.evidence_id, existing.condition, existing.actor_id) != (
            kind, outlet, evidence, condition, user.pk,
        ):
            raise ReferenceConflict("The custody reference already has a different payload.")
        return existing
    document = verified_upload(campaign, evidence, Upload.Purpose.CUSTODY)
    previous = asset.history.order_by("-pk").first()
    deployed = previous is not None and previous.kind == CustodyEvent.Kind.DEPLOY
    if kind == CustodyEvent.Kind.DEPLOY:
        active_master(Outlet, tenant, outlet)
        if deployed or outlet != asset.registration.payload["outlet"]:
            raise ValidationError("Deployment requires an available asset and the approved outlet.")
    elif not deployed or outlet != previous.outlet_id:
        raise ValidationError("Return requires an active deployment from this outlet.")
    event = asset.history.create(
        reference=reference, kind=kind, outlet_id=outlet, evidence=document, condition=condition, actor=user,
    )
    audit(user, tenant, f"marketing.pos.{kind}", event)
    return event
