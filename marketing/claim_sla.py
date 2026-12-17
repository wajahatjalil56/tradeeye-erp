from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404

from finance.services import audit
from identity.models import Role

from .models import ClaimSLATimer
from .scope import campaign_for, require
from .services import independent


def business_deadline(policy, started_at, minutes):
    zone = timezone.get_default_timezone()
    cursor = started_at.astimezone(zone)
    day = cursor.date()
    remaining = timedelta(minutes=minutes)
    holidays = set(policy.holidays)
    while True:
        if day.weekday() in policy.weekdays and day.isoformat() not in holidays:
            start = max(cursor, datetime.combine(day, policy.work_start, tzinfo=zone))
            end = datetime.combine(day, policy.work_end, tzinfo=zone)
            if start < end:
                available = end - start
                if available >= remaining:
                    return start + remaining
                remaining -= available
        day += timedelta(days=1)


def start_timer(claim, policy, stage, now):
    minutes = policy.review_minutes if stage == ClaimSLATimer.Stage.REVIEW else policy.approval_minutes
    return ClaimSLATimer.objects.create(
        claim=claim, policy=policy, stage=stage, started_at=now,
        due_at=business_deadline(policy, now, minutes),
    )


@transaction.atomic
def configure(user, tenant, pk, escalation_role, holidays, **settings):
    require(user, tenant, "claim_sla_configure")
    campaign = campaign_for(user, tenant, pk, lock=True)
    role = get_object_or_404(Role, pk=escalation_role, tenant=tenant)
    previous = campaign.claim_sla_policies.order_by("-version").first()
    settings["weekdays"] = sorted(settings["weekdays"])
    holidays = sorted({day.isoformat() for day in holidays})
    if previous and (
        previous.escalation_role_id == role.pk and previous.holidays == holidays
        and all(getattr(previous, name) == value for name, value in settings.items())
    ):
        return previous
    policy = campaign.claim_sla_policies.create(
        version=previous.version + 1 if previous else 1,
        escalation_role=role, holidays=holidays, **settings,
    )
    if previous is None:
        now = timezone.now()
        for claim in campaign.claims.filter(open_item__isnull=True, cancelled_at__isnull=True):
            start_timer(claim, policy, ClaimSLATimer.Stage.REVIEW, now)
    audit(user, tenant, "marketing.claim_sla.configure", policy)
    return policy


def on_submit(claim):
    policy = claim.campaign.claim_sla_policies.order_by("-version").first()
    if policy is None:
        raise ValidationError("Configure a claim SLA policy before submitting claims.")
    start_timer(claim, policy, ClaimSLATimer.Stage.REVIEW, timezone.now())


def finish_timer(timer, now, actor=None):
    if now > timer.due_at and timer.escalated_at is None:
        timer.escalated_at = now
    if actor is None:
        timer.cancelled_at = now
    else:
        timer.completed_at = now
        timer.completed_by = actor
    timer.save(update_fields=["escalated_at", "cancelled_at", "completed_at", "completed_by"])


@transaction.atomic
def review(user, tenant, pk):
    from .claims import locked_claim

    require(user, tenant, "claim_review")
    claim = locked_claim(user, tenant, pk)
    independent(user, claim)
    timer = claim.sla_timers.select_for_update(of=("self",)).select_related("policy").filter(
        stage=ClaimSLATimer.Stage.REVIEW,
    ).first()
    if claim.cancelled_at or timer is None:
        raise ValidationError("An active claim review timer is required.")
    if timer.completed_at is None:
        now = timezone.now()
        finish_timer(timer, now, user)
        start_timer(claim, timer.policy, ClaimSLATimer.Stage.APPROVAL, now)
        audit(user, tenant, "marketing.claim.review", claim)
    return claim


def approval_timer(claim):
    timer = claim.sla_timers.select_for_update().filter(stage=ClaimSLATimer.Stage.APPROVAL).first()
    if timer is None:
        raise ValidationError("Complete claim review before approval and posting.")
    return timer


def on_cancel(claim, now):
    timers = claim.sla_timers.select_for_update().filter(completed_at__isnull=True, cancelled_at__isnull=True)
    for timer in timers:
        finish_timer(timer, now)


@transaction.atomic
def sweep():
    now = timezone.now()
    timers = list(ClaimSLATimer.objects.select_for_update(skip_locked=True).filter(
        due_at__lt=now, completed_at__isnull=True, cancelled_at__isnull=True, escalated_at__isnull=True,
    ).order_by("due_at", "pk")[:500])
    for timer in timers:
        timer.escalated_at = now
    return ClaimSLATimer.objects.bulk_update(timers, ["escalated_at"])


def describe(timer, now):
    ended = timer.completed_at or timer.cancelled_at or now
    breached = ended > timer.due_at
    if timer.cancelled_at:
        status = "cancelled"
    elif breached:
        status = "breached"
    elif timer.completed_at:
        status = "met"
    else:
        status = "pending"
    return {
        "stage": timer.stage, "policy_version": timer.policy.version, "started_at": timer.started_at,
        "due_at": timer.due_at, "completed_at": timer.completed_at, "completed_by": timer.completed_by_id,
        "cancelled_at": timer.cancelled_at, "breached_at": timer.due_at if breached else None,
        "escalated_at": timer.escalated_at, "escalation_role": timer.policy.escalation_role_id, "status": status,
    }
