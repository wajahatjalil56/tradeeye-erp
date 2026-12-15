from django.db import transaction
from django.db.models import F
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.generics import get_object_or_404

from identity.models import AuditEvent, LegalEntity, Membership
from identity.security import authorize

from .models import Campaign, EntityAccess, ProjectAccess


def require(user, tenant, action):
    if not authorize(user, tenant, "marketing", action):
        raise PermissionDenied("Marketing permission required.")


def entity_access(user, tenant):
    return EntityAccess.objects.filter(
        entity__tenant=tenant, member__tenant=tenant, member__active=True, member__user=user,
    )


def accessible_campaigns(user, tenant):
    return Campaign.objects.filter(
        tenant=tenant, entity__tenant=tenant, access__grant__in=entity_access(user, tenant),
        access__grant__entity_id=F("entity_id"),
    )


def campaign_for(user, tenant, pk, *, lock=False):
    rows = accessible_campaigns(user, tenant)
    if lock:
        rows = rows.select_for_update(of=("self",))
    return get_object_or_404(rows, pk=pk)


def require_entity(user, tenant, entity):
    grant = entity_access(user, tenant).filter(entity_id=entity).first()
    if grant is None:
        raise NotFound("Unknown or inaccessible legal entity.")
    return grant


def audit_assignment(user, tenant, resource, target, member, enabled):
    verb = "grant" if enabled else "revoke"
    AuditEvent.objects.create(
        actor=user, tenant=tenant, action=f"marketing.{resource}.{verb}", target=str(target),
        details={"member": member},
    )


@transaction.atomic
def set_entity_access(user, tenant, entity, member, enabled):
    require(user, tenant, "manage_entity_access")
    target = get_object_or_404(LegalEntity, pk=entity, tenant=tenant)
    membership = get_object_or_404(Membership.objects.select_for_update(), pk=member, tenant=tenant)
    if enabled:
        _, changed = EntityAccess.objects.get_or_create(entity=target, member=membership)
    else:
        changed, _ = EntityAccess.objects.filter(entity=target, member=membership).delete()
    if changed:
        audit_assignment(user, tenant, "entity_access", target.pk, member, enabled)
    return {"entity": entity, "member": member, "enabled": enabled}


@transaction.atomic
def set_project_access(user, tenant, pk, member, enabled):
    require(user, tenant, "manage_project_access")
    if authorize(user, tenant, "marketing", "manage_entity_access"):
        # Entity access administrators with their own entity grant can recover an unassigned project.
        entities = entity_access(user, tenant).values("entity_id")
        campaign = get_object_or_404(
            Campaign.objects.select_for_update(of=("self",)), pk=pk, tenant=tenant, entity_id__in=entities,
        )
    else:
        campaign = campaign_for(user, tenant, pk, lock=True)
    grant = get_object_or_404(
        EntityAccess.objects.select_for_update(of=("self",)),
        entity=campaign.entity, member_id=member, member__tenant=tenant, member__active=True,
    )
    if enabled:
        _, changed = ProjectAccess.objects.get_or_create(campaign=campaign, grant=grant)
    else:
        changed, _ = ProjectAccess.objects.filter(campaign=campaign, grant=grant).delete()
    if changed:
        audit_assignment(user, tenant, "project_access", campaign.pk, member, enabled)
    return {"campaign": pk, "member": member, "enabled": enabled}
