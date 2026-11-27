import hashlib
from django.utils import timezone
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from .models import AccessToken, Membership

class TenantBearerAuthentication(BaseAuthentication):
    def authenticate(self, request):
        header = request.headers.get("Authorization", "")
        if not header:
            return None
        parts = header.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            raise AuthenticationFailed("Invalid authorization header")
        digest = hashlib.sha256(parts[1].encode()).hexdigest()
        token = AccessToken.objects.select_related("user", "tenant").filter(token_hash=digest, revoked_at__isnull=True, expires_at__gt=timezone.now(), tenant__active=True, user__is_active=True).first()
        if token is None or not Membership.objects.filter(tenant=token.tenant, user=token.user, active=True).exists():
            raise AuthenticationFailed("Invalid or expired token")
        request.tenant = token.tenant
        request.access_token = token
        return (token.user, token)