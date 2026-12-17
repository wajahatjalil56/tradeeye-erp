from django.apps import apps
from rest_framework.exceptions import PermissionDenied, ValidationError
from identity.models import Membership
from identity.security import authorize
from .models import ScopeGrant
from .registry import DEFINITIONS

RESOURCE="intelligence"

def allowed(user,tenant,action):
    return bool(user.is_authenticated and user.is_active and tenant.active and
                authorize(user,tenant,RESOURCE,action))

def require(user,tenant,action):
    if not allowed(user,tenant,action):
        raise PermissionDenied("Intelligence permission required")

def member(user,tenant):
    return bool(user.is_authenticated and user.is_active and tenant.active and
        Membership.objects.filter(tenant=tenant,user=user,role__tenant=tenant,active=True).exists())

def validate_scope(tenant,kind,scope_id):
    if kind=="tenant" and scope_id==0:
        return
    if kind=="tenant" or type(scope_id) is not int or scope_id<=0:
        raise ValidationError("Invalid exact scope")
    mapping={"entity":("identity","LegalEntity"),"territory":("masterdata","Territory"),
             "distributor":("masterdata","Distributor"),"outlet":("masterdata","Outlet"),
             "warehouse":("masterdata","Warehouse"),"campaign":("marketing","Campaign")}
    if kind not in mapping:
        raise ValidationError("Unknown scope")
    try:
        model=apps.get_model(*mapping[kind])
    except LookupError as exc:
        raise ValidationError("Scope model unavailable") from exc
    if not model.objects.filter(tenant=tenant,pk=scope_id).exists():
        # Do not distinguish non-existent IDs and IDs belonging to another tenant.
        raise PermissionDenied("Scope unavailable")

def require_scope(user,tenant,kind,scope_id):
    if not member(user,tenant):
        raise PermissionDenied("Active tenant membership required")
    if not ScopeGrant.objects.filter(tenant=tenant,user=user,kind=kind,scope_id=scope_id,active=True).exists():
        raise PermissionDenied("Explicit exact-scope grant required")
    validate_scope(tenant,kind,scope_id)

def metric_access(user,tenant,code,kind,scope_id):
    definition=DEFINITIONS.get(code)
    if definition is None or definition.status!="available" or kind not in definition.scopes:
        raise PermissionDenied("Metric or scope unavailable")
    require(user,tenant,"read_"+code)
    require_scope(user,tenant,kind,scope_id)
    if definition.sensitivity in ("financial","personal_aggregate"):
        require(user,tenant,"sensitive_aggregate")
    return definition
