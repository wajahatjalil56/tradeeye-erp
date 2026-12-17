from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower


class EntityAccess(models.Model):
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)
    member = models.ForeignKey("identity.Membership", on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["entity", "member"], name="mkt_entity_member")]


class Campaign(models.Model):
    tenant = models.ForeignKey("identity.Tenant", on_delete=models.PROTECT)
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)
    code = models.SlugField(max_length=64)
    title = models.CharField(max_length=200)
    start = models.DateField()
    end = models.DateField()
    budget = models.DecimalField(max_digits=18, decimal_places=2)
    maker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    checker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(Lower("code"), "tenant", name="mkt_campaign_code"),
            models.CheckConstraint(condition=Q(budget__gte=0, end__gte=F("start")), name="mkt_campaign_valid"),
        ]


class ProjectAccess(models.Model):
    campaign = models.ForeignKey(Campaign, on_delete=models.PROTECT, related_name="access")
    grant = models.ForeignKey(EntityAccess, on_delete=models.CASCADE)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["campaign", "grant"], name="mkt_project_member")]


class Upload(models.Model):
    class Purpose(models.TextChoices):
        ARTWORK = "artwork", "Artwork"
        PROOF = "proof", "Proof"
        CLAIM = "claim", "Claim"
        CUSTODY = "custody", "Custody"

    campaign = models.ForeignKey(Campaign, on_delete=models.PROTECT)
    reference = models.UUIDField()
    purpose = models.CharField(max_length=12, choices=Purpose.choices)
    name = models.CharField(max_length=180)
    media_type = models.CharField(max_length=40)
    sha256 = models.CharField(max_length=64)
    content = models.BinaryField(editable=False)
    uploader = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["campaign", "reference"], name="mkt_upload_ref")]


class Record(models.Model):
    class Kind(models.TextChoices):
        ACCOUNT_PLAN = "account_plan", "Account plan"
        AGREEMENT = "agreement", "Agreement"
        SCHEME = "scheme", "Scheme"
        POSM = "posm", "Point-of-sale material"
        STORE_AUDIT = "store_audit", "Store audit"
        ARTWORK = "artwork", "Artwork"
        PROOF = "proof", "Proof"
        PRINT_JOB = "print_job", "Print job"
        PRINT_MILESTONE = "print_milestone", "Print milestone"
        BASELINE = "baseline", "Baseline"

    campaign = models.ForeignKey(Campaign, on_delete=models.PROTECT, related_name="records")
    key = models.UUIDField()
    kind = models.CharField(max_length=32, choices=Kind.choices)
    payload = models.JSONField()
    parent = models.ForeignKey("self", on_delete=models.PROTECT, null=True)
    upload = models.ForeignKey(Upload, on_delete=models.PROTECT, null=True)
    series = models.CharField(max_length=64, blank=True)
    revision = models.PositiveIntegerField(null=True)
    maker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    checker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True)
    created = models.DateTimeField(auto_now_add=True)
    approved = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["campaign", "key"], name="mkt_record_key"),
            models.UniqueConstraint(fields=["campaign", "kind", "series", "revision"], name="mkt_record_revision"),
            models.CheckConstraint(
                condition=Q(checker__isnull=True, approved__isnull=True) | Q(checker__isnull=False, approved__isnull=False),
                name="mkt_record_approval_pair",
            ),
        ]


class SchemeOffer(models.Model):
    record = models.OneToOneField(Record, on_delete=models.PROTECT, related_name="offer")
    scheme = models.OneToOneField("sales.Scheme", on_delete=models.PROTECT, related_name="marketing_offer")
    distributor = models.ForeignKey("masterdata.Distributor", on_delete=models.PROTECT, null=True)
    outlet = models.ForeignKey("masterdata.Outlet", on_delete=models.PROTECT, null=True)
    minimum_quantity = models.PositiveIntegerField(default=1)


class ClaimMapping(models.Model):
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)
    distributor = models.ForeignKey("masterdata.Distributor", on_delete=models.PROTECT)
    revision = models.PositiveIntegerField()
    expense = models.ForeignKey("finance.Account", on_delete=models.PROTECT)
    party = models.ForeignKey("finance.PartyAccount", on_delete=models.PROTECT)
    maker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    checker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["entity", "distributor", "revision"], name="mkt_mapping_rev")]


