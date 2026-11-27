from django.conf import settings
from django.db import models
from django.db.models import F, Q

from inventory.models import QUANTITY_DIGITS, QUANTITY_PLACES


class PurchaseOrder(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        APPROVED = "approved", "Approved"
        CLOSED = "closed", "Closed"
        CANCELLED = "cancelled", "Cancelled"

    tenant = models.ForeignKey("identity.Tenant", on_delete=models.PROTECT)
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)
    supplier = models.ForeignKey("masterdata.Supplier", on_delete=models.PROTECT)
    warehouse = models.ForeignKey("masterdata.Warehouse", on_delete=models.PROTECT)
    reference = models.UUIDField()
    request_hash = models.CharField(max_length=64, editable=False)
    status = models.CharField(max_length=9, choices=Status.choices, default=Status.DRAFT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "reference"], name="proc_order_ref"),
        ]


class PurchaseOrderLine(models.Model):
    order = models.ForeignKey(PurchaseOrder, related_name="lines", on_delete=models.PROTECT)
    product = models.ForeignKey("masterdata.Product", on_delete=models.PROTECT)
    ordered_quantity = models.DecimalField(max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES)
    unit_cost = models.DecimalField(max_digits=18, decimal_places=4, null=True, blank=True)
    input_uom = models.CharField(max_length=6, default="base")
    input_quantity = models.DecimalField(max_digits=18, decimal_places=3, null=True)
    units_per_carton_snapshot = models.PositiveIntegerField(default=1)

    @property
    def base_unit_cost(self):
        if self.unit_cost is None:
            return None
        return self.unit_cost / (self.units_per_carton_snapshot if self.input_uom == "carton" else 1)
    received_quantity = models.DecimalField(
        max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES, default=0
    )
    reserved_quantity = models.DecimalField(
        max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES, default=0
    )

    @property
    def outstanding_quantity(self):
        return self.ordered_quantity - self.received_quantity

    @property
    def available_to_receive(self):
        if self.order.status == PurchaseOrder.Status.CLOSED:
            return 0
        return self.outstanding_quantity - self.reserved_quantity

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(fields=["order", "product"], name="proc_order_product"),
            models.CheckConstraint(condition=Q(unit_cost__gt=0) | Q(unit_cost__isnull=True), name="proc_positive_cost"),
            models.CheckConstraint(
                condition=Q(ordered_quantity__gt=0, received_quantity__gte=0, reserved_quantity__gte=0)
                & Q(ordered_quantity__gte=F("received_quantity") + F("reserved_quantity")),
                name="proc_order_quantities",
            ),
        ]


class GoodsReceipt(models.Model):
    class Status(models.TextChoices):
        RECEIVED = "received", "Received"
        INSPECTED = "inspected", "Inspected"
        POSTED = "posted", "Posted"

    tenant = models.ForeignKey("identity.Tenant", on_delete=models.PROTECT)
    order = models.ForeignKey(PurchaseOrder, related_name="receipts", on_delete=models.PROTECT)
    location = models.ForeignKey("masterdata.Location", on_delete=models.PROTECT)
    reference = models.UUIDField()
    request_hash = models.CharField(max_length=64, editable=False)
    status = models.CharField(max_length=9, choices=Status.choices, default=Status.RECEIVED)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    posted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "reference"], name="proc_receipt_ref"),
        ]


class GoodsReceiptLine(models.Model):
    receipt = models.ForeignKey(GoodsReceipt, related_name="lines", on_delete=models.PROTECT)
    order_line = models.ForeignKey(PurchaseOrderLine, on_delete=models.PROTECT)
    lot_code = models.CharField(max_length=64)
    expiry_date = models.DateField(null=True, blank=True)
    received_quantity = models.DecimalField(max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES)
    input_uom = models.CharField(max_length=6, default="base")
    input_quantity = models.DecimalField(max_digits=18, decimal_places=3, null=True)
    accepted_quantity = models.DecimalField(
        max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES, null=True, blank=True
    )
    rejected_quantity = models.DecimalField(
        max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES, null=True, blank=True
    )
    stock_movement = models.OneToOneField(
        "inventory.StockMovement", on_delete=models.PROTECT, null=True, blank=True
    )

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["receipt", "order_line", "lot_code"], name="proc_receipt_line_lot"
            ),
            models.CheckConstraint(condition=Q(received_quantity__gt=0), name="proc_receipt_positive"),
            models.CheckConstraint(
                condition=Q(accepted_quantity__isnull=True, rejected_quantity__isnull=True)
                | Q(
                    accepted_quantity__isnull=False, rejected_quantity__isnull=False,
                    accepted_quantity__gte=0, rejected_quantity__gte=0,
                    received_quantity=F("accepted_quantity") + F("rejected_quantity"),
                ),
                name="proc_inspection_quantities",
            ),
        ]
