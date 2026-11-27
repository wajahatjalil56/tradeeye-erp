from django.conf import settings
from django.db import models
from django.db.models import Q

from inventory.models import QUANTITY_DIGITS, QUANTITY_PLACES


class Pick(models.Model):
    tenant = models.ForeignKey("identity.Tenant", on_delete=models.PROTECT)
    order = models.ForeignKey("sales.Order", on_delete=models.PROTECT)
    warehouse = models.ForeignKey("masterdata.Warehouse", on_delete=models.PROTECT)
    location = models.ForeignKey("masterdata.Location", on_delete=models.PROTECT, null=True, blank=True)
    reference = models.UUIDField()
    request_hash = models.CharField(max_length=64, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "reference"], name="fulfill_pick_ref"),
        ]

    @property
    def status(self):
        return "dispatched" if hasattr(self, "dispatch") else "draft"


class PickLine(models.Model):
    pick = models.ForeignKey(Pick, related_name="lines", on_delete=models.PROTECT)
    order_line = models.ForeignKey("sales.Line", on_delete=models.PROTECT)
    requested_quantity = models.DecimalField(max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES)
    planned = models.JSONField()

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(fields=["pick", "order_line"], name="fulfill_pick_line"),
            models.CheckConstraint(condition=Q(requested_quantity__gt=0), name="fulfill_pick_quantity"),
        ]


class Dispatch(models.Model):
    tenant = models.ForeignKey("identity.Tenant", on_delete=models.PROTECT)
    pick = models.OneToOneField(Pick, on_delete=models.PROTECT, related_name="dispatch")
    reference = models.UUIDField()
    request_hash = models.CharField(max_length=64, editable=False)
    posted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    posted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "reference"], name="fulfill_dispatch_ref"),
        ]


class DispatchAllocation(models.Model):
    dispatch = models.ForeignKey(Dispatch, related_name="allocations", on_delete=models.PROTECT)
    order_line = models.ForeignKey("sales.Line", related_name="dispatch_allocations", on_delete=models.PROTECT)
    movement = models.OneToOneField("inventory.StockMovement", on_delete=models.PROTECT)

    class Meta:
        ordering = ["pk"]
