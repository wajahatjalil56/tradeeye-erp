from django.db import IntegrityError
from django.db.models import F, Prefetch, Sum
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from masterdata.models import Location

from .models import Batch, LedgerEntry, StockBalance, StockMovement, WarehouseAssignment
from .serializers import (
    BatchSerializer,
    LocationBalanceSerializer,
    LocationSerializer,
    MovementInputSerializer,
    MovementSerializer,
    WarehouseAssignmentSerializer,
    WarehouseBalanceSerializer,
)
from .services import post_movement, require


class InventoryView(viewsets.GenericViewSet):
    create_permission = "configure"
    tenant_scope = "tenant"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        require(request.user, request.tenant, self.create_permission if self.action == "create" else "read")

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if tenant is None:
            return self.queryset.none()
        return self.queryset.filter(**{self.tenant_scope: tenant}).order_by("pk")


class RecordsView(mixins.CreateModelMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, InventoryView):
    def perform_create(self, serializer):
        try:
            serializer.save()
        except IntegrityError as exc:
            raise ValidationError("Record already exists or violates an inventory constraint.") from exc


class WarehouseView(RecordsView):
    queryset = WarehouseAssignment.objects.all()
    serializer_class = WarehouseAssignmentSerializer
    tenant_scope = "entity__tenant"

    def get_queryset(self):
        return super().get_queryset().filter(warehouse__tenant=F("entity__tenant"))


class LocationView(RecordsView):
    queryset = Location.objects.select_related("warehouse__inventory_assignment")
    serializer_class = LocationSerializer

    def get_queryset(self):
        return super().get_queryset().filter(
            warehouse__tenant=F("tenant"), warehouse__inventory_assignment__entity__tenant=F("tenant")
        )


class BatchView(RecordsView):
    queryset = Batch.objects.all()
    serializer_class = BatchSerializer
    tenant_scope = "entity__tenant"

    def get_queryset(self):
        return super().get_queryset().filter(product__tenant=F("entity__tenant"))


class MovementView(RecordsView):
    queryset = StockMovement.objects.select_related("batch").prefetch_related(
        Prefetch("entries", queryset=LedgerEntry.objects.select_related("location"))
    )
    serializer_class = MovementSerializer
    create_permission = "post"

    @extend_schema(request=MovementInputSerializer, responses={200: MovementSerializer, 201: MovementSerializer})
    def create(self, request, *args, **kwargs):
        serializer = MovementInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        movement, created = post_movement(request.user, request.tenant, **serializer.validated_data)
        return Response(
            self.get_serializer(movement).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class LocationBalanceView(mixins.ListModelMixin, InventoryView):
    queryset = StockBalance.objects.select_related("batch", "location")
    serializer_class = LocationBalanceSerializer
    tenant_scope = "batch__entity__tenant"

    def get_queryset(self):
        return super().get_queryset().filter(
            batch__product__tenant=F("batch__entity__tenant"),
            location__tenant=F("batch__entity__tenant"),
            location__warehouse__tenant=F("batch__entity__tenant"),
            location__warehouse__inventory_assignment__entity=F("batch__entity"),
        )


class WarehouseBalanceView(LocationBalanceView):
    serializer_class = WarehouseBalanceSerializer

    def get_queryset(self):
        return (
            super().get_queryset()
            .values(
                "batch", entity=F("batch__entity_id"), product=F("batch__product_id"),
                warehouse=F("location__warehouse_id"),
            )
            .annotate(quantity=Sum("quantity"))
            .order_by("entity", "warehouse", "product", "batch")
        )
