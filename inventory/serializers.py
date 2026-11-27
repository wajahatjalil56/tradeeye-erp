from django.db import transaction
from rest_framework import serializers

from identity.models import LegalEntity
from masterdata.models import Location, Product, Warehouse

from .models import (
    MIN_QUANTITY,
    QUANTITY_DIGITS,
    QUANTITY_PLACES,
    Batch,
    LedgerEntry,
    StockBalance,
    StockHold,
    StockMovement,
    StockRelease,
    WarehouseAssignment,
)


class TenantReferencesSerializer(serializers.ModelSerializer):
    def get_fields(self):
        fields = super().get_fields()
        tenant = getattr(self.context.get("request"), "tenant", None)
        for field in fields.values():
            if isinstance(field, serializers.PrimaryKeyRelatedField) and field.queryset is not None:
                field.queryset = field.queryset.filter(tenant=tenant) if tenant else field.queryset.none()
        return fields


class WarehouseAssignmentSerializer(TenantReferencesSerializer):
    warehouse = serializers.PrimaryKeyRelatedField(
        queryset=Warehouse.objects.filter(active=True, is_active=True, deleted_at__isnull=True)
    )
    entity = serializers.PrimaryKeyRelatedField(queryset=LegalEntity.objects.all())

    class Meta:
        model = WarehouseAssignment
        fields = ["id", "warehouse", "entity"]


class LocationSerializer(TenantReferencesSerializer):
    warehouse = serializers.PrimaryKeyRelatedField(
        queryset=Warehouse.objects.filter(active=True, is_active=True, deleted_at__isnull=True)
    )
    entity = serializers.IntegerField(source="warehouse.inventory_assignment.entity_id", read_only=True)

    class Meta:
        model = Location
        fields = ["id", "warehouse", "entity", "code", "name", "is_active"]
        read_only_fields = ["is_active"]

    @transaction.atomic
    def create(self, validated_data):
        tenant = self.context["request"].tenant
        warehouse = validated_data["warehouse"]
        assignment = WarehouseAssignment.objects.select_for_update().filter(
            warehouse=warehouse, entity__tenant=tenant
        ).first()
        if assignment is None:
            raise serializers.ValidationError({"warehouse": "Assign this warehouse to a legal entity first."})
        if Location.objects.filter(warehouse=warehouse, code=validated_data["code"]).exists():
            raise serializers.ValidationError({"code": "This location code already exists in the warehouse."})
        return super().create({"tenant": tenant, **validated_data})


class BatchSerializer(TenantReferencesSerializer):
    entity = serializers.PrimaryKeyRelatedField(queryset=LegalEntity.objects.all())
    product = serializers.PrimaryKeyRelatedField(
        queryset=Product.objects.filter(active=True, is_active=True, deleted_at__isnull=True)
    )

    class Meta:
        model = Batch
        fields = ["id", "entity", "product", "code", "expiry_date"]
        validators = []


class MovementInputSerializer(serializers.Serializer):
    reference = serializers.UUIDField()
    kind = serializers.ChoiceField(choices=StockMovement.Kind.choices)
    entity = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    batch = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    quantity = serializers.DecimalField(
        max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES, min_value=MIN_QUANTITY
    )
    source = serializers.IntegerField(min_value=1, max_value=2**63 - 1, required=False, allow_null=True)
    destination = serializers.IntegerField(min_value=1, max_value=2**63 - 1, required=False, allow_null=True)

    def validate(self, attrs):
        expected = {
            StockMovement.Kind.RECEIPT: {"destination"},
            StockMovement.Kind.ISSUE: {"source"},
            StockMovement.Kind.TRANSFER: {"source", "destination"},
        }
        supplied = {key for key in ("source", "destination") if attrs.get(key) is not None}
        if supplied != expected[attrs["kind"]]:
            raise serializers.ValidationError("Supply a destination for a receipt, a source for an issue, or both for a transfer.")
        if attrs["kind"] == StockMovement.Kind.TRANSFER and attrs["source"] == attrs["destination"]:
            raise serializers.ValidationError({"destination": "Source and destination must be different."})
        return attrs


