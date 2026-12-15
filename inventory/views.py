from django.db import IntegrityError
from django.db.models import Case, F, Prefetch, Q, Sum, Value, When
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from masterdata.models import Location
from warehouse.scope import allowed_warehouses, require_warehouses, restrict, restrict_movements

from .models import Batch, LedgerEntry, StockBalance, StockHold, StockMovement, WarehouseAssignment
from .serializers import (
    BatchSerializer,
    HoldCreatedSerializer,
    HoldInputSerializer,
    HoldSerializer,
    LocationAvailabilitySerializer,
    LocationBalanceSerializer,
    LocationSerializer,
    MovementInputSerializer,
    MovementSerializer,
    ReleaseInputSerializer,
    ReleaseSerializer,
    WarehouseAssignmentSerializer,
    WarehouseBalanceSerializer,
    WarehouseAvailabilitySerializer,
)
from .services import hold_stock, post_movement, release_stock, require


class InventoryView(viewsets.GenericViewSet):
    create_permission = "configure"
    tenant_scope = "tenant"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        permission = {"create": self.create_permission, "release": "release"}.get(self.action, "read")
        require(request.user, request.tenant, permission)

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
        return restrict(super().get_queryset().filter(warehouse__tenant=F("entity__tenant")),
                        self.request.user, self.request.tenant, "warehouse_id") if getattr(self.request, "tenant", None) else self.queryset.none()

    def perform_create(self, serializer):
        require_warehouses(self.request.user, self.request.tenant, serializer.validated_data["warehouse"].pk)
        super().perform_create(serializer)


class LocationView(RecordsView):
    queryset = Location.objects.select_related("warehouse__inventory_assignment")
    serializer_class = LocationSerializer

    def get_queryset(self):
        queryset = super().get_queryset().filter(
            warehouse__tenant=F("tenant"), warehouse__inventory_assignment__entity__tenant=F("tenant")
        )
        tenant = getattr(self.request, "tenant", None)
        return restrict(queryset, self.request.user, tenant, "warehouse_id") if tenant else queryset

    def perform_create(self, serializer):
        require_warehouses(self.request.user, self.request.tenant, serializer.validated_data["warehouse"].pk)
        super().perform_create(serializer)


class BatchView(RecordsView):
    queryset = Batch.objects.all()
    serializer_class = BatchSerializer
    tenant_scope = "entity__tenant"

    def get_queryset(self):
        rows = super().get_queryset().filter(product__tenant=F("entity__tenant"))
        tenant = getattr(self.request, "tenant", None)
        allowed = allowed_warehouses(self.request.user, tenant) if tenant else None
        if allowed is not None:
            rows = rows.filter(stockbalance__location__warehouse_id__in=allowed).distinct()
        return rows

    def perform_create(self, serializer):
        from masterdata.models import Warehouse
        from rest_framework.exceptions import PermissionDenied

        allowed = allowed_warehouses(self.request.user, self.request.tenant)
        if allowed is not None and not Warehouse.objects.filter(
            pk__in=allowed, inventory_assignment__entity=serializer.validated_data["entity"],
        ).exists():
            raise PermissionDenied("Warehouse access is required in this entity.")
        super().perform_create(serializer)


class MovementView(RecordsView):
    queryset = StockMovement.objects.select_related("batch").prefetch_related(
        Prefetch("entries", queryset=LedgerEntry.objects.select_related("location"))
    )
    serializer_class = MovementSerializer
    create_permission = "post"

    def get_queryset(self):
        rows = super().get_queryset()
        tenant = getattr(self.request, "tenant", None)
        return restrict_movements(rows, self.request.user, tenant) if tenant else rows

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
    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if tenant is None:
            return self.queryset.none()
        return restrict(self.queryset.for_tenant(tenant), self.request.user, tenant, "location__warehouse_id").order_by("pk")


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


class LocationAvailabilityView(LocationBalanceView):
    serializer_class = LocationAvailabilitySerializer

    def get_queryset(self):
        return super().get_queryset().with_recall_status().annotate(
            dispatchable_quantity=Case(
                When(Q(recalled=True) | Q(location__warehouse_control__isnull=False), then=Value(0)),
                default=F("quantity") - F("held_quantity"),
                output_field=StockBalance._meta.get_field("quantity"),
            )
        )


class WarehouseAvailabilityView(LocationAvailabilityView):
    serializer_class = WarehouseAvailabilitySerializer

    def get_queryset(self):
        return (
            super().get_queryset()
            .values(
                "batch", entity=F("batch__entity_id"), product=F("batch__product_id"),
                warehouse=F("location__warehouse_id"),
            )
            .annotate(
                on_hand_quantity=Sum("quantity"), held_quantity=Sum("held_quantity"),
                available_quantity=Sum("dispatchable_quantity"),
            )
            .order_by("entity", "warehouse", "product", "batch")
        )


class HoldView(RecordsView):
    lookup_value_regex = r"[0-9]+"
    queryset = StockHold.objects.select_related("balance__batch", "balance__location", "release")
    serializer_class = HoldSerializer
    create_permission = "hold"

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if tenant is None:
            return self.queryset.none()
        return restrict(self.queryset.filter(pk__in=StockHold.for_tenant(tenant)), self.request.user, tenant,
                        "balance__location__warehouse_id").order_by("pk")

    @extend_schema(request=HoldInputSerializer, responses={200: HoldCreatedSerializer, 201: HoldCreatedSerializer})
    def create(self, request, *args, **kwargs):
        serializer = HoldInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        hold, created = hold_stock(request.user, request.tenant, **serializer.validated_data)
        code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return Response(HoldCreatedSerializer(hold).data, status=code)

    @extend_schema(request=ReleaseInputSerializer, responses=ReleaseSerializer)
    @action(detail=True, methods=["post"])
    def release(self, request, pk=None, **kwargs):
        serializer = ReleaseInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        release = release_stock(request.user, request.tenant, pk, **serializer.validated_data)
        return Response(ReleaseSerializer(release).data)
