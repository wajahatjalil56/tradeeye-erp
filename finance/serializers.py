from rest_framework import serializers

from .models import Account, Intent, Journal, Period


class ScopedSerializer(serializers.ModelSerializer):
    def get_fields(self):
        fields = super().get_fields()
        tenant = getattr(self.context.get("request"), "tenant", None)
        for field in fields.values():
            if isinstance(field, serializers.PrimaryKeyRelatedField) and field.queryset is not None:
                field.queryset = field.queryset.filter(tenant=tenant) if tenant else field.queryset.none()
        return fields


class AccountSerializer(ScopedSerializer):
    class Meta:
        model = Account
        fields = ["id", "entity", "code", "name", "kind"]
        validators = []


class PeriodSerializer(ScopedSerializer):
    class Meta:
        model = Period
        fields = ["id", "entity", "start", "end", "closed"]
        read_only_fields = ["closed"]

    def validate(self, attrs):
        if attrs["start"] > attrs["end"]:
            raise serializers.ValidationError("Invalid dates")
        return attrs


class EntrySerializer(serializers.Serializer):
    account = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    debit = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=0)
    credit = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=0)


def validate_entries(tenant, entity_id, rows):
    account_ids = {row["account"] for row in rows}
    if Account.objects.filter(tenant=tenant, entity_id=entity_id, pk__in=account_ids).count() != len(account_ids):
        raise serializers.ValidationError("Invalid account scope")
    for row in rows:
        if (row["debit"] > 0) == (row["credit"] > 0):
            raise serializers.ValidationError("Exactly one positive side required")
    if sum(row["debit"] for row in rows) != sum(row["credit"] for row in rows):
        raise serializers.ValidationError("Unbalanced journal")


class IntentSerializer(ScopedSerializer):
    lines = EntrySerializer(many=True, min_length=2, max_length=200)

    class Meta:
        model = Intent
        fields = ["id", "entity", "reference", "period", "date", "memo", "lines"]
        validators = []

    def validate(self, attrs):
        period, entity, date = attrs["period"], attrs["entity"], attrs["date"]
        if period.entity_id != entity.pk or period.closed or not period.start <= date <= period.end:
            raise serializers.ValidationError("Invalid period")

        rows = attrs["lines"]
        validate_entries(self.context["request"].tenant, entity.pk, rows)
        attrs["lines"] = [
            {"account": row["account"], "debit": str(row["debit"]), "credit": str(row["credit"])}
            for row in rows
        ]
        return attrs


class ReversalSerializer(serializers.Serializer):
    reference = serializers.UUIDField()
    date = serializers.DateField()
    period = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    reason = serializers.CharField(max_length=250)


class TrialBalanceQuerySerializer(serializers.Serializer):
    entity = serializers.IntegerField(min_value=1, max_value=2**63 - 1)


class TrialBalanceRowSerializer(serializers.Serializer):
    account = serializers.IntegerField(source="account_id")
    code = serializers.CharField(source="account__code")
    debit = serializers.CharField()
    credit = serializers.CharField()
    balance = serializers.CharField()


class PostedEntrySerializer(serializers.Serializer):
    account = serializers.IntegerField(source="account_id")
    debit = serializers.DecimalField(max_digits=18, decimal_places=2)
    credit = serializers.DecimalField(max_digits=18, decimal_places=2)


class JournalSerializer(serializers.ModelSerializer):
    entries = PostedEntrySerializer(many=True, read_only=True)

    class Meta:
        model = Journal
        fields = ["id", "entity", "intent", "checker", "posted_at", "entries"]
