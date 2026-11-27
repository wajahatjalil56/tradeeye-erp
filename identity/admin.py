from django.contrib import admin
from .models import Tenant, LegalEntity, OrgUnit, Role, RolePermission, Membership, AccessToken, AuditEvent
for model in (Tenant, LegalEntity, OrgUnit, Role, RolePermission, Membership, AccessToken, AuditEvent):
    admin.site.register(model)