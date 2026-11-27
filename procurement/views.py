from django.db.models import Prefetch
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from warehouse.scope import restrict

from .models import GoodsReceipt, GoodsReceiptLine, PurchaseOrder
from .serializers import (
    GoodsReceiptSerializer,
    InputSerializer,
    InspectionSerializer,
    OrderInputSerializer,
    OrderLinesSerializer,
    PurchaseOrderSerializer,
    ReceiptInputSerializer,
    ReferenceSerializer,
)
from .services import (
    approve_order, cancel_order, create_order, inspect_goods, post_goods, receive_goods,
    replace_order_lines, require,
)


def validate(serializer_class, request):
    serializer = serializer_class(data=request.data)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


def creation_response(record, created):
    code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return Response(ReferenceSerializer(record).data, status=code)


class ProcurementView(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    lookup_value_regex = r"[0-9]+"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if self.action in {"list", "retrieve"}:
            require(request.user, request.tenant, "read")

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if tenant is None:
            return self.queryset.none()
        return restrict(self.queryset.filter(tenant=tenant), self.request.user, tenant, self.warehouse_path).order_by("pk")


class PurchaseOrderView(ProcurementView):
    warehouse_path = "warehouse_id"
    queryset = PurchaseOrder.objects.prefetch_related("lines")
    serializer_class = PurchaseOrderSerializer

    @extend_schema(request=OrderInputSerializer, responses={200: ReferenceSerializer, 201: ReferenceSerializer})
    def create(self, request, *args, **kwargs):
        require(request.user, request.tenant, "draft")
        return creation_response(*create_order(
            request.user, request.tenant, **validate(OrderInputSerializer, request)
        ))

    @extend_schema(request=OrderLinesSerializer, responses=PurchaseOrderSerializer)
    @action(detail=True, methods=["put"])
    def lines(self, request, pk=None, **kwargs):
        require(request.user, request.tenant, "draft")
        order = replace_order_lines(
            request.user, request.tenant, pk, **validate(OrderLinesSerializer, request)
        )
        return Response(self.get_serializer(order).data)

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None, **kwargs):
        validate(InputSerializer, request)
        return Response(self.get_serializer(approve_order(request.user, request.tenant, pk)).data)

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None, **kwargs):
        validate(InputSerializer, request)
        return Response(self.get_serializer(cancel_order(request.user, request.tenant, pk)).data)


class GoodsReceiptView(ProcurementView):
    warehouse_path = "order__warehouse_id"
    queryset = GoodsReceipt.objects.prefetch_related(
        Prefetch("lines", queryset=GoodsReceiptLine.objects.select_related("order_line"))
    )
    serializer_class = GoodsReceiptSerializer

    @extend_schema(request=ReceiptInputSerializer, responses={200: ReferenceSerializer, 201: ReferenceSerializer})
    def create(self, request, *args, **kwargs):
        require(request.user, request.tenant, "receive")
        return creation_response(*receive_goods(
            request.user, request.tenant, **validate(ReceiptInputSerializer, request)
        ))

    @extend_schema(request=InspectionSerializer, responses=ReferenceSerializer)
    @action(detail=True, methods=["post"])
    def inspect(self, request, pk=None, **kwargs):
        require(request.user, request.tenant, "inspect")
        receipt = inspect_goods(
            request.user, request.tenant, pk, **validate(InspectionSerializer, request)
        )
        return Response(ReferenceSerializer(receipt).data)

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def post(self, request, pk=None, **kwargs):
        validate(InputSerializer, request)
        receipt = post_goods(request.user, request.tenant, pk)
        return Response(self.get_serializer(receipt).data)
