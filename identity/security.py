import hashlib
import secrets
from datetime import timedelta
from django.utils import timezone
from .models import AccessToken, Membership

def mint_token(user, tenant):
    raw = secrets.token_urlsafe(48)
    AccessToken.objects.create(user=user, tenant=tenant, token_hash=hashlib.sha256(raw.encode()).hexdigest(), expires_at=timezone.now() + timedelta(minutes=15))
    return raw

def authorize(user, tenant, resource, action):
    return Membership.objects.filter(tenant=tenant, user=user, active=True, role__tenant=tenant, role__grants__tenant=tenant, role__grants__resource=resource, role__grants__action=action).exists()
