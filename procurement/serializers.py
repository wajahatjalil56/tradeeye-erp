from collections.abc import Mapping

from rest_framework import serializers

from inventory.models import MIN_QUANTITY, QUANTITY_DIGITS, QUANTITY_PLACES

from .models import GoodsReceipt, GoodsReceiptLine, PurchaseOrder, PurchaseOrderLine


def identifier():
    return serializers.IntegerField(min_value=1, max_value=2**63 - 1)


def quantity(**kwargs):
    return serializers.DecimalField(max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES, **kwargs)


class InputSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if isinstance(data, Mapping) and (unknown := sorted(set(data) - set(self.fields))):
            raise serializers.ValidationError({key: "Unexpected field." for key in unknown})
        return super().to_internal_value(data)


class LinesInputSerializer(InputSerializer):
    def validate_lines(self, lines):
        keys = {tuple(line[field] for field in self.unique_line_fields) for line in lines}
        if len(keys) != len(lines):
            raise serializers.ValidationError("Duplicate lines are not allowed.")
        return lines


class OrderLineInputSerializer(InputSerializer):
    product = identifier()
    quantity = quantity(min_value=MIN_QUANTITY)
    uom = serializers.ChoiceField(choices=("base", "carton"), required=False)
    unit_cost = serializers.DecimalField(
        max_digits=18, decimal_places=4, min_value=MIN_QUANTITY, required=False, allow_null=True
    )


class OrderLinesSerializer(LinesInputSerializer):
    unique_line_fields = ("product",)
    lines = OrderLineInputSerializer(many=True, min_length=1, max_length=200)


class OrderInputSerializer(OrderLinesSerializer):
    reference = serializers.UUIDField()
    entity = identifier()
    supplier = identifier()
    warehouse = identifier()


class ReceiptLineInputSerializer(InputSerializer):
    order_line = identifier()
    lot_code = serializers.CharField(max_length=64)
    expiry_date = serializers.DateField(default=None, allow_null=True)
    received_quantity = quantity(min_value=MIN_QUANTITY)
    uom = serializers.ChoiceField(choices=("base", "carton"), required=False)


class ReceiptInputSerializer(LinesInputSerializer):
    unique_line_fields = ("order_line", "lot_code")
    reference = serializers.UUIDField()
    order = identifier()
    location = identifier()
    lines = ReceiptLineInputSerializer(many=True, min_length=1, max_length=200)


class InspectionLineSerializer(InputSerializer):
    line = identifier()
    accepted_quantity = quantity(min_value=0)
    rejected_quantity = quantity(min_value=0)


class InspectionSerializer(LinesInputSerializer):
    unique_line_fields = ("line",)
    lines = InspectionLineSerializer(many=True, min_length=1, max_length=200)


class ReferenceSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    reference = serializers.UUIDField(read_only=True)


class OrderLineSerializer(serializers.ModelSerializer):
    outstanding_quantity = quantity(read_only=True)
    available_to_receive = quantity(read_only=True)

    class Meta:
        model = PurchaseOrderLine
        fields = [
            "id", "product", "ordered_quantity", "received_quantity", "reserved_quantity",
            "outstanding_quantity", "available_to_receive", "unit_cost", "input_uom",
            "input_quantity", "units_per_carton_snapshot",
        ]
        read_only_fields = fields


class PurchaseOrderSerializer(serializers.ModelSerializer):
    lines = OrderLineSerializer(many=True, read_only=True)

    class Meta:
        model = PurchaseOrder
        fields = [
            "id", "reference", "entity", "supplier", "warehouse", "status", "created_by", "created_at", "lines",
        ]
        read_only_fields = fields


class ReceiptLineSerializer(serializers.ModelSerializer):
    product = serializers.IntegerField(source="order_line.product_id", read_only=True)

    class Meta:
        model = GoodsReceiptLine
        fields = [
            "id", "order_line", "product", "lot_code", "expiry_date", "received_quantity",
            "accepted_quantity", "rejected_quantity", "stock_movement", "input_uom", "input_quantity",
        ]
        read_only_fields = fields


class GoodsReceiptSerializer(serializers.ModelSerializer):
    lines = ReceiptLineSerializer(many=True, read_only=True)

    class Meta:
        model = GoodsReceipt
        fields = [
            "id", "reference", "order", "location", "status", "created_by", "created_at", "posted_at", "lines",
        ]
        read_only_fields = fields
