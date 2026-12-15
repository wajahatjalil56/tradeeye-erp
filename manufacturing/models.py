from django.conf import settings
from django.db import models


class BOM(models.Model):
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)
    product = models.ForeignKey("masterdata.Product", on_delete=models.PROTECT)
    revision = models.PositiveIntegerField()
    materials = models.JSONField()
    maker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    checker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["entity", "product", "revision"], name="mfg_bom_revision",
        )]


class Run(models.Model):
    bom = models.ForeignKey(BOM, on_delete=models.PROTECT)
    warehouse = models.ForeignKey("masterdata.Warehouse", on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    maker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    checker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True)
    wip = models.ForeignKey("finance.Account", on_delete=models.PROTECT, null=True)
    issued_on = models.DateField(null=True)
    finished_on = models.DateField(null=True)
    released_on = models.DateField(null=True)
    issue_period = models.ForeignKey("finance.Period", on_delete=models.PROTECT, null=True, related_name="+")
    finish_period = models.ForeignKey("finance.Period", on_delete=models.PROTECT, null=True, related_name="+")
    inventory = models.ForeignKey("finance.Account", on_delete=models.PROTECT, null=True, related_name="+")
    cost = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    output = models.OneToOneField("inventory.Batch", on_delete=models.PROTECT, null=True)
    receipt = models.OneToOneField("inventory.StockMovement", on_delete=models.PROTECT, null=True, related_name="+")
    release = models.OneToOneField("inventory.StockMovement", on_delete=models.PROTECT, null=True, related_name="+")


class Consumption(models.Model):
    run = models.ForeignKey(Run, on_delete=models.PROTECT, related_name="consumption")
    movement = models.OneToOneField("inventory.StockMovement", on_delete=models.PROTECT)
    lot = models.ForeignKey("inventory.Batch", on_delete=models.PROTECT, related_name="manufacturing_consumption")
    quantity = models.DecimalField(max_digits=18, decimal_places=3)
    cost = models.DecimalField(max_digits=18, decimal_places=2)
