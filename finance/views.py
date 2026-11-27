from django.db import IntegrityError, transaction
from django.db.models import F, Sum
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response

from hr.models import Payroll

from .models import Account, Intent, Journal, Line, Period
from .serializers import (
    AccountSerializer,
    IntentSerializer,
    JournalSerializer,
    PeriodSerializer,
    ReversalSerializer,
    TrialBalanceQuerySerializer,
    TrialBalanceRowSerializer,
)
from .services import audit, post, require
from .subledger import reject_subledger_reversal


class FinanceView(viewsets.GenericViewSet):
    create_permission = None

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        permission = self.create_permission if self.action == "create" else "read"
        require(request.user, request.tenant, permission)

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if tenant is None:
            return self.queryset.none()
        return self.queryset.filter(tenant=tenant).order_by("pk")


class ConfiguredRecordView(
    mixins.CreateModelMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, FinanceView
):
    create_permission = "configure"

    def perform_create(self, serializer):
        request = self.request
        try:
            with transaction.atomic():
                obj = serializer.save(tenant=request.tenant, **self.create_fields())
                audit(request.user, request.tenant, "finance.create", obj)
        except IntegrityError as exc:
            raise ValidationError("Duplicate or invalid record") from exc

    def create_fields(self):
        return {}


class Accounts(ConfiguredRecordView):
    queryset = Account.objects.all()
    serializer_class = AccountSerializer


class Periods(ConfiguredRecordView):
    queryset = Period.objects.all()
    serializer_class = PeriodSerializer

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def close(self, request, pk=None):
        require(request.user, request.tenant, "close")
        with transaction.atomic():
            period = get_object_or_404(self.get_queryset().select_for_update(), pk=pk)
            period.closed = True
            period.save(update_fields=["closed"])
            audit(request.user, request.tenant, "finance.close", period)
        return Response(self.get_serializer(period).data)


class Intents(ConfiguredRecordView):
    queryset = Intent.objects.all()
    serializer_class = IntentSerializer
    create_permission = "draft"

    def get_queryset(self):
        return super().get_queryset().filter(payroll__isnull=True)

    def create_fields(self):
        return {"maker": self.request.user}

    @extend_schema(request=None, responses=JournalSerializer)
    @action(detail=True, methods=["post"])
    def post(self, request, pk=None):
        journal = post(request.user, request.tenant, self.get_object().pk)
        return Response(JournalSerializer(journal).data)


class Journals(mixins.ListModelMixin, mixins.RetrieveModelMixin, FinanceView):
    queryset = Journal.objects.prefetch_related("entries")
    serializer_class = JournalSerializer

    @extend_schema(request=ReversalSerializer, responses={201: IntentSerializer})
    @action(detail=True, methods=["post"])
    def reverse(self, request, pk=None):
        require(request.user, request.tenant, "draft")
        original = self.get_object()
        if Payroll.objects.filter(intent_id=original.intent_id).exists():
            raise ValidationError("Payroll reversal requires a coordinated workflow")
        reject_subledger_reversal(original)
        serializer = ReversalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            with transaction.atomic():
                period = Period.objects.select_for_update().filter(
                    pk=data["period"], tenant=request.tenant, entity_id=original.entity_id,
                    closed=False, start__lte=data["date"], end__gte=data["date"],
                ).first()
                if period is None:
                    raise ValidationError("Invalid period")
                intent = Intent.objects.create(
                    tenant=request.tenant, entity_id=original.entity_id, reference=data["reference"],
                    period=period, date=data["date"], memo=data["reason"], maker=request.user,
                    reversal_of=original,
                    lines=[
                        {"account": line.account_id, "debit": str(line.credit), "credit": str(line.debit)}
                        for line in original.entries.all()
                    ],
                )
                audit(request.user, request.tenant, "finance.reverse_draft", intent)
        except IntegrityError as exc:
            raise ValidationError("Duplicate reversal or reference") from exc
        return Response(IntentSerializer(intent).data, status=status.HTTP_201_CREATED)

    @extend_schema(parameters=[TrialBalanceQuerySerializer], responses=TrialBalanceRowSerializer(many=True))
    @action(detail=False, methods=["get"])
    def trial_balance(self, request):
        query = TrialBalanceQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        rows = (
            Line.objects.filter(
                journal__tenant=request.tenant, journal__entity_id=query.validated_data["entity"]
            )
            .values("account_id", "account__code")
            .annotate(debit=Sum("debit"), credit=Sum("credit"))
            .annotate(balance=F("debit") - F("credit"))
            .order_by("account__code")
        )
        return Response(TrialBalanceRowSerializer(rows, many=True).data)
