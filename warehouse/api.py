from collections.abc import Mapping
from datetime import date
from decimal import Decimal

from django.db.models import Case, Exists, F, OuterRef, Q, Sum, Value, When
from django.urls import path
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from inventory.models import MIN_QUANTITY, StockBalance

from finance.models import Line as FinanceLine
from inventory.models import StockMovement

from . import accounting, delivery, payables, services
from .reporting import PrintView, operational_report
from .scope import entity_warehouses, require_warehouses, restrict, restrict_operations
from .models import (
    CarrierResource, ControlBin, CostPool, CountSession, DeliveryLine, DeliveryShipment, OpeningValue, Operation, QuarantineCase,
    TransitShipment, ValuationSettings, ValuedMovement,
)


def identifier(**kwargs):
    return serializers.IntegerField(min_value=1, max_value=2**63 - 1, **kwargs)


def quantity(minimum=MIN_QUANTITY):
    return serializers.DecimalField(max_digits=18, decimal_places=3, min_value=minimum)


def reason(**kwargs):
    return serializers.CharField(max_length=250, **kwargs)


class CommandInput(serializers.Serializer):
    reference = serializers.UUIDField()
    entity = identifier()

    def to_internal_value(self, data):
        if isinstance(data, Mapping) and (unknown := set(data) - self.fields.keys()):
            raise serializers.ValidationError({key: "Unexpected field." for key in sorted(unknown)})
        return super().to_internal_value(data)


class ControlBinInput(CommandInput):
    warehouse = identifier()
    code = serializers.CharField(max_length=32)
    name = serializers.CharField(max_length=200)
    kind = serializers.ChoiceField(choices=ControlBin.Kind.choices)


class CloseInput(CommandInput):
    order = identifier()
    reason = reason()


class EnrollReceivingInput(CommandInput):
    warehouse = identifier()


class RetainInput(CommandInput):
    grn_line = identifier()
    location = identifier()
    quantity = quantity()
    ownership = serializers.ChoiceField(choices=QuarantineCase.Ownership.choices)
    reason = reason()


class DispositionInput(CommandInput):
    case = identifier()
    quantity = quantity()
    disposition = serializers.ChoiceField(choices=("release", "supplier-return", "write-off"))
    reason = reason()
    destination = identifier(default=None, allow_null=True)
    accept_ownership = serializers.BooleanField(default=False)


class TransferInput(CommandInput):
    batch = identifier()
    quantity = quantity()
    source = identifier()
    destination = identifier()


class TransitDispatchInput(TransferInput):
    transit = identifier()


class TransitReceiveInput(CommandInput):
    shipment = identifier()
    quantity = quantity()


class TransitDiscrepancyInput(TransitReceiveInput):
    reason = reason()


class CountOpenInput(CommandInput):
    batch = identifier()
    location = identifier()


class CountInput(CommandInput):
    count = identifier()


class CountRecordInput(CountInput):
    counted = quantity(0)
    reason = reason()


class PackingLineInput(serializers.Serializer):
    product = identifier()
    quantity = quantity()


class PackingInput(CommandInput):
    pick = identifier()
    lines = PackingLineInput(many=True, min_length=1, max_length=100)
    route = serializers.CharField(max_length=100, allow_blank=True, default="")
    trip = serializers.CharField(max_length=100, allow_blank=True, default="")
    driver_reference = serializers.CharField(max_length=100, allow_blank=True, default="")
    vehicle_reference = serializers.CharField(max_length=100, allow_blank=True, default="")
    promised_date = serializers.DateField(default=None, allow_null=True)
    driver = identifier(required=False, allow_null=True)
    vehicle = identifier(required=False, allow_null=True)


class CarrierResourceInput(CommandInput):
    kind = serializers.ChoiceField(choices=("driver", "vehicle"))
    code = serializers.CharField(max_length=64)
    name = serializers.CharField(max_length=150)


class ShipInput(CommandInput):
    packing = identifier()


class DeliveryLineInput(serializers.Serializer):
    allocation = identifier()
    delivered = quantity(0)
    refused = quantity(0)


