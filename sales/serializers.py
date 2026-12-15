from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from masterdata.models import PriceLine

from .models import Beat, Line, Order, Scheme, Visit


class ScopedSerializer(serializers.ModelSerializer):
    def get_fields(self):
        fields = super().get_fields()
        tenant = getattr(self.context.get("request"), "tenant", None)
        for field in fields.values():
            if not isinstance(field, serializers.PrimaryKeyRelatedField) or field.queryset is None:
                continue
            queryset = field.queryset
            if tenant is None:
                field.queryset = queryset.none()
                continue
            queryset = queryset.filter(tenant=tenant)
            if any(model_field.name == "active" for model_field in queryset.model._meta.fields):
                queryset = queryset.filter(active=True)
            field.queryset = queryset
        return fields


class SchemeSerializer(ScopedSerializer):
    class Meta:
        model = Scheme
        fields = ["id", "code", "version", "product", "percent", "valid_from", "valid_to"]
        validators = []

    def validate(self, attrs):
        percent = attrs.get("percent", getattr(self.instance, "percent", None))
        version = attrs.get("version", getattr(self.instance, "version", None))
        valid_from = attrs.get("valid_from", getattr(self.instance, "valid_from", None))
        valid_to = attrs.get("valid_to", getattr(self.instance, "valid_to", None))
        if not 0 <= percent <= 100 or version < 1 or valid_to < valid_from:
            raise serializers.ValidationError("Invalid scheme")
        return attrs


class BeatSerializer(ScopedSerializer):
    class Meta:
        model = Beat
        fields = ["id", "member", "outlet", "day"]
        validators = []


class VisitSerializer(ScopedSerializer):
    class Meta:
        model = Visit
        fields = ["id", "beat", "note", "created_at"]
        validators = []

    def validate_beat(self, beat):
        if (
            beat.member.user_id != self.context["request"].user.pk
            or not beat.member.active
            or beat.day != timezone.localdate()
        ):
            raise serializers.ValidationError("Visit must belong to your active beat today")
        return beat


class LineInput(serializers.Serializer):
    product = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1, max_value=1000000)
    scheme = serializers.IntegerField(min_value=1, required=False)


class LineOutput(serializers.ModelSerializer):
    product_name = serializers.CharField(source="product.name", read_only=True)

    class Meta:
        model = Line
        fields = ["product", "product_name", "quantity", "unit_price", "scheme", "discount", "total"]


class OrderOutput(serializers.ModelSerializer):
    lines = LineOutput(many=True, read_only=True)
    maker_username = serializers.CharField(source="maker.username", read_only=True)
    reviewer_username = serializers.CharField(
        source="reviewer.username", read_only=True, allow_null=True
    )

    class Meta:
        model = Order
        fields = [
            "id", "reference", "kind", "entity", "distributor", "outlet", "price_list",
            "maker", "maker_username", "reviewer", "reviewer_username",
            "status", "total", "lines", "created_at",
        ]


class OrderInput(ScopedSerializer):
    lines = LineInput(many=True, allow_empty=False, max_length=100)

    class Meta:
        model = Order
        fields = ["reference", "kind", "entity", "distributor", "outlet", "price_list", "lines"]
        validators = []

    def validate(self, attrs):
        outlet = attrs.get("outlet")
        if (attrs["kind"] == "secondary") != (outlet is not None):
            raise serializers.ValidationError("Secondary requires outlet; primary forbids outlet")
        if outlet and outlet.distributor_id != attrs["distributor"].pk:
            raise serializers.ValidationError("Outlet distributor mismatch")

        today = timezone.localdate()
        price_list = attrs["price_list"]
        if not price_list.valid_from <= today <= price_list.valid_to:
            raise serializers.ValidationError("Price list outside validity period")

        tenant = self.context["request"].tenant
        seen = set()
        priced = []
        for row in attrs["lines"]:
            product_id = row["product"]
            if product_id in seen:
                raise serializers.ValidationError("Duplicate SKU")
            seen.add(product_id)
            price = PriceLine.objects.filter(
                tenant=tenant,
                price_list=price_list,
                product_id=product_id,
                product__tenant=tenant,
                product__active=True,
                active=True,
            ).first()
            if price is None:
                raise serializers.ValidationError("No valid price for SKU")

            scheme = None
            if "scheme" in row:
                from marketing.pricing import eligible_offer

                scheme = Scheme.objects.select_related("marketing_offer__record__campaign").filter(
                    tenant=tenant,
                    pk=row["scheme"],
                    product_id=product_id,
                    valid_from__lte=today,
                    valid_to__gte=today,
                ).first()
                if scheme is None or not eligible_offer(
                    scheme, entity=attrs["entity"], distributor=attrs["distributor"], outlet=outlet,
                    quantity=row["quantity"], day=today,
                ):
                    raise serializers.ValidationError("Invalid or ineligible scheme for SKU")

            gross = price.amount * row["quantity"]
            discount = Decimal("0.00")
            if scheme is not None:
                discount = (gross * scheme.percent / 100).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
            priced.append({
                "product_id": product_id,
                "quantity": row["quantity"],
                "unit_price": price.amount,
                "scheme": scheme,
                "discount": discount,
                "total": gross - discount,
            })
        attrs["lines"] = priced
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        lines = validated_data.pop("lines")
        order = Order.objects.create(
            **validated_data, total=sum(line["total"] for line in lines)
        )
        Line.objects.bulk_create([
            Line(order=order, tenant=order.tenant, **line) for line in lines
        ])
        return order
