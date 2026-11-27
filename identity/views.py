from django.contrib.auth import authenticate
from django.db import transaction
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework import status
from .models import Tenant, Membership, Role, AuditEvent
from .security import mint_token, authorize

class LoginView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    def post(self, request):
        username = request.data.get("username", "")
        password = request.data.get("password", "")
        tenant_slug = request.data.get("tenant", "")
        user = authenticate(request, username=username, password=password)
        if user is None:
            return Response({"detail": "Invalid credentials or tenant"}, status=401)
        tenant = Tenant.objects.filter(slug=tenant_slug, active=True).first()
        if tenant is None or not Membership.objects.filter(tenant=tenant, user=user, active=True).exists():
            return Response({"detail": "Invalid credentials or tenant"}, status=401)
        token = mint_token(user, tenant)
        AuditEvent.objects.create(tenant=tenant, actor=user, action="auth.login", target=str(user.pk))
        return Response({"access_token": token, "token_type": "Bearer", "expires_in": 900})

class LogoutView(APIView):
    def post(self, request):
        request.access_token.revoked_at = timezone.now()
        request.access_token.save(update_fields=["revoked_at"])
        AuditEvent.objects.create(tenant=request.tenant, actor=request.user, action="auth.logout", target=str(request.user.pk))
        return Response({"status": "revoked"})

class MeView(APIView):
    def get(self, request):
        membership = Membership.objects.select_related("role").get(tenant=request.tenant, user=request.user, active=True)
        return Response({"id": request.user.pk, "username": request.user.get_username(), "tenant": str(request.tenant.id), "tenant_name": request.tenant.name, "role": membership.role.code})

class MembersView(APIView):
    def get(self, request):
        if not authorize(request.user, request.tenant, "membership", "read"):
            return Response({"detail": "Forbidden"}, status=403)
        rows = Membership.objects.filter(tenant=request.tenant, active=True).select_related("user", "role").order_by("user__username")
        return Response([{"id": m.pk, "username": m.user.username, "role": m.role.code} for m in rows])

class RoleView(APIView):
    def get(self, request):
        if not authorize(request.user, request.tenant, "role", "read"):
            return Response({"detail": "Forbidden"}, status=403)
        return Response([{"code": r.code, "name": r.name} for r in Role.objects.filter(tenant=request.tenant).order_by("code")])