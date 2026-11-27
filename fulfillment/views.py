from django.db.models import Prefetch
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response
from rest_framework.views import APIView
from warehouse.scope import restrict

from .models import Dispatch, DispatchAllocation, Pick, PickLine
from .serializers import (
    DispatchInputSerializer, DispatchSerializer, FulfillmentLineSerializer,
    PickInputSerializer, PickPreviewSerializer, PickSerializer,
)
from .services import create_pick, order_lines, post_dispatch, require, require_order_access, scoped_orders


class ReadView(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    lookup_value_regex = r"[0-9]+"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        permission = {"create": "pick", "post_pick": "dispatch"}.get(self.action, "read")
        require(request.user, request.tenant, permission)

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if tenant is None:
            return self.queryset.none()
        return restrict(self.queryset.filter(tenant=tenant), self.request.user, tenant, self.warehouse_path).order_by("pk")


class PickView(ReadView):
    warehouse_path = "warehouse_id"
    queryset = Pick.objects.select_related("dispatch").prefetch_related(
        Prefetch("lines", queryset=PickLine.objects.select_related("order_line"))
    )
    serializer_class = PickSerializer

    @extend_schema(request=PickInputSerializer, responses={200: PickPreviewSerializer, 201: PickPreviewSerializer})
    def create(self, request, *args, **kwargs):
        serializer = PickInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pick, created = create_pick(request.user, request.tenant, **serializer.validated_data)
        code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return Response(PickPreviewSerializer(pick).data, status=code)

    @extend_schema(request=DispatchInputSerializer, responses={200: DispatchSerializer, 201: DispatchSerializer})
    @action(detail=True, methods=["post"], url_path="dispatch", url_name="dispatch")
    def post_pick(self, request, pk=None, **kwargs):
        serializer = DispatchInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result, created = post_dispatch(request.user, request.tenant, pk, **serializer.validated_data)
        code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return Response(DispatchSerializer(result).data, status=code)


class DispatchView(ReadView):
    warehouse_path = "pick__warehouse_id"
    queryset = Dispatch.objects.select_related("pick").prefetch_related(
        Prefetch("allocations", queryset=DispatchAllocation.objects.select_related("order_line", "movement"))
    )
    serializer_class = DispatchSerializer


class OrderFulfillmentView(APIView):
    @extend_schema(responses=FulfillmentLineSerializer(many=True))
    def get(self, request, order_id):
        require(request.user, request.tenant, "read")
        order = get_object_or_404(scoped_orders(request.tenant), pk=order_id)
        require_order_access(request.user, request.tenant, order)
        return Response(FulfillmentLineSerializer(order_lines(order), many=True).data)
