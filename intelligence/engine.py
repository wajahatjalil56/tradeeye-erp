from datetime import timedelta
from django.core.exceptions import FieldError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, ValidationError
from identity.models import Tenant, AuditEvent
from .models import MetricDefinition, AgentProfile, Snapshot, Publication
from .registry import DEFINITIONS, AGENT_CONFIG, sha
from .security import allowed, require, require_scope, metric_access
from .math import dates, SourceUnavailable
from .sources import calculate

class Conflict(APIException):
    status_code=409
    default_detail="Conflicting retry, stale source or invalid publication"

def audit(user,tenant,action,target,details=None):
    AuditEvent.objects.create(tenant=tenant,actor=user,action="intelligence."+action,
                              target=str(target),details=details or {})

def tenant_lock(tenant):
    try:
        return Tenant.objects.select_for_update().get(pk=tenant.pk,active=True)
    except Tenant.DoesNotExist as exc:
        raise PermissionDenied("Inactive tenant") from exc

@transaction.atomic
def seed_registry():
    # Repository-owned immutable metadata; a change requires a new version.
    for item in DEFINITIONS.values():
        obj,created=MetricDefinition.objects.get_or_create(code=item.code,version=item.version,
            defaults={"metadata":item.data(),"digest":item.digest})
        if not created and (obj.digest!=item.digest or obj.metadata!=item.data()):
            raise Conflict("Definition changed without version bump: "+item.code)
    for code,cfg in AGENT_CONFIG.items():
        obj,created=AgentProfile.objects.get_or_create(code=code,version=cfg["version"],
            defaults={"config":cfg,"digest":sha(cfg)})
        if not created and (obj.config!=cfg or obj.digest!=sha(cfg)):
            raise Conflict("Agent changed without version bump: "+code)

def current_definition(code):
    item=DEFINITIONS[code]
    try:
        row=MetricDefinition.objects.get(code=code,version=item.version,digest=item.digest)
    except MetricDefinition.DoesNotExist as exc:
        raise Conflict("Run seed_intelligence before use") from exc
    if row.metadata!=item.data():
        raise Conflict("Registry digest mismatch")
    return row

def period(start,end):
    try:
        dates(start,end)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

def evaluate(code,tenant,kind,scope_id,start,end,now):
    try:
        return calculate(code,tenant,kind,scope_id,start,end,now)
    except (SourceUnavailable,FieldError,LookupError) as exc:
        # Schema drift or invalid data is not a zero value. Avoid leaking data
        # or database details in the response.
        raise Conflict("Source unavailable or failed integrity check; verify baseline and scope") from exc

def snapshot_filter(tenant,definition,kind,scope_id,start,end):
    return Snapshot.objects.filter(tenant=tenant,definition=definition,scope_kind=kind,
        scope_id=scope_id,start=start,end=end)

@transaction.atomic
def refresh(user,tenant,code,kind,scope_id,start,end,key):
    require(user,tenant,"refresh")
    metric_access(user,tenant,code,kind,scope_id)
    period(start,end)
    tenant_lock(tenant)
    require(user,tenant,"refresh")
    metric_access(user,tenant,code,kind,scope_id)
    definition=current_definition(code)
    existing=Snapshot.objects.filter(tenant=tenant,key=key).first()
    if existing:
        if (existing.definition_id,existing.scope_kind,existing.scope_id,existing.start,
            existing.end,existing.maker_id)!=(definition.pk,kind,scope_id,start,end,user.pk):
            raise Conflict("Snapshot key already used with different request")
        return existing
    now=timezone.now()
    payload=evaluate(code,tenant,kind,scope_id,start,end,now)
    latest=snapshot_filter(tenant,definition,kind,scope_id,start,end).aggregate(v=Max("revision"))["v"] or 0
    snap=Snapshot.objects.create(tenant=tenant,definition=definition,scope_kind=kind,
         scope_id=scope_id,start=start,end=end,revision=latest+1,key=key,maker=user,
         computed_at=now,payload=payload,digest=sha(payload))
    audit(user,tenant,"snapshot.created",snap.pk,{"metric":code,"revision":snap.revision})
    return snap

def get_snapshot(user,tenant,pk):
    obj=Snapshot.objects.select_related("definition").filter(tenant=tenant,pk=pk).first()
    if obj is None:
        raise NotFound("Snapshot not found")
    metric_access(user,tenant,obj.definition.code,obj.scope_kind,obj.scope_id)
    # An older version is readable only if the current definition still allows
    # the same scope; it is returned with its original stored definition.
    if obj.digest!=sha(obj.payload) or obj.definition.digest!=sha(obj.definition.metadata):
        raise Conflict("Snapshot integrity failure")
    return obj

def card(snap,now=None):
    now=now or timezone.now()
    meta=snap.definition.metadata
    stale=now>snap.computed_at+timedelta(minutes=meta["freshness_minutes"])
    publication=Publication.objects.filter(snapshot=snap).first()
    superseded=publication is not None and Publication.objects.filter(supersedes=publication).exists()
    p=snap.payload
    return {"snapshot_id":snap.pk,"code":snap.definition.code,"label":meta["label"],
        "version":snap.definition.version,"revision":snap.revision,
        "unit":meta["unit"],"scope":{"kind":snap.scope_kind,"id":snap.scope_id},
        "period":{"start":snap.start.isoformat(),"end_exclusive":snap.end.isoformat()},
        "computed_at":snap.computed_at.isoformat(),"stale":stale,
        "status":p["status"],"value":p["value"],"numerator":p["numerator"],"denominator":p["denominator"],
        "source_count":None if meta["sensitivity"]=="personal_aggregate" else p["source_count"],
        "source":meta["source"],"formula":meta["formula"],"date_basis":meta["date_basis"],
        "details":p["details"],"publication":"superseded" if superseded else ("published" if publication else "draft")}

