import hashlib
import json
import uuid
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as ModelValidationError
from django.db import transaction
from django.db.models import Q, Max
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError, APIException
from identity.models import Tenant, Membership, AuditEvent
from identity.security import authorize
from .calendar import business_due, outcome, sla_percent
from .models import Policy, Ticket, Event, Timer, AccessGrant, Failure, OpsEvidence

RESOURCE = "supportdesk"
ACTIONS = ("create", "read_all", "operate", "validate", "policy",
           "grant_request", "grant_approve", "failure_report",
           "ops_submit", "ops_review", "ops_read", "metrics")

class Conflict(APIException):
    status_code = 409
    default_detail = "Conflicting retry or state"

def allowed(user, tenant, action):
    return bool(user.is_authenticated and user.is_active and tenant.active
                and authorize(user, tenant, RESOURCE, action))

def require(user, tenant, action):
    if not allowed(user, tenant, action):
        raise PermissionDenied("Support permission required")

def member(user, tenant):
    return bool(user.is_authenticated and user.is_active and tenant.active and
        Membership.objects.filter(user=user, tenant=tenant, active=True,
                                  role__tenant=tenant).exists())

def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str,
        separators=(",", ":")).encode()).hexdigest()

def same(obj, digest, actor_field, user):
    if obj.fingerprint != digest or getattr(obj, actor_field) != user.pk:
        raise Conflict()
    return obj

def audit(user, tenant, action, target, details=None):
    AuditEvent.objects.create(tenant=tenant, actor=user, action="support."+action,
        target=str(target), details=details or {})

def event(ticket, kind, actor=None, note=""):
    return Event.objects.create(ticket=ticket, kind=kind, actor=actor, note=note)

def lookup(qs):
    obj = qs.first()
    if obj is None:
        raise NotFound("Unknown resource")
    return obj

def tenant_lock(tenant):
    return lookup(Tenant.objects.select_for_update().filter(pk=tenant.pk, active=True))

def member_user(tenant, pk):
    obj = get_user_model().objects.filter(pk=pk, is_active=True).first()
    if obj is None or not member(obj, tenant):
        raise ValidationError("Active tenant membership required")
    return obj

@transaction.atomic
def create_policy(user, tenant, **data):
    require(user, tenant, "policy")
    tenant_lock(tenant)
    version = (Policy.objects.filter(tenant=tenant, priority=data["priority"])
               .aggregate(v=Max("version"))["v"] or 0) + 1
    obj = Policy(tenant=tenant, version=version, created_by=user, **data)
    try:
        obj.full_clean()
    except ModelValidationError as exc:
        raise ValidationError(exc.message_dict) from exc
    # Check the complete calendar horizon before accepting the policy.
    due(obj, timezone.now(), obj.resolution_minutes + obj.escalation_minutes)
    obj.save()
    audit(user, tenant, "policy.created", obj.pk, {"version": version})
    return obj

def due(policy, start, minutes):
    try:
        return business_due(start, minutes, policy.weekdays, policy.open_minute,
                            policy.close_minute, policy.holidays)
    except (ValueError, OverflowError) as exc:
        raise ValidationError(str(exc)) from exc

def visible(user, tenant):
    if not member(user, tenant):
        raise PermissionDenied("Tenant membership required")
    base = Ticket.objects.filter(tenant=tenant)
    if allowed(user, tenant, "read_all"):
        return base
    now = timezone.now()
    # Grants only provide access to the named ticket, never any other ERP resource.
    return base.filter(Q(requester=user) | Q(assignee=user) |
         Q(grants__grantee=user, grants__approved_at__isnull=False,
           grants__revoked_at__isnull=True, grants__expires_at__gt=now)).distinct()

def ticket_detail(user, tenant, pk):
    obj = lookup(visible(user, tenant).filter(pk=pk))
    audit(user, tenant, "ticket.read", obj.pk)
    return obj

