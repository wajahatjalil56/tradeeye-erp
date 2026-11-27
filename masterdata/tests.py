from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from identity.models import AuditEvent, Membership, Role, RolePermission, Tenant
from identity.security import mint_token

from .models import Brand, Category, Unit


class MasterTests(TestCase):
    def setUp(self):
        self.a = Tenant.objects.create(name="A", slug="a")
        self.b = Tenant.objects.create(name="B", slug="b")
        self.user = get_user_model().objects.create_user(username="tester", password="SyntheticPass123!")
        self.role = Role.objects.create(tenant=self.a, code="master", name="Master")
        Membership.objects.create(tenant=self.a, user=self.user, role=self.role)
        for resource in ("category", "product", "pricelist"):
            for action in ("read", "create"):
                RolePermission.objects.create(
                    tenant=self.a, role=self.role, resource=f"master.{resource}", action=action,
                )
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(self.user, self.a)}")
        self.url = reverse("category-list")

    def test_create_and_audit(self):
        response = self.client.post(self.url, {"code": "food", "name": "Food"}, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        category = Category.objects.get(pk=response.data["id"])
        self.assertEqual(category.tenant, self.a)
        audit = AuditEvent.objects.get(action="master.category.create", target=str(category.pk))
        self.assertEqual(audit.tenant, self.a)
        self.assertEqual(audit.actor, self.user)
        self.assertEqual(audit.details, {"code": "food"})

    def test_isolation(self):
        other = Category.objects.create(tenant=self.b, code="food", name="Other")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["count"], 0)
        self.assertEqual(self.client.get(reverse("category-detail", args=[other.pk])).status_code, 404)

    def test_duplicate(self):
        Category.objects.create(tenant=self.a, code="food", name="Food")
        response = self.client.post(self.url, {"code": "food", "name": "Duplicate"}, format="json")
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("code", response.data)

    def test_permission(self):
        self.assertEqual(self.client.get(reverse("supplier-list")).status_code, 403)

    def test_cross_tenant_relation(self):
        category = Category.objects.create(tenant=self.b, code="food", name="Food")
        brand = Brand.objects.create(tenant=self.a, code="brand", name="Brand")
        unit = Unit.objects.create(tenant=self.a, code="piece", name="Piece")
        response = self.client.post(
            reverse("product-list"),
            {"code": "sku", "name": "SKU", "category": category.pk, "brand": brand.pk, "unit": unit.pk},
            format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("category", response.data)

    def test_invalid_dates(self):
        response = self.client.post(
            reverse("pricelist-list"),
            {
                "code": "retail",
                "name": "Retail",
                "version": 1,
                "valid_from": "2026-12-31",
                "valid_to": "2026-01-01",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("valid_to", response.data)