def empty_card(item,kind,scope_id,start,end,status="no_snapshot"):
    return {"snapshot_id":None,"code":item.code,"label":item.label,"version":item.version,
        "revision":None,"unit":item.unit,"scope":{"kind":kind,"id":scope_id},
        "period":{"start":start.isoformat(),"end_exclusive":end.isoformat()},
        "computed_at":None,"stale":False,"status":status,"value":None,
        "numerator":None,"denominator":None,"source_count":None,"source":item.source,
        "formula":item.formula,"date_basis":item.date_basis,"details":{},"publication":None}

def latest(user,tenant,code,kind,scope_id,start,end,published=False):
    item=metric_access(user,tenant,code,kind,scope_id)
    period(start,end)
    definition=current_definition(code)
    qs=snapshot_filter(tenant,definition,kind,scope_id,start,end)
    if published:
        qs=qs.filter(publication__isnull=False)
    snap=qs.order_by("-revision").first()
    if snap is not None:
        return card(get_snapshot(user,tenant,snap.pk))
    return empty_card(item,kind,scope_id,start,end)

def dashboard(user,tenant,kind,scope_id,start,end,published=False):
    require_scope(user,tenant,kind,scope_id)
    period(start,end)
    items=[]
    for code,item in DEFINITIONS.items():
        if item.status!="available" or kind not in item.scopes or not allowed(user,tenant,"read_"+code):
            continue
        if item.sensitivity in ("financial","personal_aggregate") and not allowed(user,tenant,"sensitive_aggregate"):
            continue
        items.append(latest(user,tenant,code,kind,scope_id,start,end,published))
    audit(user,tenant,"dashboard.read",kind,{"metric_count":len(items),"scope_id":scope_id})
    return items

def lineage(user,tenant,pk):
    require(user,tenant,"lineage")
    snap=get_snapshot(user,tenant,pk)
    if snap.definition.metadata["sensitivity"]=="personal_aggregate":
        raise PermissionDenied("Personal aggregate lineage IDs are restricted")
    audit(user,tenant,"lineage.read",pk)
    return {"snapshot_id":pk,"source":snap.definition.metadata["source"],
            "source_digest":snap.payload["source_digest"],"snapshot_digest":snap.digest,
            "source_count":snap.payload["source_count"]}

def compare(user,tenant,snap):
    current=current_definition(snap.definition.code)
    if current.pk!=snap.definition_id:
        raise Conflict("Reconciliation needs current definition; create a new revision or version")
    live=evaluate(snap.definition.code,tenant,snap.scope_kind,snap.scope_id,snap.start,snap.end,timezone.now())
    return {"matches":sha(live)==snap.digest,"stored_status":snap.payload["status"],
            "current_status":live["status"],"source_matches":live["source_digest"]==snap.payload["source_digest"]}

def reconcile(user,tenant,pk):
    require(user,tenant,"reconcile")
    snap=get_snapshot(user,tenant,pk)
    check=compare(user,tenant,snap)
    audit(user,tenant,"snapshot.reconciled",snap.pk,{"matches":check["matches"]})
    return check

@transaction.atomic
def publish(user,tenant,pk,reason):
    require(user,tenant,"publish")
    require(user,tenant,"reconcile")
    tenant_lock(tenant)
    snap=get_snapshot(user,tenant,pk)
    if snap.maker_id==user.pk:
        raise PermissionDenied("Independent publisher required")
    if snap.end>timezone.localdate():
        raise Conflict("Only completed date windows can be published")
    existing=Publication.objects.filter(snapshot=snap).first()
    if existing:
        if existing.checker_id!=user.pk or existing.reason!=reason:
            raise Conflict("Publication already exists")
        return existing
    if snap.payload["status"]!="ready":
        raise Conflict("Missing/suppressed metrics cannot be published")
    latest_revision=snapshot_filter(tenant,snap.definition,snap.scope_kind,snap.scope_id,
                            snap.start,snap.end).aggregate(v=Max("revision"))["v"]
    if snap.revision!=latest_revision or not compare(user,tenant,snap)["matches"]:
        raise Conflict("Recompute and reconcile a new revision before publication")
    prior=Publication.objects.filter(snapshot__tenant=tenant,
            snapshot__definition__code=snap.definition.code,snapshot__scope_kind=snap.scope_kind,
            snapshot__scope_id=snap.scope_id,snapshot__start=snap.start,snapshot__end=snap.end,
            restatement__isnull=True).order_by("-pk").first()
    pub=Publication.objects.create(snapshot=snap,checker=user,reason=reason,supersedes=prior)
    audit(user,tenant,"snapshot.published",snap.pk,{"publication_id":pub.pk,"supersedes":prior.pk if prior else None})
    return pub
