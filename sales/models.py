from django.conf import settings
from django.db import models
from django.db.models import Q

from identity.models import LegalEntity, Membership, Tenant
from masterdata.models import Distributor, Outlet, PriceList, Product


class Scoped(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True


class Scheme(Scoped):
    code = models.SlugField()
    version = models.PositiveIntegerField()
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    percent = models.DecimalField(max_digits=5, decimal_places=2)
    valid_from = models.DateField()
    valid_to = models.DateField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "code", "version"], name="sales_scheme_version"
            ),
            models.CheckConstraint(
                condition=Q(
                    percent__gte=0,
                    percent__lte=100,
                    version__gte=1,
                    valid_to__gte=models.F("valid_from"),
                ),
                name="sales_scheme_valid",
            ),
        ]


class Beat(Scoped):
    member = models.ForeignKey(Membership, on_delete=models.PROTECT)
    outlet = models.ForeignKey(Outlet, on_delete=models.PROTECT)
    day = models.DateField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "member", "outlet", "day"], name="sales_beat_unique"
            ),
        ]


class Visit(Scoped):
    beat = models.OneToOneField(Beat, on_delete=models.PROTECT)
    note = models.CharField(max_length=500, blank=True)


class Order(Scoped):
    reference = models.UUIDField()
    kind = models.CharField(
        max_length=10, choices=[("primary", "Primary"), ("secondary", "Secondary")]
    )
    entity = models.ForeignKey(LegalEntity, on_delete=models.PROTECT)
    distributor = models.ForeignKey(Distributor, on_delete=models.PROTECT)
    outlet = models.ForeignKey(Outlet, null=True, blank=True, on_delete=models.PROTECT)
    price_list = models.ForeignKey(PriceList, on_delete=models.PROTECT)
    maker = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    status = models.CharField(
        max_length=12,
        default="draft",
        choices=[
            ("draft", "Draft"),
            ("reviewed", "Reviewed"),
            ("rejected", "Rejected"),
            ("confirmed", "Confirmed"),
        ],
    )
    total = models.DecimalField(max_digits=22, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "reference"], name="sales_order_ref"
            ),
            models.CheckConstraint(
                condition=Q(kind="primary", outlet__isnull=True)
                | Q(kind="secondary", outlet__isnull=False),
                name="sales_order_kind",
            ),
        ]


class Line(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT)
    order = models.ForeignKey(Order, related_name="lines", on_delete=models.PROTECT)
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=14, decimal_places=2)
    scheme = models.ForeignKey(Scheme, null=True, on_delete=models.PROTECT)
    agreement = models.ForeignKey("marketing.Record", null=True, on_delete=models.PROTECT)
    discount = models.DecimalField(max_digits=22, decimal_places=2)
    total = models.DecimalField(max_digits=22, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "order", "product"], name="sales_line_product"
            ),
            models.CheckConstraint(
                condition=Q(quantity__gte=1, unit_price__gte=0, discount__gte=0, total__gte=0),
                name="sales_line_valid",
            ),
        ]
