from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q


QUANTITY_DIGITS = 18
QUANTITY_PLACES = 3
MIN_QUANTITY = Decimal("0.001")
MAX_QUANTITY = Decimal("999999999999999.999")


class WarehouseAssignment(models.Model):
    warehouse = models.OneToOneField(
        "masterdata.Warehouse", on_delete=models.PROTECT, related_name="inventory_assignment"
    )
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)


class Batch(models.Model):
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)
    product = models.ForeignKey("masterdata.Product", on_delete=models.PROTECT)
    code = models.CharField(max_length=64)
    expiry_date = models.DateField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["entity", "product", "code"], name="inv_batch_code"),
        ]


class StockMovement(models.Model):
    class Kind(models.TextChoices):
        RECEIPT = "receipt", "Receipt"
        ISSUE = "issue", "Issue"
        TRANSFER = "transfer", "Transfer"

    tenant = models.ForeignKey("identity.Tenant", on_delete=models.PROTECT)
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)
    reference = models.UUIDField()
    kind = models.CharField(max_length=8, choices=Kind.choices)
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT)
    source = models.ForeignKey(
        "masterdata.Location", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    destination = models.ForeignKey(
        "masterdata.Location", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    quantity = models.DecimalField(
        max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES,
        validators=[MinValueValidator(MIN_QUANTITY)],
    )
    posted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    posted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "reference"], name="inv_movement_ref"),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="inv_movement_positive"),
            models.CheckConstraint(
                condition=(
                    Q(kind="receipt", source__isnull=True, destination__isnull=False)
                    | Q(kind="issue", source__isnull=False, destination__isnull=True)
                    | (
                        Q(kind="transfer", source__isnull=False, destination__isnull=False)
                        & ~Q(source=F("destination"))
                    )
                ),
                name="inv_movement_locations",
            ),
        ]


class StockBalance(models.Model):
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT)
    location = models.ForeignKey("masterdata.Location", on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["batch", "location"], name="inv_balance_key"),
            models.CheckConstraint(condition=Q(quantity__gte=0), name="inv_balance_nonnegative"),
        ]


class LedgerEntry(models.Model):
    movement = models.ForeignKey(StockMovement, on_delete=models.PROTECT, related_name="entries")
    location = models.ForeignKey("masterdata.Location", on_delete=models.PROTECT)
    delta = models.DecimalField(max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES)
    balance_after = models.DecimalField(max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(fields=["movement", "location"], name="inv_ledger_location"),
            models.CheckConstraint(condition=Q(delta__lt=0) | Q(delta__gt=0), name="inv_ledger_delta"),
            models.CheckConstraint(condition=Q(balance_after__gte=0), name="inv_ledger_nonnegative"),
        ]
