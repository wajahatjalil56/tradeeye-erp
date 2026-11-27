from collections.abc import Mapping
from decimal import Decimal

from rest_framework import serializers

from inventory.models import MIN_QUANTITY, QUANTITY_DIGITS, QUANTITY_PLACES

from .models import Dispatch, DispatchAllocation, Pick, PickLine
from .services import outstanding


def identifier(**kwargs):
    return serializers.IntegerField(min_value=1, max_value=2**63 - 1, **kwargs)


def quantity(**kwargs):
    return serializers.DecimalField(max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES, **kwargs)


class InputSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if isinstance(data, Mapping) and (unknown := sorted(set(data) - set(self.fields))):
            raise serializers.ValidationError({key: "Unexpected field." for key in unknown})
        return super().to_internal_value(data)


class ProductQuantitySerializer(InputSerializer):
    product = identifier()
    quantity = quantity(min_value=MIN_QUANTITY)


class DispatchInputSerializer(InputSerializer):
    reference = serializers.UUIDField()
    lines = ProductQuantitySerializer(many=True, required=False, min_length=1, max_length=100)

    def validate_lines(self, lines):
        if len({line["product"] for line in lines}) != len(lines):
            raise serializers.ValidationError("Each product may appear only once.")
        return lines


class PickInputSerializer(DispatchInputSerializer):
    order = identifier()
    warehouse = identifier()
    location = identifier(required=False, allow_null=True)


class PlannedAllocationSerializer(serializers.Serializer):
    batch = serializers.IntegerField()
    location = serializers.IntegerField()
    expiry_date = serializers.DateField(allow_null=True)
    quantity = quantity()


class PickLineSerializer(serializers.ModelSerializer):
    product = serializers.IntegerField(source="order_line.product_id")
    planned = PlannedAllocationSerializer(many=True)
    shortfall = serializers.SerializerMethodField()

    def get_shortfall(self, line) -> str:
        allocated = sum(Decimal(row["quantity"]) for row in line.planned)
        return format(line.requested_quantity - allocated, ".3f")

    class Meta:
        model = PickLine
        fields = ["order_line", "product", "requested_quantity", "planned", "shortfall"]


class PickPreviewSerializer(serializers.ModelSerializer):
    lines = PickLineSerializer(many=True)

    class Meta:
        model = Pick
        fields = ["id", "reference", "order", "warehouse", "location", "lines", "created_at"]


class PickSerializer(PickPreviewSerializer):
    status = serializers.CharField()

    class Meta(PickPreviewSerializer.Meta):
        fields = [*PickPreviewSerializer.Meta.fields, "status"]


class PostedAllocationSerializer(serializers.ModelSerializer):
    product = serializers.IntegerField(source="order_line.product_id")
    batch = serializers.IntegerField(source="movement.batch_id")
    location = serializers.IntegerField(source="movement.source_id")
    quantity = quantity(source="movement.quantity")

    class Meta:
        model = DispatchAllocation
        fields = ["order_line", "product", "batch", "location", "quantity", "movement"]


class DispatchSerializer(serializers.ModelSerializer):
    order = serializers.IntegerField(source="pick.order_id")
    allocations = PostedAllocationSerializer(many=True)

    class Meta:
        model = Dispatch
        fields = ["id", "reference", "pick", "order", "posted_by", "posted_at", "allocations"]


class FulfillmentLineSerializer(serializers.Serializer):
    order_line = serializers.IntegerField(source="pk")
    product = serializers.IntegerField(source="product_id")
    ordered_quantity = quantity(source="quantity")
    fulfilled_quantity = quantity()
    outstanding_quantity = serializers.SerializerMethodField()

    def get_outstanding_quantity(self, line) -> str:
        return format(outstanding(line), ".3f")