class DeliveryInput(CommandInput):
    shipment = identifier()
    proof = serializers.CharField(max_length=250)
    lines = DeliveryLineInput(many=True, min_length=1)


class ReturnInput(CommandInput):
    delivery_line = identifier()
    accepted = quantity(0)
    rejected = quantity(0)
    location = identifier()
    reason = reason()


def unit_price(**kwargs):
    return serializers.DecimalField(max_digits=18, decimal_places=4, **kwargs)


class ValuationConfigInput(CommandInput):
    accounts = serializers.DictField(child=identifier())
    price_tolerance = unit_price(min_value=0)


class ValueMovementInput(CommandInput):
    movement = identifier()
    unit_cost = unit_price(min_value=0, default=None, allow_null=True)
    evidence = reason(default="", allow_blank=True)


class BillLineInput(serializers.Serializer):
    grn_line = identifier()
    quantity = quantity()
    unit_price = unit_price(min_value=Decimal("0.0001"))


class BillInput(CommandInput):
    supplier = identifier()
    number = serializers.CharField(max_length=100)
    invoice_date = serializers.DateField()
    lines = BillLineInput(many=True, min_length=1, max_length=100)


class MatchInput(CommandInput):
    bill = identifier()
    exception_reason = reason(default="", allow_blank=True)


class PaymentAllocationInput(serializers.Serializer):
    bill = identifier()
    amount = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))


class PaymentDraftInput(CommandInput):
    supplier = identifier()
    external_reference = serializers.CharField(max_length=100)
    payment_date = serializers.DateField()
    bank_account = identifier()
    proof = serializers.CharField(max_length=250)
    allocations = PaymentAllocationInput(many=True, min_length=1, max_length=100)


class PaymentPostInput(CommandInput):
    payment = identifier()


class PaymentApproveInput(PaymentPostInput):
    reason = reason()


class OpeningDraftInput(CommandInput):
    product = identifier()
    quantity = quantity()
    value = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    evidence = reason()


class OpeningPostInput(CommandInput):
    draft = identifier()


class AdjustmentInput(CountOpenInput):
    quantity = quantity()
    direction = serializers.ChoiceField(choices=("receipt", "issue"))
    classification = serializers.ChoiceField(choices=("damage", "expiry", "correction"))
    reason = reason()


def transit_discrepancy(operation, **payload):
    return services.resolve_transit(operation, discrepancy=True, **payload)


COMMANDS = {
    "control-bin": ("configure", ControlBinInput, services.create_control_bin),
    "receiving-policy": ("configure", EnrollReceivingInput, services.enroll_receiving),
    "close-order": ("close", CloseInput, services.close_order),
    "retain-rejected": ("retain", RetainInput, services.retain_rejected),
    "quarantine-disposition": ("disposition", DispositionInput, services.dispose_quarantine),
    "putaway": ("move", TransferInput, services.putaway),
    "transit-dispatch": ("move", TransitDispatchInput, services.dispatch_transit),
    "transit-receive": ("receive", TransitReceiveInput, services.resolve_transit),
    "transit-discrepancy": ("disposition", TransitDiscrepancyInput, transit_discrepancy),
    "count-open": ("count", CountOpenInput, services.open_count),
    "count-record": ("count", CountRecordInput, services.record_count),
    "count-approve": ("approve_count", CountInput, services.approve_count),
    "count-post": ("post_count", CountInput, services.post_count),
    "pack": ("pack", PackingInput, delivery.pack),
    "carrier-resource": ("configure_carriers", CarrierResourceInput, delivery.register_resource),
    "ship": ("ship", ShipInput, delivery.ship),
    "delivery": ("delivery", DeliveryInput, delivery.capture_delivery),
    "inspect-return": ("inspect_return", ReturnInput, delivery.inspect_return),
    "valuation-config": ("configure_finance", ValuationConfigInput, accounting.configure),
    "value-movement": ("value", ValueMovementInput, accounting.value_movement),
    "bill-draft": ("bill_draft", BillInput, accounting.draft_bill),
    "bill-match": ("bill_match", MatchInput, accounting.match_bill),
    "payment-draft": ("payment_draft", PaymentDraftInput, payables.payment_draft),
    "payment-approve": ("treasury_approve", PaymentApproveInput, payables.payment_approve),
    "payment-post": ("payment_post", PaymentPostInput, payables.payment_post),
    "opening-draft": ("value_draft", OpeningDraftInput, accounting.draft_opening),
    "opening-post": ("value", OpeningPostInput, accounting.post_opening),
    "adjust-draft": ("adjust", AdjustmentInput, services.draft_adjustment),
    "adjust-post": ("approve_adjustment", OpeningPostInput, services.post_adjustment),
}


class OperationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Operation
        fields = ["id", "reference", "entity", "kind", "actor", "payload", "result", "created_at"]


class OperationView(APIView):
    serializer_class = OperationSerializer

    def post(self, request, kind):
        if kind not in COMMANDS:
            raise NotFound()
        permission, serializer_class, command = COMMANDS[kind]
        serializer = serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        operation, created = services.execute(
            request.user, request.tenant, kind, permission, command, **serializer.validated_data
        )
        return Response(OperationSerializer(operation).data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class ReportView(APIView):
    def get(self, request, report):
        services.require(request.user, request.tenant, "read")
        filters = serializers.Serializer(data=request.query_params)
        filters.fields["entity"] = identifier()
        filters.fields["through"] = serializers.DateField(required=False)
        filters.fields["from"] = serializers.DateField(required=False)
        filters.fields["days"] = serializers.IntegerField(min_value=0, max_value=365, default=30)
        filters.fields["threshold"] = serializers.DecimalField(max_digits=18, decimal_places=3, min_value=0, default=Decimal(0))
        filters.is_valid(raise_exception=True)
        entity = filters.validated_data["entity"]
        operations = Operation.objects.filter(tenant=request.tenant, entity_id=entity, entity__tenant=request.tenant)
        scoped = restrict_operations(operations, request.user, request.tenant)
        if report in {"valuation", "ap", "kpis", "carrier-resources"}:
            require_warehouses(request.user, request.tenant, *entity_warehouses(request.tenant, entity))
        if report == "ap":
            services.require(request.user, request.tenant, "ap_read")
            return Response(payables.reconcile(request.tenant, entity, filters.validated_data.get("through")))
        if report not in {"valuation", "kpis"}:
            operations = scoped
        if report == "operations":
            return Response(OperationSerializer(operations.order_by("pk"), many=True).data)
        if report == "carrier-resources":
            return Response(list(CarrierResource.objects.filter(
                tenant=request.tenant, entity_id=entity, entity__tenant=request.tenant,
            ).values("id", "kind", "code", "name", "active")))
        if report == "transit":
            rows = TransitShipment.objects.filter(operation__in=operations, remaining__gt=0)
            return Response(list(rows.values("id", "dispatch_id", "destination_id", "remaining")))
        if report == "quarantine":
            rows = QuarantineCase.objects.filter(operation__in=operations)
            return Response(list(rows.values("id", "grn_line_id", "receipt_id", "ownership", "remaining")))
        if report == "counts":
            rows = CountSession.objects.filter(operation__in=operations)
            return Response(list(rows.values("id", "batch_id", "location_id", "expected", "counted", "state", "variance_movement_id")))
        if report == "stock":
            rows = StockBalance.objects.for_tenant(request.tenant).with_recall_status().filter(batch__entity_id=entity)
            rows = restrict(rows, request.user, request.tenant, "location__warehouse_id")
            return Response(list(rows.values(
                "id", "batch_id", "location_id", "quantity", "held_quantity",
                expiry_date=F("batch__expiry_date"), product=F("batch__product_id"),
                warehouse=F("location__warehouse_id"), control=F("location__warehouse_control__kind"),
                available=Case(
                    When(Q(recalled=True) | Q(location__warehouse_control__isnull=False), then=Value(0)),
                    default=F("quantity") - F("held_quantity"), output_field=StockBalance._meta.get_field("quantity"),
                ),
            )))
        if report == "pending-pod":
            rows = DeliveryShipment.objects.filter(operation__in=operations, delivery_lines__isnull=True)
            return Response(list(rows.values("id", "dispatch_id", "packing_id")))
        if report == "delivery":
            rows = DeliveryLine.objects.filter(shipment__operation__in=operations)
            return Response(list(rows.values(
                "id", "shipment_id", "allocation_id", "delivered", "refused", "returned",
                "proof_id", "proof__actor_id", "proof__created_at",
            )))
        if report == "valuation":
            cutoff = filters.validated_data.get("through")
            start = filters.validated_data.get("from")
            if start and cutoff and start > cutoff:
                raise serializers.ValidationError("The start date cannot follow the end date.")
            config = ValuationSettings.objects.filter(operation__in=operations).first()
            stock = StockMovement.objects.filter(tenant=request.tenant, entity_id=entity)
            values = ValuedMovement.objects.filter(operation__in=operations)
            openings = OpeningValue.objects.filter(operation__in=operations)
            if cutoff:
                stock = stock.filter(posted_at__date__lte=cutoff)
                values = values.filter(movement__posted_at__date__lte=cutoff)
                openings = openings.filter(journal__intent__date__lte=cutoff)
            applied = (values.aggregate(value=Sum("value_delta", default=0))["value"]
                       + openings.aggregate(value=Sum("opening_value", default=0))["value"])
            excluded = stock.exclude(pk__in=values.values("movement_id")).exclude(Exists(openings.filter(
                pool__product_id=OuterRef("batch__product_id"), through_movement__gte=OuterRef("pk"),
            )))
            gl = None
            gl_change = None
            period_change = None
            if start:
                period_change = (
                    values.filter(movement__posted_at__date__gte=start).aggregate(value=Sum("value_delta", default=0))["value"]
                    + openings.filter(journal__intent__date__gte=start).aggregate(value=Sum("opening_value", default=0))["value"]
                )
            if config:
                lines = FinanceLine.objects.filter(
                    journal__tenant=request.tenant, journal__entity_id=entity, account_id=config.accounts["inventory"],
                )
                if cutoff:
                    lines = lines.filter(journal__intent__date__lte=cutoff)
                amounts = lines.aggregate(debit=Sum("debit", default=0), credit=Sum("credit", default=0))
                gl = amounts["debit"] - amounts["credit"]
                if start:
                    amounts = lines.filter(journal__intent__date__gte=start).aggregate(
                        debit=Sum("debit", default=0), credit=Sum("credit", default=0)
                    )
                    gl_change = amounts["debit"] - amounts["credit"]
            return Response({
                "subledger": str(applied), "gl_inventory": str(gl) if gl is not None else None,
                "difference": str(applied - gl) if gl is not None else None,
                "period_subledger_change": str(period_change) if period_change is not None else None,
                "period_gl_change": str(gl_change) if gl_change is not None else None,
                "unvalued_movements": list(excluded.order_by("pk").values_list("pk", flat=True)),
                "current_cost_pools": list(CostPool.objects.filter(entity_id=entity, entity__tenant=request.tenant)
                                           .values("product_id", "quantity", "value")) if not cutoff else None,
            })
        start = filters.validated_data.get("from", date.min)
        through = filters.validated_data.get("through", timezone.localdate())
        if start > through:
            raise serializers.ValidationError("The start date cannot follow the end date.")
        return Response(operational_report(
            request.tenant, entity, report, operations.filter(created_at__date__range=(start, through)),
            start, through, filters.validated_data["days"], filters.validated_data["threshold"],
            user=request.user,
        ))


urlpatterns = [
    path("operations/<slug:kind>/", OperationView.as_view(), name="warehouse-operation"),
    path("reports/<slug:report>/", ReportView.as_view(), name="warehouse-report"),
    path("print/<slug:document>/<int:pk>/", PrintView.as_view(), name="warehouse-print"),
]
