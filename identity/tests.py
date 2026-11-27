from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient
from .models import Tenant, Role, RolePermission, Membership

class IdentityTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.alice = User.objects.create_user(username="alice", password="StrongPassphrase123!")
        self.bob = User.objects.create_user(username="bob", password="StrongPassphrase123!")
        self.a = Tenant.objects.create(name="Company A", slug="company-a")
        self.b = Tenant.objects.create(name="Company B", slug="company-b")
        self.ra = Role.objects.create(tenant=self.a, code="admin", name="Admin")
        self.rb = Role.objects.create(tenant=self.b, code="viewer", name="Viewer")
        Membership.objects.create(tenant=self.a, user=self.alice, role=self.ra)
        Membership.objects.create(tenant=self.b, user=self.bob, role=self.rb)
        RolePermission.objects.create(tenant=self.a, role=self.ra, resource="membership", action="read")
        RolePermission.objects.create(tenant=self.a, role=self.ra, resource="role", action="read")
        self.client = APIClient()

    def login(self, username, tenant):
        return self.client.post(reverse("login"), {"username": username, "password": "StrongPassphrase123!", "tenant": tenant}, format="json")

    def test_login_and_me(self):
        result = self.login("alice", "company-a")
        self.assertEqual(result.status_code, 200)
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + result.data["access_token"])
        self.assertEqual(self.client.get(reverse("me")).data["tenant"], str(self.a.pk))

    def test_wrong_tenant_denied(self):
        self.assertEqual(self.login("alice", "company-b").status_code, 401)

    def test_tenant_scoped_members(self):
        result = self.login("alice", "company-a")
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + result.data["access_token"])
        response = self.client.get(reverse("members"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["username"] for row in response.data], ["alice"])

    def test_role_permission_enforced(self):
        result = self.login("bob", "company-b")
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + result.data["access_token"])
        self.assertEqual(self.client.get(reverse("members")).status_code, 403)

    def test_logout_revokes_token(self):
        result = self.login("alice", "company-a")
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + result.data["access_token"])
        self.assertEqual(self.client.post(reverse("logout")).status_code, 200)
        self.assertEqual(self.client.get(reverse("me")).status_code, 403)