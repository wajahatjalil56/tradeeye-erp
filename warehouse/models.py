from django.conf import settings
from django.db import models
from django.db.models import F, Q


class ControlBin(models.Model):
    class Kind(models.TextChoices):
        QUARANTINE = "quarantine", "Quarantine"
        TRANSIT = "transit", "In transit"

    location = models.OneToOneField("masterdata.Location", on_delete=models.PROTECT, related_name="warehouse_control")
    kind = models.CharField(max_length=10, choices=Kind.choices)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(kind__in=["quarantine", "transit"]), name="wh_control_bin_kind")]


class ReceivingPolicy(models.Model):
    operation = models.OneToOneField("Operation", on_delete=models.PROTECT)
    warehouse = models.OneToOneField("masterdata.Warehouse", on_delete=models.PROTECT, related_name="receiving_policy")


class Operation(models.Model):
    tenant = models.ForeignKey("identity.Tenant", on_delete=models.PROTECT)
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)
    reference = models.UUIDField()
    kind = models.CharField(max_length=32)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    payload = models.JSONField()
    result = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    warehouses = models.ManyToManyField("masterdata.Warehouse", blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "reference"], name="wh_operation_ref")]


class QuarantineCase(models.Model):
    class Ownership(models.TextChoices):
        SUPPLIER = "supplier", "Supplier"
        COMPANY = "company", "Company"

    operation = models.OneToOneField(Operation, on_delete=models.PROTECT)
    grn_line = models.ForeignKey("procurement.GoodsReceiptLine", on_delete=models.PROTECT)
    receipt = models.OneToOneField("inventory.StockMovement", on_delete=models.PROTECT)
    ownership = models.CharField(max_length=8, choices=Ownership.choices)
    remaining = models.DecimalField(max_digits=18, decimal_places=3)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(remaining__gte=0), name="wh_case_remaining")]


class TransitShipment(models.Model):
    operation = models.OneToOneField(Operation, on_delete=models.PROTECT)
    dispatch = models.OneToOneField("inventory.StockMovement", on_delete=models.PROTECT)
    destination = models.ForeignKey("masterdata.Location", on_delete=models.PROTECT)
    remaining = models.DecimalField(max_digits=18, decimal_places=3)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(remaining__gte=0), name="wh_transit_remaining")]


class CountSession(models.Model):
    class State(models.TextChoices):
        OPEN = "open", "Open"
        COUNTED = "counted", "Counted"
        APPROVED = "approved", "Approved"
        POSTED = "posted", "Posted"

    operation = models.OneToOneField(Operation, on_delete=models.PROTECT)
    batch = models.ForeignKey("inventory.Batch", on_delete=models.PROTECT)
    location = models.ForeignKey("masterdata.Location", on_delete=models.PROTECT)
    expected = models.DecimalField(max_digits=18, decimal_places=3)
    counted = models.DecimalField(max_digits=18, decimal_places=3, null=True)
    ledger_cursor = models.PositiveBigIntegerField()
    reason = models.CharField(max_length=250, blank=True)
    state = models.CharField(max_length=8, choices=State.choices, default=State.OPEN)
    counted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True)
    approval = models.OneToOneField(Operation, on_delete=models.PROTECT, null=True, related_name="+")
    variance_movement = models.OneToOneField("inventory.StockMovement", on_delete=models.PROTECT, null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(expected__gte=0, counted__gte=0) | Q(expected__gte=0, counted__isnull=True), name="wh_count_nonnegative"),
        ]


class AdjustmentPosting(models.Model):
    draft = models.OneToOneField(Operation, on_delete=models.PROTECT, related_name="+")
    operation = models.OneToOneField(Operation, on_delete=models.PROTECT)
    movement = models.OneToOneField("inventory.StockMovement", on_delete=models.PROTECT)


class Packing(models.Model):
    operation = models.OneToOneField(Operation, on_delete=models.PROTECT)
    pick = models.OneToOneField("fulfillment.Pick", on_delete=models.PROTECT)
    lines = models.JSONField()
    route = models.CharField(max_length=100, blank=True)
    trip = models.CharField(max_length=100, blank=True)
    driver_reference = models.CharField(max_length=100, blank=True)
    vehicle_reference = models.CharField(max_length=100, blank=True)
    promised_date = models.DateField(null=True, blank=True)
    driver = models.ForeignKey("CarrierResource", on_delete=models.PROTECT, null=True, related_name="+")
    vehicle = models.ForeignKey("CarrierResource", on_delete=models.PROTECT, null=True, related_name="+")


class DeliveryShipment(models.Model):
    operation = models.OneToOneField(Operation, on_delete=models.PROTECT)
    packing = models.OneToOneField(Packing, on_delete=models.PROTECT)
    dispatch = models.OneToOneField("fulfillment.Dispatch", on_delete=models.PROTECT)


