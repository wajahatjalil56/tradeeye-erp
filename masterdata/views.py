from django.db import IntegrityError, transaction
from rest_framework import mixins, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.pagination import PageNumberPagination

from identity.models import AuditEvent
from identity.security import authorize
from warehouse.scope import allowed_warehouses, restrict

from . import models, serializers


class MasterPagination(PageNumberPagination):
    page_size = 50


class MasterView(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    viewsets.GenericViewSet,
):
    pagination_class = MasterPagination

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        tenant = getattr(request, "tenant", None)
        action = "create" if self.action == "create" else "read"
        if tenant is None or not authorize(request.user, tenant, self.resource, action):
            raise PermissionDenied()

    def get_queryset(self):
        tenant = getattr(self.request, "tenant", None)
        if tenant is None:
            return self.model.objects.none()
        return self.model.objects.filter(tenant=tenant).order_by("code", "pk")

    def perform_create(self, serializer):
        try:
            with transaction.atomic():
                obj = serializer.save(tenant=self.request.tenant)
                AuditEvent.objects.create(
                    tenant=self.request.tenant,
                    actor=self.request.user,
                    action=f"{self.resource}.create",
                    target=str(obj.pk),
                    details={"code": obj.code},
                )
        except IntegrityError as exc:
            raise ValidationError("Record conflicts with an existing record or database constraint") from exc


class CategoryView(MasterView):
    model = models.Category
    serializer_class = serializers.CategorySerializer
    resource = "master.category"


class BrandView(MasterView):
    model = models.Brand
    serializer_class = serializers.BrandSerializer
    resource = "master.brand"


class UnitView(MasterView):
    model = models.Unit
    serializer_class = serializers.UnitSerializer
    resource = "master.unit"


class TerritoryView(MasterView):
    model = models.Territory
    serializer_class = serializers.TerritorySerializer
    resource = "master.territory"


class DistributorView(MasterView):
    model = models.Distributor
    serializer_class = serializers.DistributorSerializer
    resource = "master.distributor"


class CustomerView(MasterView):
    model = models.Customer
    serializer_class = serializers.CustomerSerializer
    resource = "master.customer"


class SupplierView(MasterView):
    model = models.Supplier
    serializer_class = serializers.SupplierSerializer
    resource = "master.supplier"


class WarehouseView(MasterView):
    model = models.Warehouse
    serializer_class = serializers.WarehouseSerializer
    resource = "master.warehouse"

    def get_queryset(self):
        rows = super().get_queryset()
        tenant = getattr(self.request, "tenant", None)
        return restrict(rows, self.request.user, tenant, "pk") if tenant else rows

    def perform_create(self, serializer):
        if allowed_warehouses(self.request.user, self.request.tenant) is not None:
            raise PermissionDenied("Warehouse-scoped memberships cannot create warehouse master records.")
        super().perform_create(serializer)


class ProductView(MasterView):
    model = models.Product
    serializer_class = serializers.ProductSerializer
    resource = "master.product"


class OutletView(MasterView):
    model = models.Outlet
    serializer_class = serializers.OutletSerializer
    resource = "master.outlet"


class PriceListView(MasterView):
    model = models.PriceList
    serializer_class = serializers.PriceListSerializer
    resource = "master.pricelist"


class PriceLineView(MasterView):
    model = models.PriceLine
    serializer_class = serializers.PriceLineSerializer
    resource = "master.priceline"
