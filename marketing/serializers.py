from collections.abc import Mapping
from decimal import Decimal

from rest_framework import serializers

from finance.subledger_views import identifier, money

from .models import CustodyEvent, Record, Upload


class StrictInput(serializers.Serializer):
    def to_internal_value(self, data):
        if isinstance(data, Mapping):
            unknown = set(data) - self.fields.keys()
            if unknown:
                raise serializers.ValidationError({key: "Unknown field." for key in sorted(unknown)})
        return super().to_internal_value(data)


class MemberAccess(StrictInput):
    member = identifier()
    enabled = serializers.BooleanField()


class EntityMemberAccess(MemberAccess):
    entity = identifier()


class CampaignInput(StrictInput):
    entity = identifier()
    code = serializers.SlugField(max_length=64)
    title = serializers.CharField(max_length=200)
    start = serializers.DateField()
    end = serializers.DateField()
    budget = money(Decimal("0.00"))


class UploadInput(StrictInput):
    reference = serializers.UUIDField()
    purpose = serializers.ChoiceField(choices=Upload.Purpose.choices)
    sha256 = serializers.RegexField(r"\A[0-9a-fA-F]{64}\Z")
    file = serializers.FileField(max_length=180)


class RecordInput(StrictInput):
    key = serializers.UUIDField()
    kind = serializers.ChoiceField(choices=Record.Kind.choices)
    payload = serializers.JSONField()


class Terms(StrictInput):
    customer = identifier()
    terms = serializers.CharField(max_length=4000)


class Agreement(Terms):
    code = serializers.SlugField(max_length=64)
    revision = serializers.IntegerField(min_value=1, max_value=2**31 - 1)


class Scheme(StrictInput):
    code = serializers.SlugField(max_length=64)
    revision = serializers.IntegerField(min_value=1, max_value=2**31 - 1)
    product = identifier()
    discount_percent = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=Decimal("0.01"), max_value=100)
    start = serializers.DateField()
    end = serializers.DateField()
    distributor = serializers.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    outlet = serializers.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    minimum_quantity = serializers.IntegerField(min_value=1, max_value=1000000, default=1)


class StoreAudit(StrictInput):
    outlet = identifier()
    available = serializers.IntegerField(min_value=0, max_value=2**31 - 1)
    listed = serializers.IntegerField(min_value=1, max_value=2**31 - 1)
    brand_facings = serializers.IntegerField(min_value=0, max_value=2**31 - 1)
    total_facings = serializers.IntegerField(min_value=1, max_value=2**31 - 1)
    passed = serializers.IntegerField(min_value=0, max_value=2**31 - 1)
    checks = serializers.IntegerField(min_value=1, max_value=2**31 - 1)

    def validate(self, attrs):
        if any(attrs[first] > attrs[second] for first, second in (
            ("available", "listed"), ("brand_facings", "total_facings"), ("passed", "checks"),
        )):
            raise serializers.ValidationError("Audit numerators cannot exceed their totals.")
        return attrs


class Artwork(StrictInput):
    code = serializers.SlugField(max_length=64)
    revision = serializers.IntegerField(min_value=1, max_value=2**31 - 1)
    upload = identifier()
    notes = serializers.CharField(max_length=1000, required=False, allow_blank=True)


class Proof(StrictInput):
    parent = identifier()
    upload = identifier()


class PrintJob(StrictInput):
    parent = identifier()
    quantity = serializers.IntegerField(min_value=1, max_value=2**31 - 1)


class PrintMilestone(Proof):
    stage = serializers.ChoiceField(choices=("started", "completed"))


class POSRegistration(PrintJob):
    outlet = identifier()


class Baseline(StrictInput):
    profit = serializers.DecimalField(max_digits=18, decimal_places=2)
    method = serializers.CharField(max_length=500)


RECORD_INPUTS = {
    Record.Kind.ACCOUNT_PLAN: Terms, Record.Kind.AGREEMENT: Agreement, Record.Kind.SCHEME: Scheme,
    Record.Kind.STORE_AUDIT: StoreAudit, Record.Kind.ARTWORK: Artwork, Record.Kind.PROOF: Proof,
    Record.Kind.PRINT_JOB: PrintJob, Record.Kind.PRINT_MILESTONE: PrintMilestone,
    Record.Kind.POSM: POSRegistration, Record.Kind.BASELINE: Baseline,
}


class MappingInput(StrictInput):
    entity = identifier()
    distributor = identifier()
    revision = serializers.IntegerField(min_value=1, max_value=2**31 - 1)
    expense = identifier()
    party = identifier()


class ClaimInput(StrictInput):
    reference = serializers.UUIDField()
    distributor = identifier()
    document = serializers.CharField(max_length=80)
    amount = money()
    period = identifier()
    day = serializers.DateField()
    due = serializers.DateField()
    evidence = identifier()


class ReasonInput(StrictInput):
    reason = serializers.CharField(max_length=500)


class AssetInput(StrictInput):
    registration = identifier()
    tag = serializers.SlugField(max_length=64)


class CustodyInput(StrictInput):
    reference = serializers.UUIDField()
    kind = serializers.ChoiceField(choices=CustodyEvent.Kind.choices)
    outlet = identifier()
    evidence = identifier()
    condition = serializers.CharField(max_length=200)


class AgeingInput(StrictInput):
    day = serializers.DateField(required=False)
