from decimal import Decimal

from django.db import IntegrityError
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from . import subledger
from .models import PartyAccount
from .serializers import TrialBalanceQuerySerializer


def identifier():
    return serializers.IntegerField(min_value=1, max_value=2**63 - 1)


def money(minimum=Decimal("0.01")):
    return serializers.DecimalField(max_digits=18, decimal_places=2, min_value=minimum)


class PartyInput(serializers.Serializer):
    entity = identifier()
    side = serializers.ChoiceField(choices=PartyAccount.Side.choices)
    party_id = identifier()
    control = identifier()
    credit_limit = money(Decimal("0.00"))


class AllocationInput(serializers.Serializer):
    item = identifier()
    amount = money()


class DraftInput(serializers.Serializer):
    party_id = identifier()
    period_id = identifier()
    day = serializers.DateField()
    reference = serializers.UUIDField()
    offset_id = identifier()
    amount = money()
    document_no = serializers.CharField(max_length=80, required=False)
    due = serializers.DateField(required=False)
    allocations = AllocationInput(many=True, required=False, min_length=1, max_length=200)

    def validate(self, attrs):
        fields = {"document_no", "due"}
        if "allocations" in attrs:
            if fields & attrs.keys():
                raise ValidationError("Settlements cannot specify a document number or due date")
        elif not fields <= attrs.keys():
            raise ValidationError("Document number and due date required")
        return attrs


class AgeingInput(TrialBalanceQuerySerializer):
    day = serializers.DateField(required=False)


class Parties(APIView):
    def get(self, request):
        subledger.require(request.user, request.tenant, "read")
        rows = PartyAccount.objects.filter(tenant=request.tenant, entity__tenant=request.tenant).order_by("pk").values(
            "id", "entity_id", "side", "party_id", "control_id", "credit_limit",
        )
        return Response([{**row, "credit_limit": str(row["credit_limit"])} for row in rows])

    def post(self, request):
        data = PartyInput(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            party = subledger.configure(request.user, request.tenant, **data.validated_data)
        except IntegrityError as exc:
            raise ValidationError("Duplicate or invalid party account") from exc
        return Response({"id": party.pk}, status=status.HTTP_201_CREATED)


class Drafts(APIView):
    def post(self, request):
        data = DraftInput(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            intent = subledger.draft(request.user, request.tenant, **data.validated_data)
        except IntegrityError as exc:
            raise ValidationError("Duplicate reference or document") from exc
        return Response({"intent": intent.pk}, status=status.HTTP_201_CREATED)


class Credit(APIView):
    def get(self, request, pk):
        return Response({"headroom": str(subledger.credit_headroom(request.user, request.tenant, pk))})


class Ageing(APIView):
    def get(self, request):
        query = AgeingInput(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data
        return Response(subledger.ageing(
            request.user, request.tenant, data["entity"], data.get("day", timezone.localdate()),
        ))


class Reconcile(APIView):
    def get(self, request):
        query = TrialBalanceQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        return Response(subledger.reconcile(request.user, request.tenant, query.validated_data["entity"]))
