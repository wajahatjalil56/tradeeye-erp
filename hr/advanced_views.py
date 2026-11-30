from django.db import IntegrityError
from django.http import HttpResponse
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from . import advanced
from .bank_export import TEST_FORMAT
from .models import Employee
from .services import require
from .views import identifier


class RecordInput(serializers.Serializer):
    entity = identifier()
    employee = serializers.IntegerField(min_value=1, max_value=2**63 - 1, required=False, allow_null=True)
    kind = serializers.ChoiceField(choices=sorted(advanced.KINDS))
    key = serializers.CharField(max_length=100)
    day = serializers.DateField()
    payload = serializers.JSONField()


class BatchInput(serializers.Serializer):
    run_id = identifier()
    period_id = identifier()
    bank_id = identifier()
    day = serializers.DateField()
    reference = serializers.CharField(max_length=100)


class DatedQuery(serializers.Serializer):
    entity = identifier()
    day = serializers.DateField()


class EstimateQuery(DatedQuery):
    scheme = serializers.ChoiceField(choices=sorted(advanced.SCHEMES))
    base = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=advanced.ZERO)


class Records(APIView):
    def post(self, request):
        data = RecordInput(data=request.data)
        data.is_valid(raise_exception=True)
        row = advanced.record(request.user, request.tenant, **data.validated_data)
        return Response({"id": row.pk})


class Approve(APIView):
    def post(self, request, pk):
        row = advanced.approve(request.user, request.tenant, pk)
        return Response({"id": row.pk})


class Batches(APIView):
    def post(self, request):
        data = BatchInput(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            batch = advanced.prepare_batch(request.user, request.tenant, **data.validated_data)
        except IntegrityError as exc:
            raise ValidationError("Duplicate bank statement reference or payroll batch") from exc
        return Response({"id": batch.pk}, status=status.HTTP_201_CREATED)


class Review(APIView):
    def post(self, request, pk):
        batch = advanced.review_batch(request.user, request.tenant, pk)
        return Response({"id": batch.pk, "controller": batch.controller_id})


class Settle(APIView):
    def post(self, request, pk):
        batch = advanced.settle(request.user, request.tenant, pk)
        return Response({"id": batch.pk, "journal": batch.journal_id})


class Reconcile(APIView):
    def get(self, request, pk):
        return Response(advanced.reconcile(request.user, request.tenant, pk))


class KPIs(APIView):
    def get(self, request):
        data = DatedQuery(data=request.query_params)
        data.is_valid(raise_exception=True)
        return Response(advanced.kpis(request.user, request.tenant, **data.validated_data))


class Estimate(APIView):
    def get(self, request):
        data = EstimateQuery(data=request.query_params)
        data.is_valid(raise_exception=True)
        return Response(advanced.estimate(request.user, request.tenant, **data.validated_data))


class LeaveBalance(APIView):
    def get(self, request, pk):
        require(request.user, request.tenant, "leave_read")
        serializer = serializers.Serializer(data=request.query_params)
        serializer.fields["day"] = serializers.DateField()
        serializer.is_valid(raise_exception=True)
        employee = Employee.objects.filter(pk=pk, tenant=request.tenant, entity__tenant=request.tenant).first()
        if employee is None:
            raise NotFound("Unknown employee")
        total = advanced.leave_balance(employee, serializer.validated_data["day"])
        return Response({"employee": pk, "balance": str(total)})


class EvidenceInput(serializers.Serializer):
    reference = serializers.CharField(max_length=100)
    amount = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=advanced.ZERO)
    evidence_id = serializers.CharField(max_length=100)


class BankEvidence(APIView):
    def post(self, request, pk):
        data = EvidenceInput(data=request.data)
        data.is_valid(raise_exception=True)
        batch = advanced.verify_evidence(request.user, request.tenant, pk, **data.validated_data)
        return Response({"id": batch.pk, "verified": True})


class BankExport(APIView):
    def get(self, request, pk):
        if request.query_params.get("layout") == TEST_FORMAT:
            content, count, total = advanced.export_batch(request.user, request.tenant, pk, test_csv=True)
            response = HttpResponse(content, content_type="text/csv; charset=utf-8")
            response["Content-Disposition"] = f'attachment; filename="{TEST_FORMAT}-{pk}.csv"'
            response["X-Record-Count"] = str(count)
            response["X-Batch-Total"] = str(total)
            return response
        return Response(advanced.export_batch(request.user, request.tenant, pk))


class ControlQuery(serializers.Serializer):
    entity = identifier()
    account = identifier()


class ControlReconcile(APIView):
    def get(self, request):
        data = ControlQuery(data=request.query_params)
        data.is_valid(raise_exception=True)
        return Response(advanced.reconcile_control(request.user, request.tenant, **data.validated_data))
