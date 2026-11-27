from datetime import timedelta
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from identity.models import AuditEvent, LegalEntity, Membership, Role, RolePermission, Tenant
from identity.security import mint_token
from masterdata.models import (
    Brand,
    Category,
    Customer,
    Distributor,
    Outlet,
    PriceLine,
    PriceList,
    Product,
    Territory,
    Unit,
)

from .models import Order, Scheme


class SalesTests(TestCase):
    client_class = APIClient

    def setUp(self):
        self.tenant = Tenant.objects.create(name="A", slug="a")
        self.other_tenant = Tenant.objects.create(name="B", slug="b")
        self.role = Role.objects.create(tenant=self.tenant, code="sales", name="Sales")
        self.maker = get_user_model().objects.create_user(username="maker")
        self.checker = get_user_model().objects.create_user(username="checker")

        for user in (self.maker, self.checker):
            Membership.objects.create(tenant=self.tenant, user=user, role=self.role)

        for action in ("create", "read", "read_all", "review"):
            RolePermission.objects.create(
                tenant=self.tenant, role=self.role, resource="sales.order", action=action
            )

        self.authenticate(self.maker)

        def master(model, code, **fields):
            return model.objects.create(
                tenant=self.tenant, code=code, name=code, **fields
            )

        product = master(
            Product,
            "sku",
            category=master(Category, "food"),
            brand=master(Brand, "brand"),
            unit=master(Unit, "piece"),
        )
        distributor = master(Distributor, "dist")
        today = timezone.localdate()
        price_list = master(
            PriceList,
            "retail",
            version=1,
            valid_from=today,
            valid_to=today + timedelta(days=1),
        )
        master(PriceLine, "line", price_list=price_list, product=product, amount="100.00")
        scheme = Scheme.objects.create(
            tenant=self.tenant,
            code="promo",
            version=1,
            product=product,
            percent=10,
            valid_from=today,
            valid_to=today,
        )
        entity = LegalEntity.objects.create(tenant=self.tenant, name="Company", code="co")
        self.url = reverse("orders-list")
        self.payload = {
            "reference": str(uuid4()),
            "kind": "primary",
            "entity": entity.pk,
            "distributor": distributor.pk,
            "price_list": price_list.pk,
            "lines": [{"product": product.pk, "quantity": 3, "scheme": scheme.pk}],
        }

    def authenticate(self, user):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(user, self.tenant)}")

    def create_order(self):
        response = self.client.post(self.url, self.payload, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        return response.data

    def test_price_and_audit(self):
        data = self.create_order()
        self.assertEqual(data["total"], "270.00")
        self.assertEqual(data["lines"][0]["discount"], "30.00")
        self.assertTrue(
            AuditEvent.objects.filter(
                tenant=self.tenant,
                actor=self.maker,
                action="sales.order.create",
                target=str(data["id"]),
            ).exists()
        )

    def test_duplicate_reference(self):
        self.create_order()
        response = self.client.post(self.url, self.payload, format="json")
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(Order.objects.count(), 1)

    def test_cross_tenant(self):
        foreign = Distributor.objects.create(
            tenant=self.other_tenant, code="foreign", name="Foreign"
        )
        self.payload["distributor"] = foreign.pk
        response = self.client.post(self.url, self.payload, format="json")
        self.assertEqual(response.status_code, 400, response.data)

    def test_review(self):
        data = self.create_order()
        url = reverse("orders-review", args=[data["id"]])
        body = {"decision": "reviewed", "reason": "Checked"}

        response = self.client.post(url, body, format="json")
        self.assertEqual(response.status_code, 403, response.data)

        self.authenticate(self.checker)

        malformed_body = self.client.post(url, [], format="json")
        self.assertEqual(malformed_body.status_code, 400, malformed_body.content)

        invalid_id_url = f"{self.url}not-an-id/review/"
        invalid_id = self.client.post(invalid_id_url, body, format="json")
        self.assertEqual(invalid_id.status_code, 404, invalid_id.content)

        response = self.client.post(url, body, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["status"], "reviewed")
        self.assertEqual(response.data["reviewer"], self.checker.pk)

        response = self.client.post(url, body, format="json")
        self.assertEqual(response.status_code, 400, response.data)

    def test_invalid_quantity(self):
        self.payload["lines"][0]["quantity"] = 0
        response = self.client.post(self.url, self.payload, format="json")
        self.assertEqual(response.status_code, 400, response.data)

    def test_confirm(self):
        data = self.create_order()
        order_id = data["id"]
        review_url = reverse("orders-review", args=[order_id])
        detail_url = reverse("orders-detail", args=[order_id])
        body = {"decision": "confirmed", "reason": "Checked"}

        response = self.client.post(review_url, body, format="json")
        self.assertEqual(response.status_code, 403, response.data)

        self.authenticate(self.checker)
        response = self.client.post(review_url, body, format="json")
        self.assertEqual(response.status_code, 403, response.data)
        self.assertEqual(self.client.get(detail_url).data["status"], "draft")

        RolePermission.objects.create(
            tenant=self.tenant, role=self.role, resource="sales.order", action="confirm"
        )
        response = self.client.post(review_url, body, format="json")
        self.assertEqual(response.status_code, 200, response.data)

        result = self.client.get(detail_url)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data["status"], "confirmed")
        self.assertEqual(result.data["reviewer"], self.checker.pk)
        self.assertTrue(
            AuditEvent.objects.filter(
                tenant=self.tenant,
                actor=self.checker,
                action="sales.order.review",
                target=str(order_id),
                details=body,
            ).exists()
        )

    def test_permission(self):
        RolePermission.objects.filter(
            role=self.role, resource="sales.order", action="create"
        ).delete()
        response = self.client.post(self.url, self.payload, format="json")
        self.assertEqual(response.status_code, 403, response.data)


    def create_outlet(self):
        customer = Customer.objects.create(
            tenant=self.tenant,
            code="customer-1",
            name="Test Customer",
        )
        territory = Territory.objects.create(
            tenant=self.tenant,
            code="territory-1",
            name="Test Territory",
        )
        return Outlet.objects.create(
            tenant=self.tenant,
            customer=customer,
            distributor_id=self.payload["distributor"],
            territory=territory,
            code="shop-1",
            name="Test Outlet",
        )

    def test_secondary_order(self): 
        outlet = self.create_outlet()
        self.payload["kind"] = "secondary"

        response = self.client.post(self.url, self.payload, format="json")
        self.assertEqual(response.status_code, 400, response.content)

        self.payload["outlet"] = outlet.pk
        order = self.create_order()
        self.assertEqual(order["kind"], "secondary")
        self.assertEqual(order["outlet"], outlet.pk)

    def assign_beat(self):
        outlet = self.create_outlet()
        member = Membership.objects.get(tenant=self.tenant, user=self.maker)
        RolePermission.objects.create(
            tenant=self.tenant,
            role=self.role,
            resource="sales.beat",
            action="create",
        )
        response = self.client.post(
            reverse("beats-list"),
            {
                "member": member.pk,
                "outlet": outlet.pk,
                "day": timezone.localdate().isoformat(),
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.data["member"], member.pk)
        self.assertEqual(response.data["outlet"], outlet.pk)
        return response.data

    def test_beat_assignment(self):
        self.assign_beat()

    def test_visit_creation(self):
        beat = self.assign_beat()
        RolePermission.objects.create(
            tenant=self.tenant,
            role=self.role,
            resource="sales.visit",
            action="create",
        )
        url = reverse("visits-list")
        body = {"beat": beat["id"], "note": "Outlet visited"}

        response = self.client.post(url, body, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.data["beat"], beat["id"])

        duplicate = self.client.post(url, body, format="json")
        self.assertEqual(duplicate.status_code, 400, duplicate.content)