class Claim(models.Model):
    campaign = models.ForeignKey(Campaign, on_delete=models.PROTECT, related_name="claims")
    mapping = models.ForeignKey(ClaimMapping, on_delete=models.PROTECT)
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)
    distributor = models.ForeignKey("masterdata.Distributor", on_delete=models.PROTECT)
    reference = models.UUIDField()
    document = models.CharField(max_length=80)
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    period = models.ForeignKey("finance.Period", on_delete=models.PROTECT)
    date = models.DateField()
    due = models.DateField()
    evidence = models.ForeignKey(Upload, on_delete=models.PROTECT)
    maker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    open_item = models.OneToOneField("finance.OpenItem", on_delete=models.PROTECT, null=True)
    cancelled_at = models.DateTimeField(null=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+")
    cancellation_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["campaign", "reference"], name="mkt_claim_ref"),
            models.UniqueConstraint(
                Lower("document"), "entity", "distributor", condition=Q(cancelled_at__isnull=True),
                name="mkt_claim_active_document",
            ),
            models.CheckConstraint(condition=Q(amount__gt=0, due__gte=F("date")), name="mkt_claim_valid"),
            models.CheckConstraint(
                condition=Q(cancelled_at__isnull=True, cancelled_by__isnull=True, cancellation_reason="")
                | (Q(cancelled_at__isnull=False, cancelled_by__isnull=False, open_item__isnull=True)
                   & ~Q(cancellation_reason="")),
                name="mkt_claim_cancellation",
            ),
        ]


class POSAsset(models.Model):
    campaign = models.ForeignKey(Campaign, on_delete=models.PROTECT)
    registration = models.ForeignKey(Record, on_delete=models.PROTECT)
    tag = models.SlugField(max_length=64)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(Lower("tag"), "campaign", name="mkt_pos_tag")]


class CustodyEvent(models.Model):
    class Kind(models.TextChoices):
        DEPLOY = "deploy", "Deploy"
        RETURN = "return", "Return"

    asset = models.ForeignKey(POSAsset, on_delete=models.PROTECT, related_name="history")
    reference = models.UUIDField()
    kind = models.CharField(max_length=12, choices=Kind.choices)
    outlet = models.ForeignKey("masterdata.Outlet", on_delete=models.PROTECT)
    evidence = models.ForeignKey(Upload, on_delete=models.PROTECT)
    condition = models.CharField(max_length=200)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["asset", "reference"], name="mkt_custody_ref")]

class ClaimSLAPolicy(models.Model):
    campaign = models.ForeignKey(Campaign, on_delete=models.PROTECT, related_name="claim_sla_policies")
    version = models.PositiveIntegerField()
    review_minutes = models.PositiveIntegerField()
    approval_minutes = models.PositiveIntegerField()
    work_start = models.TimeField()
    work_end = models.TimeField()
    weekdays = models.JSONField()
    holidays = models.JSONField(default=list)
    escalation_role = models.ForeignKey("identity.Role", on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["campaign", "version"], name="mkt_claim_sla_version"),
            models.CheckConstraint(
                condition=Q(work_end__gt=F("work_start"), review_minutes__gt=0, approval_minutes__gt=0),
                name="mkt_claim_sla_policy_valid",
            ),
        ]


class ClaimSLATimer(models.Model):
    class Stage(models.TextChoices):
        REVIEW = "review", "Review"
        APPROVAL = "approval", "Approval"

    claim = models.ForeignKey(Claim, on_delete=models.PROTECT, related_name="sla_timers")
    policy = models.ForeignKey(ClaimSLAPolicy, on_delete=models.PROTECT)
    stage = models.CharField(max_length=8, choices=Stage.choices)
    started_at = models.DateTimeField()
    due_at = models.DateTimeField()
    completed_at = models.DateTimeField(null=True)
    completed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True)
    cancelled_at = models.DateTimeField(null=True)
    escalated_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["claim", "stage"], name="mkt_claim_sla_stage"),
            models.CheckConstraint(condition=Q(due_at__gt=F("started_at")), name="mkt_claim_sla_deadline"),
        ]
        indexes = [models.Index(fields=["due_at"], condition=Q(
            completed_at__isnull=True, cancelled_at__isnull=True, escalated_at__isnull=True,
        ), name="mkt_claim_sla_overdue")]

class VerifiedSale(models.Model):
    order = models.ForeignKey("sales.Order", on_delete=models.PROTECT, related_name="marketing_invoice_links")
    invoice = models.ForeignKey("finance.OpenItem", on_delete=models.PROTECT)
    verifier = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    evidence = models.CharField(max_length=500)
    verified_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True)
    revoked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+")
    revocation_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["order"], condition=Q(revoked_at__isnull=True), name="mkt_verified_order"),
            models.UniqueConstraint(fields=["invoice"], condition=Q(revoked_at__isnull=True), name="mkt_verified_invoice"),
            models.CheckConstraint(
                condition=Q(revoked_at__isnull=True, revoked_by__isnull=True, revocation_reason="")
                | (Q(revoked_at__isnull=False, revoked_by__isnull=False) & ~Q(revocation_reason="")),
                name="mkt_verified_sale_revocation",
            ),
        ]
