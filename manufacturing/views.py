from decimal import Decimal

from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from . import advanced, services
from .models import CostCharge


class Identifier(serializers.IntegerField):
    def __init__(self, **kwargs):
        super().__init__(min_value=1, max_value=2**63 - 1, **kwargs)


class Units(serializers.IntegerField):
    def __init__(self, **kwargs):
        super().__init__(min_value=1, max_value=2**31 - 1, **kwargs)


class Material(serializers.Serializer):
    product = Identifier()
    quantity = Units()


class BillOfMaterials(serializers.Serializer):
    entity = Identifier()
    product = Identifier()
    revision = Units()
    materials = Material(many=True, min_length=1, max_length=100)


class ProductionRun(serializers.Serializer):
    bom = Identifier()
    warehouse = Identifier()
    quantity = Units()


class MaterialPlan(ProductionRun):
    date = serializers.DateField()


class Posting(serializers.Serializer):
    date = serializers.DateField()
    period = Identifier()


class Issue(Posting):
    wip = Identifier()


class Finish(Posting):
    inventory = Identifier()
    batch = serializers.CharField(max_length=64)
    expiry = serializers.DateField()
    quarantine_bin = Identifier()


class QualityRelease(serializers.Serializer):
    date = serializers.DateField()
    bin = Identifier()
    decision = serializers.ChoiceField(choices=["pass"])
    evidence = serializers.CharField(max_length=500)
    destination = Identifier(required=False)


class Charge(Posting):
    key = serializers.CharField(max_length=80)
    kind = serializers.ChoiceField(choices=CostCharge.Kind.choices)
    amount = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    credit = Identifier()


class RecallInput(serializers.Serializer):
    lot = Identifier()
    reason = serializers.CharField(max_length=500)


class RecallReport(APIView):
    def get(self, request, pk):
        return Response(advanced.recall_report(request.user, request.tenant, pk))


class Manufacturing(APIView):
    action = None
    serializer_class = None

    def post(self, request, pk=None):
        args = (request.user, request.tenant) if pk is None else (request.user, request.tenant, pk)
        payload = {}
        if self.serializer_class is not None:
            serializer = self.serializer_class(data=request.data)
            serializer.is_valid(raise_exception=True)
            payload = serializer.validated_data
        obj = self.action(*args, **payload)
        return Response(obj if isinstance(obj, list) else {"id": obj.pk})


class Trace(APIView):
    def get(self, request, pk):
        return Response(services.trace(request.user, request.tenant, pk))