class DeliveryLine(models.Model):
    shipment = models.ForeignKey(DeliveryShipment, related_name="delivery_lines", on_delete=models.PROTECT)
    allocation = models.OneToOneField("fulfillment.DispatchAllocation", on_delete=models.PROTECT)
    proof = models.ForeignKey(Operation, on_delete=models.PROTECT)
    delivered = models.DecimalField(max_digits=18, decimal_places=3)
    refused = models.DecimalField(max_digits=18, decimal_places=3)
    returned = models.DecimalField(max_digits=18, decimal_places=3, default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(delivered__gte=0, refused__gte=0, returned__gte=0, returned__lte=F("refused")),
                name="wh_delivery_quantities",
            ),
        ]


class ValuationSettings(models.Model):
    operation = models.OneToOneField(Operation, on_delete=models.PROTECT)
    entity = models.OneToOneField("identity.LegalEntity", on_delete=models.PROTECT)
    accounts = models.JSONField()
    price_tolerance = models.DecimalField(max_digits=18, decimal_places=4)


class CostPool(models.Model):
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)
    product = models.ForeignKey("masterdata.Product", on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=22, decimal_places=3, default=0)
    value = models.DecimalField(max_digits=22, decimal_places=2, default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["entity", "product"], name="wh_cost_pool_key"),
            models.CheckConstraint(condition=Q(quantity__gte=0, value__gte=0), name="wh_cost_pool_nonnegative"),
        ]


class ValuedMovement(models.Model):
    operation = models.OneToOneField(Operation, on_delete=models.PROTECT)
    movement = models.OneToOneField("inventory.StockMovement", on_delete=models.PROTECT, related_name="valuation")
    journal = models.OneToOneField("finance.Journal", on_delete=models.PROTECT, null=True)
    value_delta = models.DecimalField(max_digits=18, decimal_places=2)


class OpeningValue(models.Model):
    operation = models.OneToOneField(Operation, on_delete=models.PROTECT)
    draft = models.OneToOneField(Operation, on_delete=models.PROTECT, related_name="+")
    pool = models.OneToOneField(CostPool, on_delete=models.PROTECT, related_name="opening")
    through_movement = models.PositiveBigIntegerField()
    opening_quantity = models.DecimalField(max_digits=18, decimal_places=3)
    opening_value = models.DecimalField(max_digits=18, decimal_places=2)
    journal = models.OneToOneField("finance.Journal", on_delete=models.PROTECT)


class SupplierBill(models.Model):
    operation = models.OneToOneField(Operation, on_delete=models.PROTECT)
    supplier = models.ForeignKey("masterdata.Supplier", on_delete=models.PROTECT)
    number = models.CharField(max_length=100)
    invoice_date = models.DateField()
    journal = models.OneToOneField("finance.Journal", on_delete=models.PROTECT, null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["supplier", "number"], name="wh_supplier_bill_number")]


class SupplierBillLine(models.Model):
    bill = models.ForeignKey(SupplierBill, on_delete=models.PROTECT, related_name="lines")
    grn_line = models.ForeignKey("procurement.GoodsReceiptLine", on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=18, decimal_places=3)
    unit_price = models.DecimalField(max_digits=18, decimal_places=4)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["bill", "grn_line"], name="wh_supplier_bill_grn_line"),
            models.CheckConstraint(condition=Q(quantity__gt=0, unit_price__gt=0), name="wh_bill_positive"),
        ]


class SupplierPayment(models.Model):
    operation = models.OneToOneField(Operation, on_delete=models.PROTECT)
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)
    supplier = models.ForeignKey("masterdata.Supplier", on_delete=models.PROTECT)
    external_reference = models.CharField(max_length=100)
    payment_date = models.DateField()
    bank_account = models.ForeignKey("finance.Account", on_delete=models.PROTECT)
    treasury_approval = models.OneToOneField(Operation, on_delete=models.PROTECT, null=True, related_name="+")
    journal = models.OneToOneField("finance.Journal", on_delete=models.PROTECT, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["entity", "external_reference"], name="wh_ap_payment_ref"),
        ]


class PaymentAllocation(models.Model):
    payment = models.ForeignKey(SupplierPayment, on_delete=models.PROTECT, related_name="allocations")
    bill = models.ForeignKey(SupplierBill, on_delete=models.PROTECT, related_name="payment_allocations")
    amount = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["payment", "bill"], name="wh_ap_payment_bill"),
            models.CheckConstraint(condition=Q(amount__gt=0), name="wh_ap_payment_positive"),
        ]


class WarehouseScope(models.Model):
    membership = models.OneToOneField("identity.Membership", on_delete=models.CASCADE)
    warehouses = models.ManyToManyField("masterdata.Warehouse", blank=True)


class CarrierResource(models.Model):
    tenant = models.ForeignKey("identity.Tenant", on_delete=models.PROTECT)
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)
    kind = models.CharField(max_length=7, choices=(("driver", "Driver"), ("vehicle", "Vehicle")))
    code = models.CharField(max_length=64)
    name = models.CharField(max_length=150)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["entity", "kind", "code"], name="wh_carrier_code")]
