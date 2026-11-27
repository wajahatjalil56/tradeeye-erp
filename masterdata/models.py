from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q


class TenantRecord(models.Model):
    tenant = models.ForeignKey("identity.Tenant", on_delete=models.PROTECT)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        abstract = True


class Party(TenantRecord):
    class PartyType(models.TextChoices):
        CUSTOMER = "customer", "Customer"
        SUPPLIER = "supplier", "Supplier"
        BOTH = "both", "Both"

    party_type = models.CharField(max_length=8, choices=PartyType.choices)
    name = models.CharField(max_length=200)
    phone = models.CharField(max_length=32, blank=True)
    cnic = models.CharField(max_length=32, blank=True)
    ntn = models.CharField(max_length=32, blank=True)


class Item(TenantRecord):
    sku = models.CharField(max_length=64)
    name = models.CharField(max_length=200)
    uom = models.CharField(max_length=32)
    sale_price = models.DecimalField(max_digits=14, decimal_places=2)
    purchase_price = models.DecimalField(max_digits=14, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "sku"], name="unique_item_sku_per_tenant"),
        ]


class Warehouse(TenantRecord):
    code = models.CharField(max_length=32)
    name = models.CharField(max_length=200)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="masterdata_warehouse_code"),
        ]


class Location(TenantRecord):
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT)
    code = models.CharField(max_length=32)
    name = models.CharField(max_length=200)

    def clean(self):
        super().clean()
        warehouse_tenant_id = Warehouse.objects.filter(pk=self.warehouse_id).values_list("tenant_id", flat=True).first()
        if warehouse_tenant_id is not None and warehouse_tenant_id != self.tenant_id:
            raise ValidationError({"warehouse": "Warehouse belongs to another tenant."})


class MasterRecord(TenantRecord):
    code = models.SlugField(max_length=64)
    name = models.CharField(max_length=200)
    active = models.BooleanField(default=True)

    class Meta:
        abstract = True
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="%(app_label)s_%(class)s_code"),
        ]
        ordering = ["code"]


class Category(MasterRecord):
    pass


class Brand(MasterRecord):
    pass


class Unit(MasterRecord):
    pass


class Territory(MasterRecord):
    pass


class Distributor(MasterRecord):
    pass


class Customer(MasterRecord):
    pass


class Supplier(MasterRecord):
    pass


class Product(MasterRecord):
    category = models.ForeignKey(Category, on_delete=models.PROTECT)
    brand = models.ForeignKey(Brand, on_delete=models.PROTECT)
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT)
    barcode = models.CharField(max_length=64, blank=True)
    units_per_carton = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1)])

    class Meta(MasterRecord.Meta):
        constraints = MasterRecord.Meta.constraints + [
            models.CheckConstraint(condition=Q(units_per_carton__gte=1), name="md_carton_positive"),
            models.UniqueConstraint(fields=["tenant", "barcode"], condition=~Q(barcode=""), name="md_barcode_unique"),
        ]


class Outlet(MasterRecord):
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT)
    distributor = models.ForeignKey(Distributor, on_delete=models.PROTECT)
    territory = models.ForeignKey(Territory, on_delete=models.PROTECT)


class PriceList(MasterRecord):
    version = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    valid_from = models.DateField()
    valid_to = models.DateField()

    class Meta(MasterRecord.Meta):
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code", "version"], name="md_price_version"),
            models.CheckConstraint(condition=Q(version__gte=1), name="md_version_positive"),
            models.CheckConstraint(condition=Q(valid_to__gte=models.F("valid_from")), name="md_price_dates"),
        ]


class PriceLine(MasterRecord):
    price_list = models.ForeignKey(PriceList, on_delete=models.PROTECT)
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    amount = models.DecimalField(max_digits=14, decimal_places=2, validators=[MinValueValidator(0)])

    class Meta(MasterRecord.Meta):
        constraints = MasterRecord.Meta.constraints + [
            models.UniqueConstraint(fields=["tenant", "price_list", "product"], name="md_price_product"),
            models.CheckConstraint(condition=Q(amount__gte=0), name="md_price_nonnegative"),
        ]
