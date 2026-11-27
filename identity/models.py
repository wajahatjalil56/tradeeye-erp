import uuid
from django.conf import settings
from django.db import models
from django.db.models import Q

class Tenant(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200)
    slug = models.SlugField(unique=True)
    active = models.BooleanField(default=True)
    def __str__(self):
        return self.name

class LegalEntity(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT)
    name = models.CharField(max_length=200)
    code = models.CharField(max_length=32)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "code"], name="unique_entity_code_per_tenant")]

class OrgUnit(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT)
    name = models.CharField(max_length=200)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT)
    def clean(self):
        from django.core.exceptions import ValidationError
        if self.parent_id and self.parent.tenant_id != self.tenant_id:
            raise ValidationError("Parent org unit belongs to another tenant")

class Role(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT)
    code = models.SlugField()
    name = models.CharField(max_length=100)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "code"], name="unique_role_per_tenant")]

class RolePermission(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT)
    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name="grants")
    resource = models.CharField(max_length=64)
    action = models.CharField(max_length=64)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "role", "resource", "action"], name="unique_role_grant")]

class Membership(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    role = models.ForeignKey(Role, on_delete=models.PROTECT)
    org_unit = models.ForeignKey(OrgUnit, on_delete=models.PROTECT, null=True, blank=True)
    active = models.BooleanField(default=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "user"], name="unique_membership_per_tenant")]

class AccessToken(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)

class AuditEvent(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=100)
    target = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)
    details = models.JSONField(default=dict)
    class Meta:
        ordering = ["-created_at"]