class LedgerEntrySerializer(serializers.ModelSerializer):
    warehouse = serializers.IntegerField(source="location.warehouse_id")

    class Meta:
        model = LedgerEntry
        fields = ["id", "location", "warehouse", "delta", "balance_after"]
        read_only_fields = fields


class MovementSerializer(serializers.ModelSerializer):
    product = serializers.IntegerField(source="batch.product_id")
    entries = LedgerEntrySerializer(many=True, read_only=True)

    class Meta:
        model = StockMovement
        fields = [
            "id", "reference", "kind", "entity", "product", "batch", "quantity",
            "source", "destination", "posted_by", "posted_at", "entries",
        ]
        read_only_fields = fields


class LocationBalanceSerializer(serializers.ModelSerializer):
    entity = serializers.IntegerField(source="batch.entity_id")
    product = serializers.IntegerField(source="batch.product_id")
    warehouse = serializers.IntegerField(source="location.warehouse_id")

    class Meta:
        model = StockBalance
        fields = ["entity", "product", "batch", "warehouse", "location", "quantity"]
        read_only_fields = fields


class WarehouseBalanceSerializer(serializers.Serializer):
    entity = serializers.IntegerField()
    product = serializers.IntegerField()
    batch = serializers.IntegerField()
    warehouse = serializers.IntegerField()
    quantity = serializers.DecimalField(max_digits=None, decimal_places=QUANTITY_PLACES)


class ReleaseInputSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=250)


class HoldInputSerializer(ReleaseInputSerializer):
    reference = serializers.UUIDField()
    entity = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    warehouse = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    location = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    batch = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    quantity = serializers.DecimalField(
        max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES, min_value=MIN_QUANTITY
    )


class ReleaseSerializer(serializers.ModelSerializer):
    class Meta:
        model = StockRelease
        fields = ["id", "hold", "reason", "released_by", "released_at"]
        read_only_fields = fields


class HoldCreatedSerializer(serializers.ModelSerializer):
    entity = serializers.IntegerField(source="balance.batch.entity_id")
    product = serializers.IntegerField(source="balance.batch.product_id")
    warehouse = serializers.IntegerField(source="balance.location.warehouse_id")
    location = serializers.IntegerField(source="balance.location_id")
    batch = serializers.IntegerField(source="balance.batch_id")

    class Meta:
        model = StockHold
        fields = [
            "id", "reference", "entity", "product", "warehouse", "location", "batch",
            "quantity", "reason", "held_by", "held_at",
        ]
        read_only_fields = fields


class HoldSerializer(HoldCreatedSerializer):
    release = ReleaseSerializer(read_only=True, allow_null=True)

    class Meta(HoldCreatedSerializer.Meta):
        fields = [*HoldCreatedSerializer.Meta.fields, "release"]
        read_only_fields = fields


class LocationAvailabilitySerializer(LocationBalanceSerializer):
    on_hand_quantity = serializers.DecimalField(
        source="quantity", max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES
    )
    available_quantity = serializers.DecimalField(
        source="dispatchable_quantity", max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES
    )

    class Meta(LocationBalanceSerializer.Meta):
        fields = [
            "entity", "product", "batch", "warehouse", "location",
            "on_hand_quantity", "held_quantity", "available_quantity",
        ]
        read_only_fields = fields


class WarehouseAvailabilitySerializer(serializers.Serializer):
    entity = serializers.IntegerField()
    product = serializers.IntegerField()
    batch = serializers.IntegerField()
    warehouse = serializers.IntegerField()
    on_hand_quantity = serializers.DecimalField(max_digits=None, decimal_places=QUANTITY_PLACES)
    held_quantity = serializers.DecimalField(max_digits=None, decimal_places=QUANTITY_PLACES)
    available_quantity = serializers.DecimalField(max_digits=None, decimal_places=QUANTITY_PLACES)
