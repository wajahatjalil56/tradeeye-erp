from django.db.models import Count, Sum
from django.http import HttpResponse
from django.utils import timezone
from django.utils.http import content_disposition_header
from rest_framework.generics import get_object_or_404
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from . import claims, sales_roi, serializers as inputs, services
from .metrics import ratio, store_metrics
from .models import ClaimMapping, POSAsset, Record, Upload
from .scope import accessible_campaigns, campaign_for, entity_access, require, set_entity_access, set_project_access


def validate(serializer_class, data):
    serializer = serializer_class(data=data)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


class Write(APIView):
    action = None
    input_class = None
    status_code = 200

    def post(self, request, pk=None):
        args = (request.user, request.tenant) if pk is None else (request.user, request.tenant, pk)
        data = validate(self.input_class, request.data) if self.input_class else {}
        result = self.action(*args, **data)
        return Response(result if isinstance(result, dict) else {"id": result.pk}, status=self.status_code)


class Campaigns(Write):
    action = staticmethod(services.create_campaign)
    input_class = inputs.CampaignInput
    status_code = 201

    def get(self, request):
        require(request.user, request.tenant, "read")
        rows = accessible_campaigns(request.user, request.tenant).order_by("pk")
        return Response(list(rows.values("id", "entity", "code", "title", "start", "end", "budget", "checker_id")))


class Records(Write):
    action = staticmethod(services.create_record)
    input_class = inputs.RecordInput
    status_code = 201

    def get(self, request, pk):
        require(request.user, request.tenant, "read")
        campaign = campaign_for(request.user, request.tenant, pk)
        rows = campaign.records.order_by("pk").values(
            "id", "kind", "payload", "approved", "parent_id", "upload_id", "offer__scheme_id",
        )
        return Response(list(rows))


class Uploads(Write):
    action = staticmethod(services.upload_document)
    input_class = inputs.UploadInput
    status_code = 201
    parser_classes = [MultiPartParser, FormParser]


class Download(APIView):
    def get(self, request, pk):
        require(request.user, request.tenant, "read")
        document = get_object_or_404(
            Upload.objects.filter(campaign__in=accessible_campaigns(request.user, request.tenant)), pk=pk,
        )
        response = HttpResponse(bytes(document.content), content_type="application/octet-stream")
        response["Content-Disposition"] = content_disposition_header(True, document.name)
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "private, no-store"
        return response


class Mappings(Write):
    action = staticmethod(claims.create_mapping)
    input_class = inputs.MappingInput
    status_code = 201

    def get(self, request):
        require(request.user, request.tenant, "read")
        entities = entity_access(request.user, request.tenant).values("entity_id")
        rows = ClaimMapping.objects.filter(entity_id__in=entities).order_by("pk")
        return Response(list(rows.values("id", "entity", "distributor", "revision", "expense", "party", "checker_id")))


class Claims(Write):
    action = staticmethod(claims.draft_claim)
    input_class = inputs.ClaimInput
    status_code = 201

    def get(self, request, pk):
        return Response(claims.list_for(request.user, request.tenant, pk))


class PostClaim(APIView):
    def post(self, request, pk):
        journal = claims.post_claim(request.user, request.tenant, pk)
        return Response({"journal": journal.pk})


class Ageing(APIView):
    def get(self, request, pk):
        day = validate(inputs.AgeingInput, request.query_params).get("day", timezone.localdate())
        return Response(claims.ageing(request.user, request.tenant, pk, day))


class ROI(APIView):
    def get(self, request, pk):
        through = validate(inputs.ROIInput, request.query_params).get("through", timezone.localdate())
        return Response(sales_roi.report(request.user, request.tenant, pk, through))


class Metrics(APIView):
    def get(self, request, pk):
        require(request.user, request.tenant, "read")
        campaign = campaign_for(request.user, request.tenant, pk)
        active = claims.reserved_claims(campaign)
        committed = active.aggregate(total=Sum("amount", default=0))["total"]
        posted = active.filter(open_item__intent__journal__isnull=False).aggregate(total=Sum("amount", default=0))["total"]
        fields = ("available", "listed", "brand_facings", "total_facings", "passed", "checks")
        audits = [
            {"record": row.pk, **store_metrics(**{key: row.payload[key] for key in fields})}
            for row in campaign.records.filter(kind=Record.Kind.STORE_AUDIT, approved__isnull=False).order_by("pk")
        ]
        return Response({
            "budget": campaign.budget, "reserved": committed, "pending": committed - posted,
            "posted": posted, "remaining": campaign.budget - committed, "utilization": ratio(posted, campaign.budget),
            "audits": audits,
        })


class Assets(Write):
    action = staticmethod(services.register_asset)
    input_class = inputs.AssetInput
    status_code = 201

    def get(self, request, pk):
        require(request.user, request.tenant, "read")
        campaign = campaign_for(request.user, request.tenant, pk)
        rows = POSAsset.objects.filter(campaign=campaign).annotate(event_count=Count("history")).order_by("pk")
        return Response(list(rows.values("id", "tag", "registration_id", "event_count")))


class Custody(Write):
    action = staticmethod(services.record_custody)
    input_class = inputs.CustodyInput
    status_code = 201

    def get(self, request, pk):
        require(request.user, request.tenant, "read")
        asset = get_object_or_404(
            POSAsset.objects.filter(campaign__in=accessible_campaigns(request.user, request.tenant)), pk=pk,
        )
        return Response(list(asset.history.order_by("pk").values(
            "id", "kind", "outlet_id", "evidence_id", "condition", "actor_id", "created",
        )))


class EntityGrants(Write):
    action = staticmethod(set_entity_access)
    input_class = inputs.EntityMemberAccess


class ProjectGrants(Write):
    action = staticmethod(set_project_access)
    input_class = inputs.MemberAccess
