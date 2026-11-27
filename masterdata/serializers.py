from rest_framework import serializers

from .models import (
    Brand,
    Category,
    Customer,
    Distributor,
    Outlet,
    PriceLine,
    PriceList,
    Product,
    Supplier,
    Territory,
    Unit,
    Warehouse,
)


class TenantSerializer(serializers.ModelSerializer):
    class Meta:
        fields = ("id", "code", "name", "active", "created_at", "updated_at")
        read_only_fields = ("id", "created_at", "updated_at")
        validators = []

    @property
    def tenant(self):
        return getattr(self.context.get("request"), "tenant", None)

    def get_fields(self):
        fields = super().get_fields()
        tenant = self.tenant
        for field in fields.values():
            if isinstance(field, serializers.PrimaryKeyRelatedField) and field.queryset is not None:
                if tenant is None:
                    field.queryset = field.queryset.none()
                else:
                    field.queryset = field.queryset.filter(
                        tenant=tenant, active=True, is_active=True, deleted_at__isnull=True,
                    )
        return fields

    def current_value(self, attrs, field):
        if field in attrs:
            return attrs[field]
        return getattr(self.instance, field, None)

    def other_records(self):
        records = self.Meta.model.objects.filter(tenant=self.tenant)
        if self.instance is not None:
            return records.exclude(pk=self.instance.pk)
        return records

    def code_lookup(self, attrs):
        return {"code": self.current_value(attrs, "code")}

    def validate(self, attrs):
        tenant = self.tenant
        if tenant is None:
            raise serializers.ValidationError("Tenant context is required.")
        if self.instance is not None and self.instance.tenant_id != tenant.pk:
            raise serializers.ValidationError("Record belongs to another tenant.")
        if self.other_records().filter(**self.code_lookup(attrs)).exists():
            raise serializers.ValidationError({"code": "Already exists"})
        return attrs

    def create(self, validated_data):
        validated_data["tenant"] = self.tenant
        return super().create(validated_data)


class CategorySerializer(TenantSerializer):
    class Meta(TenantSerializer.Meta):
        model = Category


class BrandSerializer(TenantSerializer):
    class Meta(TenantSerializer.Meta):
        model = Brand


class UnitSerializer(TenantSerializer):
    class Meta(TenantSerializer.Meta):
        model = Unit


class TerritorySerializer(TenantSerializer):
    class Meta(TenantSerializer.Meta):
        model = Territory


class DistributorSerializer(TenantSerializer):
    class Meta(TenantSerializer.Meta):
        model = Distributor


class CustomerSerializer(TenantSerializer):
    class Meta(TenantSerializer.Meta):
        model = Customer


class SupplierSerializer(TenantSerializer):
    class Meta(TenantSerializer.Meta):
        model = Supplier


class WarehouseSerializer(TenantSerializer):
    class Meta(TenantSerializer.Meta):
        model = Warehouse


class ProductSerializer(TenantSerializer):
    class Meta(TenantSerializer.Meta):
        model = Product
        fields = TenantSerializer.Meta.fields + ("category", "brand", "unit", "barcode", "units_per_carton")

    def validate(self, attrs):
        attrs = super().validate(attrs)
        barcode = self.current_value(attrs, "barcode")
        if barcode and self.other_records().filter(barcode=barcode).exists():
            raise serializers.ValidationError({"barcode": "Already exists"})
        return attrs


class OutletSerializer(TenantSerializer):
    class Meta(TenantSerializer.Meta):
        model = Outlet
        fields = TenantSerializer.Meta.fields + ("customer", "distributor", "territory")


class PriceListSerializer(TenantSerializer):
    class Meta(TenantSerializer.Meta):
        model = PriceList
        fields = TenantSerializer.Meta.fields + ("version", "valid_from", "valid_to")

    def code_lookup(self, attrs):
        return {**super().code_lookup(attrs), "version": self.current_value(attrs, "version")}

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if self.current_value(attrs, "valid_to") < self.current_value(attrs, "valid_from"):
            raise serializers.ValidationError({"valid_to": "Must be on or after valid_from."})
        return attrs


class PriceLineSerializer(TenantSerializer):
    class Meta(TenantSerializer.Meta):
        model = PriceLine
        fields = TenantSerializer.Meta.fields + ("price_list", "product", "amount")

    def validate(self, attrs):
        attrs = super().validate(attrs)
        price_list = self.current_value(attrs, "price_list")
        product = self.current_value(attrs, "product")
        if self.other_records().filter(price_list=price_list, product=product).exists():
            raise serializers.ValidationError({"product": "Already exists in this price list"})
        return attrs
