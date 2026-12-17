from datetime import timedelta
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from .models import AgentProfile, AgentRun
from .registry import AGENT_CONFIG, DEFINITIONS, sha
from .security import require, allowed, require_scope, metric_access
from .engine import tenant_lock, latest, get_snapshot, empty_card, card, period, Conflict, audit
from .provider import choose, MESSAGES, valid_focus

def eligible(user,tenant,code,kind,scope_id):
    item=DEFINITIONS[code]
    if item.sensitivity in ("financial","personal_aggregate"):
        # Baseline has no verified recent-MFA API. Fail closed even for an
        # explicitly authorized dashboard viewer. Do not expose sensitive
        # aggregates via any agent until that independent gate exists.
        return False
    return kind in item.scopes and allowed(user,tenant,"read_"+code)

def catalog(user,tenant,kind,scope_id):
    require_scope(user,tenant,kind,scope_id)
    answer=[]
    for code,cfg in AGENT_CONFIG.items():
        if not allowed(user,tenant,"agent_"+code):
            continue
        tools=[m for m in cfg["tools"] if kind in cfg["scopes"] and eligible(user,tenant,m,kind,scope_id)]
        answer.append({"code":code,"label":cfg["label"],"enabled":bool(tools),
                       "tools":tools,"version":cfg["version"]})
    return answer

def authorize_run(user,tenant,agent,metrics,kind,scope_id,start,end):
    cfg=AGENT_CONFIG.get(agent)
    if not cfg or not cfg["enabled"] or kind not in cfg["scopes"]:
        raise PermissionDenied("Agent scope unavailable")
    require(user,tenant,"agent_"+agent)
    require_scope(user,tenant,kind,scope_id)
    period(start,end)
    if not metrics or len(metrics)>8 or len(set(metrics))!=len(metrics):
        raise ValidationError("Choose one to eight distinct metric codes")
    for code in metrics:
        if code not in cfg["tools"] or not eligible(user,tenant,code,kind,scope_id):
            raise PermissionDenied("Metric not available to this agent")
        metric_access(user,tenant,code,kind,scope_id)
    profile=AgentProfile.objects.filter(code=agent,version=cfg["version"],digest=sha(cfg)).first()
    if not profile or profile.config!=cfg:
        raise Conflict("Seed/verify agent registry")
    return profile

def statuses(cards):
    return ["suppressed" if c["status"]=="suppressed" else
            ("missing" if c["status"]!="ready" else ("stale" if c["stale"] else "ready")) for c in cards]

@transaction.atomic
def reserve(user,tenant,profile,metrics,kind,scope_id,start,end,key,language,published):
    tenant_lock(tenant)
    digest=sha({"agent":profile.code,"version":profile.version,"metrics":metrics,"kind":kind,"scope_id":scope_id,
                "start":start.isoformat(),"end":end.isoformat(),"language":language,"published":published})
    old=AgentRun.objects.filter(tenant=tenant,key=key).first()
    if old:
        if old.user_id!=user.pk or old.request_digest!=digest:
            raise Conflict("Agent retry key already used")
        if old.status!="complete":
            raise Conflict("Run in progress or interrupted; use a new key")
        return old,False
    now=timezone.now()
    recent=AgentRun.objects.filter(tenant=tenant,requested_at__gte=now-timedelta(days=1))
    if (recent.count()>=500 or recent.filter(user=user).count()>=100 or
        recent.filter(user=user,requested_at__gte=now-timedelta(minutes=1)).count()>=10):
        from rest_framework.exceptions import Throttled
        raise Throttled(detail="Development agent quota reached")
    cards=[latest(user,tenant,code,kind,scope_id,start,end,published) for code in metrics]
    run=AgentRun.objects.create(tenant=tenant,user=user,profile=profile,key=key,
          request_digest=digest,snapshot_ids=[c["snapshot_id"] for c in cards],
          status="pending",mode="pending",result={"statuses":statuses(cards)})
    audit(user,tenant,"agent.reserved",run.pk,{"agent":profile.code,"count":len(metrics)})
    return run,True

@transaction.atomic
def finish(user,tenant,pk,focus,mode):
    run=AgentRun.objects.select_for_update().get(tenant=tenant,user=user,pk=pk,status="pending")
    if focus!=valid_focus(run.result["statuses"]):
        focus=valid_focus(run.result["statuses"]);mode="fallback_rules"
    run.status="complete"
    run.mode=mode
    run.result={**run.result,"focus":focus}
    run.save(update_fields=["status","mode","result"])
    audit(user,tenant,"agent.completed",run.pk,{"mode":mode})
    return run

def render(user,tenant,run,metrics,kind,scope_id,start,end,language,published):
    # Re-authorize on replay and after provider activity, never trust stored data
    # or model output as permission. Source IDs/lineage are not returned to agents.
    authorize_run(user,tenant,run.profile.code,metrics,kind,scope_id,start,end)
    if len(run.snapshot_ids)!=len(metrics):
        raise Conflict("Run snapshot integrity failure")
    cards=[]
    for code,pk in zip(metrics,run.snapshot_ids):
        if pk is None:
            c=empty_card(DEFINITIONS[code],kind,scope_id,start,end)
        else:
            snap=get_snapshot(user,tenant,pk)
            if (snap.definition.code,snap.scope_kind,snap.scope_id,snap.start,snap.end)!=(code,kind,scope_id,start,end):
                raise Conflict("Run citation mismatch")
            c=card(snap)
            if published and c["publication"] not in ("published","superseded"):
                raise Conflict("Publication citation mismatch")
        cards.append(c)
    focus=valid_focus(statuses(cards))
    # Stored hosted selection is accepted only while still compatible with
    # current freshness; no free-form text or figures are ever rendered.
    mode=run.mode if run.result.get("focus")==focus else "local_rules"
    return {"run_id":run.pk,"agent":run.profile.code,"agent_version":run.profile.version,
            "mode":mode,"verified_erp_data":cards,"interpretation":MESSAGES[language][focus],
            "actions_taken":[]}

def run_agent(user,tenant,agent,metrics,kind,scope_id,start,end,key,language,published=False,provider=None):
    profile=authorize_run(user,tenant,agent,metrics,kind,scope_id,start,end)
    run,new=reserve(user,tenant,profile,metrics,kind,scope_id,start,end,key,language,published)
    if new:
        # Network, if explicitly enabled in server configuration, is outside the
        # tenant reservation transaction. Quota is charged before provider call.
        focus,mode=choose(run.result["statuses"],language,provider=provider)
        run=finish(user,tenant,run.pk,focus,mode)
    return render(user,tenant,run,metrics,kind,scope_id,start,end,language,published)
