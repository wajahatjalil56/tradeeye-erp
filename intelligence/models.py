from django.conf import settings
from django.db import models
from django.db.models import Q,F

USER = settings.AUTH_USER_MODEL
SCOPE_CHOICES = [(x,x) for x in ("tenant","entity","territory","distributor","outlet","warehouse","campaign")]

class MetricDefinition(models.Model):
    code=models.SlugField(max_length=64)
    version=models.PositiveIntegerField()
    metadata=models.JSONField()
    digest=models.CharField(max_length=64)
    class Meta:
        constraints=[models.UniqueConstraint(fields=["code","version"],name="intel_definition_version")]

class AgentProfile(models.Model):
    code=models.SlugField(max_length=64)
    version=models.PositiveIntegerField()
    config=models.JSONField()
    digest=models.CharField(max_length=64)
    class Meta:
        constraints=[models.UniqueConstraint(fields=["code","version"],name="intel_agent_version")]

class ScopeGrant(models.Model):
    tenant=models.ForeignKey("identity.Tenant",on_delete=models.PROTECT)
    user=models.ForeignKey(USER,on_delete=models.PROTECT)
    kind=models.CharField(max_length=16,choices=SCOPE_CHOICES)
    scope_id=models.PositiveBigIntegerField(default=0)
    active=models.BooleanField(default=True)
    changed_at=models.DateTimeField(auto_now=True)
    class Meta:
        constraints=[models.UniqueConstraint(fields=["tenant","user","kind","scope_id"],name="intel_scope_unique"),
                     models.CheckConstraint(condition=Q(kind="tenant",scope_id=0)|(~Q(kind="tenant")&Q(scope_id__gt=0)),name="intel_scope_id")]

class Snapshot(models.Model):
    tenant=models.ForeignKey("identity.Tenant",on_delete=models.PROTECT)
    definition=models.ForeignKey(MetricDefinition,on_delete=models.PROTECT)
    scope_kind=models.CharField(max_length=16,choices=SCOPE_CHOICES)
    scope_id=models.PositiveBigIntegerField(default=0)
    start=models.DateField()
    end=models.DateField()
    revision=models.PositiveIntegerField()
    key=models.UUIDField()
    maker=models.ForeignKey(USER,on_delete=models.PROTECT)
    computed_at=models.DateTimeField()
    payload=models.JSONField()
    digest=models.CharField(max_length=64)
    class Meta:
        constraints=[models.UniqueConstraint(fields=["tenant","key"],name="intel_snapshot_key"),
                     models.UniqueConstraint(fields=["tenant","definition","scope_kind","scope_id","start","end","revision"],name="intel_snapshot_revision"),
                     models.CheckConstraint(condition=Q(end__gt=F("start"),revision__gte=1),name="intel_snapshot_window")]
        indexes=[models.Index(fields=["tenant","definition","scope_kind","scope_id","start","end"],name="intel_snapshot_lookup")]

class Publication(models.Model):
    snapshot=models.OneToOneField(Snapshot,on_delete=models.PROTECT)
    checker=models.ForeignKey(USER,on_delete=models.PROTECT)
    published_at=models.DateTimeField(auto_now_add=True)
    reason=models.CharField(max_length=500)
    supersedes=models.OneToOneField("self",null=True,on_delete=models.PROTECT,related_name="restatement")

class AgentRun(models.Model):
    tenant=models.ForeignKey("identity.Tenant",on_delete=models.PROTECT)
    user=models.ForeignKey(USER,on_delete=models.PROTECT)
    profile=models.ForeignKey(AgentProfile,on_delete=models.PROTECT)
    key=models.UUIDField()
    request_digest=models.CharField(max_length=64)
    requested_at=models.DateTimeField(auto_now_add=True)
    snapshot_ids=models.JSONField(default=list)
    status=models.CharField(max_length=32)
    mode=models.CharField(max_length=32)
    result=models.JSONField()
    class Meta:
        constraints=[models.UniqueConstraint(fields=["tenant","key"],name="intel_agent_run_key")]
        indexes=[models.Index(fields=["tenant","user","requested_at"],name="intel_agent_user_time")]
