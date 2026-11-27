from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Cast


class Scoped(models.Model):
    tenant = models.ForeignKey("identity.Tenant", on_delete=models.PROTECT)
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)

    class Meta:
        abstract = True


class Account(Scoped):
    code = models.CharField(max_length=32)
    name = models.CharField(max_length=150)
    kind = models.CharField(
        max_length=12,
        choices=[(kind, kind) for kind in ("asset", "liability", "equity", "income", "expense")],
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "entity", "code"], name="fin_account_code"),
        ]


class Period(Scoped):
    start = models.DateField()
    end = models.DateField()
    closed = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(end__gte=F("start")), name="fin_period_dates"),
        ]


class Intent(Scoped):
    reference = models.UUIDField()
    period = models.ForeignKey(Period, on_delete=models.PROTECT)
    date = models.DateField()
    memo = models.CharField(max_length=250)
    maker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    lines = models.JSONField()
    reversal_of = models.OneToOneField(
        "Journal", null=True, blank=True, on_delete=models.PROTECT, related_name="reversal_intent"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "reference"], name="fin_intent_ref"),
        ]


class Journal(Scoped):
    intent = models.OneToOneField(Intent, on_delete=models.PROTECT)
    checker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    posted_at = models.DateTimeField(auto_now_add=True)
    # The top-level transaction ID stays the same across PostgreSQL savepoints.
    posting_xid = models.TextField(
        db_default=Cast(models.Func(function="pg_current_xact_id"), output_field=models.TextField()),
        editable=False,
    )


class Line(models.Model):
    journal = models.ForeignKey(Journal, related_name="entries", on_delete=models.PROTECT)
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    debit = models.DecimalField(max_digits=18, decimal_places=2)
    credit = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(debit__gt=0, credit=0) | Q(credit__gt=0, debit=0),
                name="fin_line_one_side",
            ),
        ]


class PartyAccount(Scoped):
    class Side(models.TextChoices):
        AR = "AR", "Accounts receivable"
        AP = "AP", "Accounts payable"

    side = models.CharField(max_length=2, choices=Side.choices)
    party_id = models.PositiveBigIntegerField()
    control = models.ForeignKey(Account, on_delete=models.PROTECT)
    credit_limit = models.DecimalField(max_digits=18, decimal_places=2, default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "entity", "side", "party_id"], name="fin_party_unique"),
            models.CheckConstraint(condition=Q(credit_limit__gte=0), name="fin_limit_nonnegative"),
        ]


class OpenItem(Scoped):
    party = models.ForeignKey(PartyAccount, on_delete=models.PROTECT)
    intent = models.OneToOneField(Intent, on_delete=models.PROTECT)
    document_no = models.CharField(max_length=80)
    due = models.DateField()
    amount = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["party", "document_no"], name="fin_doc_unique"),
            models.CheckConstraint(condition=Q(amount__gt=0), name="fin_item_positive"),
        ]


class Settlement(Scoped):
    party = models.ForeignKey(PartyAccount, on_delete=models.PROTECT)
    intent = models.OneToOneField(Intent, on_delete=models.PROTECT)
    amount = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="fin_settle_positive")]


class Allocation(models.Model):
    settlement = models.ForeignKey(Settlement, on_delete=models.PROTECT, related_name="allocations")
    item = models.ForeignKey(OpenItem, on_delete=models.PROTECT)
    amount = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["settlement", "item"], name="fin_alloc_unique"),
            models.CheckConstraint(condition=Q(amount__gt=0), name="fin_alloc_positive"),
        ]
