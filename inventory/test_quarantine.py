from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from identity.models import AuditEvent, Membership, Role, RolePermission, Tenant
from identity.security import mint_token
from masterdata.models import Location

from .models import LedgerEntry, StockBalance, StockHold, StockMovement, StockRelease
from .services import audit_hold, hold_stock, post_movement, release_stock
from .tests import InventoryFixtures


class StockHoldTests(InventoryFixtures, TestCase):
    client_class = APIClient

    def setUp(self):
        super().setUp()
        for action in ("hold", "release"):
            RolePermission.objects.create(tenant=self.tenant, role=self.role, resource="inventory", action=action)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(self.user, self.tenant)}")
        post_movement(self.user, self.tenant, **self.movement("receipt", "10", destination=self.origin.pk))

    def hold_payload(self, quantity="4"):
        return {
            "reference": uuid4(), "entity": self.entity.pk, "warehouse": self.origin.warehouse_id,
            "location": self.origin.pk, "batch": self.batch.pk, "quantity": Decimal(quantity),
            "reason": "Quality check",
        }

    def hold(self, payload):
        return self.client.post(reverse("inventory-hold-list"), payload, format="json")

    def release(self, hold_id, reason="Quality approved"):
        return self.client.post(
            reverse("inventory-hold-release", args=[hold_id]), {"reason": reason}, format="json"
        )

    def assert_quantities(self, on_hand, held, available):
        balance = StockBalance.objects.get(batch=self.batch, location=self.origin)
        self.assertEqual((balance.quantity, balance.held_quantity, balance.available_quantity), (on_hand, held, available))

    def test_partial_and_full_holds_and_location_and_warehouse_availability(self):
        partial = self.hold(self.hold_payload("4"))
        self.assertEqual(partial.status_code, 201, partial.data)
        self.assertEqual(partial.data["held_by"], self.user.pk)
        self.assertTrue(partial.data["held_at"])
        self.assert_quantities(10, 4, 6)
        full = self.hold(self.hold_payload("6"))
        self.assertEqual(full.status_code, 201, full.data)
        self.assert_quantities(10, 10, 0)
        other_bin = Location.objects.create(
            tenant=self.tenant, warehouse=self.origin.warehouse, code="bin2", name="Bin 2"
        )
        post_movement(self.user, self.tenant, **self.movement("receipt", "2", destination=other_bin.pk))
        for endpoint, expected in (
            ("inventory-location-availability-list", ("10.000", "10.000", "0.000")),
            ("inventory-availability-list", ("12.000", "10.000", "2.000")),
        ):
            response = self.client.get(reverse(endpoint))
            self.assertEqual(response.status_code, 200, response.data)
            row = response.data[0]
            self.assertEqual(
                tuple(row[field] for field in ("on_hand_quantity", "held_quantity", "available_quantity")), expected
            )
        self.assertEqual(StockMovement.objects.count(), 2)
        self.assertEqual(LedgerEntry.objects.count(), 2)
        self.assertEqual(AuditEvent.objects.filter(action="inventory.hold").count(), 2)

    def test_hold_rejects_insufficient_available_and_wrong_entity(self):
        self.assertEqual(self.hold(self.hold_payload("7")).status_code, 201)
        too_much = self.hold(self.hold_payload("4"))
        self.assertEqual(too_much.status_code, 400, too_much.data)
        self.assertEqual(too_much.data["quantity"], "Insufficient available stock.")
        self.assertEqual(self.hold({**self.hold_payload(), "entity": self.entity.pk + 1}).status_code, 400)
        self.assert_quantities(10, 7, 3)
        self.assertEqual(StockHold.objects.count(), 1)

    def test_permission_and_cross_tenant_release(self):
        payload = self.hold_payload()
        created = self.hold(payload)
        self.assertEqual(created.status_code, 201, created.data)
        hold_id = created.data["id"]
        RolePermission.objects.filter(role=self.role, resource="inventory", action="release").delete()
        self.assertEqual(self.release(hold_id).status_code, 403)
        foreign = Tenant.objects.create(name="Foreign", slug="foreign")
        foreign_role = Role.objects.create(tenant=foreign, code="qa", name="QA")
        Membership.objects.create(tenant=foreign, role=foreign_role, user=self.user)
        for action in ("read", "hold", "release"):
            RolePermission.objects.create(tenant=foreign, role=foreign_role, resource="inventory", action=action)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(self.user, foreign)}")
        self.assertEqual(self.release(hold_id).status_code, 404)
        self.assertEqual(self.hold(payload).status_code, 400)
        self.assertEqual(self.client.get(reverse("inventory-hold-detail", args=[hold_id])).status_code, 404)
        self.assertEqual(self.client.get(reverse("inventory-availability-list")).data, [])
        self.assert_quantities(10, 4, 6)
        self.assertFalse(StockRelease.objects.exists())

    def test_hold_retry_and_repeat_release_preserve_history(self):
        payload = self.hold_payload("7")
        created = self.hold(payload)
        self.assertEqual(created.status_code, 201)
        hold_id = created.data["id"]
        retry = self.hold(payload)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.data, created.data)
        self.assertEqual(self.hold({**payload, "quantity": "2"}).status_code, 409)
        self.assertEqual(self.release(hold_id, " ").status_code, 400)
        released = self.release(hold_id)
        self.assertEqual(released.status_code, 200, released.data)
        self.assertEqual(released.data["released_by"], self.user.pk)
        self.assertTrue(released.data["released_at"])
        self.assertEqual(self.release(hold_id).data, released.data)
        self.assertEqual(self.release(hold_id, "Different reason").status_code, 409)
        self.assertEqual(self.hold(payload).data, created.data)
        detail = self.client.get(reverse("inventory-hold-detail", args=[hold_id]))
        self.assertEqual(detail.data["release"], released.data)
        self.assert_quantities(10, 0, 10)
        self.assertEqual(StockRelease.objects.count(), 1)
        self.assertEqual(AuditEvent.objects.filter(action="inventory.release").count(), 1)
        self.assertEqual(StockMovement.objects.count(), 1)
        self.assertEqual(LedgerEntry.objects.count(), 1)

    def test_direct_issue_and_transfer_respect_held_quantity(self):
        self.assertEqual(self.hold(self.hold_payload("6")).status_code, 201)
        url = reverse("inventory-movement-list")
        for kind, extra in (("issue", {}), ("transfer", {"destination": self.destination.pk})):
            with self.subTest(kind=kind):
                response = self.client.post(
                    url, self.movement(kind, "5", source=self.origin.pk, **extra), format="json"
                )
                self.assertEqual(response.status_code, 400, response.data)
                self.assertEqual(response.data["quantity"], "Insufficient available stock.")
        allowed = self.client.post(
            url, self.movement("transfer", "4", source=self.origin.pk, destination=self.destination.pk),
            format="json",
        )
        self.assertEqual(allowed.status_code, 201, allowed.data)
        self.assert_quantities(6, 6, 0)
        self.assertEqual(self.balance(self.destination), 4)
        self.assertEqual(StockMovement.objects.count(), 2)
        self.assertEqual(LedgerEntry.objects.count(), 3)

    def test_hold_and_release_rollback_with_audit_failure(self):
        payload = self.hold_payload("6")

        def fail_after_audit(user, hold, action, reason):
            audit_hold(user, hold, action, reason)
            quantities = (10, 6, 4) if action == "hold" else (10, 0, 10)
            self.assert_quantities(*quantities)
            raise RuntimeError("Injected hold audit failure")

        with patch("inventory.services.audit_hold", side_effect=fail_after_audit):
            with self.assertRaisesMessage(RuntimeError, "Injected hold audit failure"):
                hold_stock(self.user, self.tenant, **payload)
        self.assert_quantities(10, 0, 10)
        self.assertFalse(StockHold.objects.exists())
        self.assertFalse(AuditEvent.objects.filter(action="inventory.hold").exists())
        hold, _ = hold_stock(self.user, self.tenant, **payload)
        with patch("inventory.services.audit_hold", side_effect=fail_after_audit):
            with self.assertRaisesMessage(RuntimeError, "Injected hold audit failure"):
                release_stock(self.user, self.tenant, hold.pk, "Approved")
        self.assert_quantities(10, 6, 4)
        self.assertFalse(StockRelease.objects.exists())
        self.assertFalse(AuditEvent.objects.filter(action="inventory.release").exists())