def make_ticket(user, tenant, key, category, priority, title, description):
    digest = fingerprint(dict(category=category, priority=priority, title=title,
                              description=description))
    old = Ticket.objects.filter(tenant=tenant, key=key).first()
    if old:
        return same(old, digest, "requester_id", user)
    policy = Policy.objects.filter(tenant=tenant, priority=priority).order_by("-version").first()
    if policy is None:
        raise ValidationError("Configure SLA policy for this priority first")
    now = timezone.now()
    obj = Ticket.objects.create(tenant=tenant, key=key, fingerprint=digest,
        policy=policy, requester=user, category=category, priority=priority,
        title=title, description=description, opened_at=now,
        response_due=due(policy, now, policy.response_minutes),
        resolution_due=due(policy, now, policy.resolution_minutes))
    for metric, minutes in (("response", policy.response_minutes),
                            ("resolution", policy.resolution_minutes)):
        for rung, target in (
                ("warning", max(1, (minutes * policy.warning_percent + 99)//100)),
                ("breach", minutes),
                ("escalation", minutes + policy.escalation_minutes)):
            Timer.objects.create(ticket=obj, metric=metric, rung=rung,
                                due=due(policy, now, target))
    event(obj, "opened", user)
    audit(user, tenant, "ticket.created", obj.pk)
    return obj

@transaction.atomic
def create_ticket(user, tenant, **data):
    require(user, tenant, "create")
    tenant_lock(tenant)
    return make_ticket(user, tenant, **data)

@transaction.atomic
def advance(user, tenant, pk, action, note, assignee=None):
    if not member(user, tenant):
        raise PermissionDenied("Membership required")
    obj = lookup(Ticket.objects.select_for_update().filter(tenant=tenant, pk=pk))
    if action == "validate":
        if obj.requester_id != user.pk:
            require(user, tenant, "validate")
        if obj.resolved_by_id == user.pk:
            raise PermissionDenied("Resolver cannot validate own work")
    else:
        require(user, tenant, "operate")
        if action != "triage" and obj.assignee_id != user.pk:
            raise PermissionDenied("Assigned engineer required")
    transitions = {
        "triage": ("new", "triaged"), "start": ("triaged", "in_progress"),
        "resolve": ("in_progress", "resolved"), "validate": ("resolved", "validated"),
        "close": ("validated", "closed")}
    if action not in transitions or obj.state != transitions[action][0]:
        raise Conflict("Invalid ticket transition")
    now = timezone.now()
    if action == "triage":
        if not assignee:
            raise ValidationError("Assignee required")
        engineer = member_user(tenant, assignee)
        require(engineer, tenant, "operate")
        obj.assignee = engineer
        obj.responded_at = now
    elif assignee is not None:
        raise ValidationError("Assignee only allowed at triage")
    if action == "resolve":
        obj.resolved_at = now
        obj.resolved_by = user
    elif action == "validate":
        obj.validated_at = now
    elif action == "close":
        obj.closed_at = now
        # Closing a ticket revokes all of its outstanding scoped grants.
        obj.grants.filter(revoked_at__isnull=True).update(revoked_at=now)
    obj.state = transitions[action][1]
    obj.save()
    event(obj, action, user, note)
    audit(user, tenant, "ticket."+action, obj.pk)
    return obj

@transaction.atomic
def request_grant(user, tenant, pk, grantee, reason, minutes):
    require(user, tenant, "grant_request")
    obj = lookup(Ticket.objects.select_for_update().filter(tenant=tenant, pk=pk))
    if obj.state == "closed":
        raise Conflict("Closed ticket")
    target = member_user(tenant, grantee)
    if not 1 <= minutes <= 480:
        raise ValidationError("Duration must be one to 480 minutes")
    grant = AccessGrant.objects.create(ticket=obj, grantee=target, requester=user,
                                      reason=reason, minutes=minutes)
    event(obj, "grant_requested", user, str(grant.pk))
    audit(user, tenant, "grant.requested", grant.pk)
    return grant

@transaction.atomic
def decide_grant(user, tenant, pk, action):
    require(user, tenant, "grant_approve")
    # Consistent ordering: ticket, then grant. Closing also locks ticket first.
    ref = lookup(AccessGrant.objects.filter(ticket__tenant=tenant, pk=pk))
    ticket = lookup(Ticket.objects.select_for_update().filter(pk=ref.ticket_id, tenant=tenant))
    grant = lookup(AccessGrant.objects.select_for_update().filter(pk=pk, ticket=ticket))
    now = timezone.now()
    if action == "approve":
        if user.pk in (grant.requester_id, grant.grantee_id):
            raise PermissionDenied("Independent approver required")
        if grant.approved_at or grant.revoked_at or ticket.state == "closed":
            raise Conflict()
        if now > grant.created_at + timedelta(hours=24):
            raise Conflict("Grant request expired")
        member_user(tenant, grant.grantee_id)
        grant.approver = user
        grant.approved_at = now
        grant.expires_at = now + timedelta(minutes=grant.minutes)
    elif action == "revoke":
        if grant.revoked_at:
            return grant
        grant.revoked_at = now
    else:
        raise ValidationError("Unknown grant action")
    grant.save()
    event(ticket, "grant_"+action, user, str(grant.pk))
    audit(user, tenant, "grant."+action, grant.pk)
    return grant

@transaction.atomic
def sweep_ticket(pk, now):
    # The worker has no arbitrary data API: it only processes persisted due timers.
    ticket = Ticket.objects.select_for_update(skip_locked=True).filter(pk=pk).first()
    if ticket is None:
        return 0
    count = 0
    for timer in ticket.timers.select_for_update().filter(
            handled_at__isnull=True, due__lt=now).order_by("due","id"):
        completed = ticket.responded_at if timer.metric == "response" else ticket.resolved_at
        timer.emitted = completed is None or completed > timer.due
        if timer.emitted:
            event(ticket, "sla_"+timer.metric+"_"+timer.rung,
                  note="Due "+timer.due.isoformat())
            count += 1
        timer.handled_at = now
        timer.save(update_fields=["emitted","handled_at"])
    return count

def sweep(limit=500):
    now = timezone.now()
    ids = list(Timer.objects.filter(handled_at__isnull=True, due__lt=now)
               .order_by("ticket_id").values_list("ticket_id",flat=True).distinct()[:limit])
    return sum(sweep_ticket(pk, now) for pk in ids)

@transaction.atomic
def report_failure(user, tenant, key, source, component, error_code):
    require(user, tenant, "failure_report")
    tenant_lock(tenant)
    digest = fingerprint(dict(source=source, component=component, error_code=error_code))
    old = Failure.objects.filter(tenant=tenant, key=key).first()
    if old:
        return same(old, digest, "reporter_id", user)
    now = timezone.now()
    # Pilot rule: third identical error within 30 minutes, one open ticket per
    # source/component/error. A fixed policy is deliberate, documented below.
    recent = Failure.objects.filter(tenant=tenant, source=source, component=component,
                 error_code=error_code, reported_at__gte=now-timedelta(minutes=30))
    existing = Ticket.objects.filter(tenant=tenant, failure__source=source,
               failure__component=component, failure__error_code=error_code
               ).exclude(state="closed").order_by("-pk").first()
    ticket = existing
    if ticket is None and recent.count() >= 2:
        ticket = make_ticket(user, tenant, uuid.uuid4(), source, "P2",
            "Repeated "+source+" failure",
            "Component "+component+"; error "+error_code)
        event(ticket, "auto_escalation", user)
    obj = Failure.objects.create(tenant=tenant,key=key,fingerprint=digest,
        source=source,component=component,error_code=error_code,reporter=user,
        reported_at=now,ticket=ticket)
    audit(user,tenant,"failure.reported",obj.pk)
    return obj

@transaction.atomic
def submit_evidence(user, tenant, key, **data):
    require(user,tenant,"ops_submit")
    tenant_lock(tenant)
    digest = fingerprint(data)
    old = OpsEvidence.objects.filter(tenant=tenant,key=key).first()
    if old:
        return same(old,digest,"maker_id",user)
    obj = OpsEvidence.objects.create(tenant=tenant,key=key,fingerprint=digest,maker=user,**data)
    audit(user,tenant,"ops.submitted",obj.pk)
    return obj

@transaction.atomic
def review_evidence(user, tenant, pk, accepted, note):
    require(user,tenant,"ops_review")
    obj = lookup(OpsEvidence.objects.select_for_update().filter(tenant=tenant,pk=pk))
    if obj.maker_id == user.pk:
        raise PermissionDenied("Independent reviewer required")
    if obj.reviewed_at:
        raise Conflict("Already reviewed")
    obj.reviewer = user
    obj.reviewed_at = timezone.now()
    obj.accepted = accepted
    obj.review_note = note
    obj.save(update_fields=["reviewer","reviewed_at","accepted","review_note"])
    audit(user,tenant,"ops.reviewed",obj.pk,{"accepted":accepted})
    return obj

def metrics(user, tenant, start, end):
    require(user,tenant,"metrics")
    now = timezone.now()
    qs = Ticket.objects.filter(tenant=tenant,opened_at__gte=start,opened_at__lt=end)
    counters = {metric: {state:0 for state in ("met","pending","breached")}
                for metric in ("response","resolution")}
    count = open_count = 0
    response_time = resolution_time = 0.0
    responded = resolved = 0
    for obj in qs.iterator(chunk_size=1000):
        count += 1
        open_count += obj.state != "closed"
        for metric, complete in (("response",obj.responded_at),("resolution",obj.resolved_at)):
            status = outcome(getattr(obj,metric+"_due"),complete,now)
            counters[metric][status] += 1
        if obj.responded_at:
            responded += 1
            response_time += (obj.responded_at-obj.opened_at).total_seconds()/60
        if obj.resolved_at:
            resolved += 1
            resolution_time += (obj.resolved_at-obj.opened_at).total_seconds()/60
    for metric in counters.values():
        metric["attainment_percent"] = sla_percent(metric["met"],metric["breached"])
    return {"as_of":now,"tickets":count,"open_tickets":open_count,
            "sla":counters,"mean_response_elapsed_minutes":round(response_time/responded,2) if responded else None,
            "mean_resolution_elapsed_minutes":round(resolution_time/resolved,2) if resolved else None,
            "sync_failures":Failure.objects.filter(tenant=tenant,source="sync",reported_at__gte=start,reported_at__lt=end).count(),
            "integration_failures":Failure.objects.filter(tenant=tenant,source="integration",reported_at__gte=start,reported_at__lt=end).count()}
