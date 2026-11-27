from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from identity.models import AuditEvent, LegalEntity, Membership, Role, RolePermission, Tenant
from identity.security import mint_token
from masterdata.models import Brand, Category, Location, Product, Unit, Warehouse

from .models import Batch, LedgerEntry, StockBalance, StockMovement, WarehouseAssignment
from .services import post_movement


class InventoryFixtures:
    def setUp(self):
        self.tenant = Tenant.objects.create(name="TradeEye", slug="tradeeye")
        self.entity = LegalEntity.objects.create(tenant=self.tenant, name="Entity", code="entity")
        self.user = get_user_model().objects.create_user(username="stock-operator")
        self.role = Role.objects.create(tenant=self.tenant, code="inventory", name="Inventory")
        Membership.objects.create(tenant=self.tenant, role=self.role, user=self.user)
        for action in ("read", "configure", "post"):
            RolePermission.objects.create(
                tenant=self.tenant, role=self.role, resource="inventory", action=action
            )
        self.product = Product.objects.create(
            tenant=self.tenant, code="sku", name="SKU",
            brand=Brand.objects.create(tenant=self.tenant, code="brand", name="Brand"),
            category=Category.objects.create(tenant=self.tenant, code="category", name="Category"),
            unit=Unit.objects.create(tenant=self.tenant, code="unit", name="Unit"),
        )
        self.batch = Batch.objects.create(entity=self.entity, product=self.product, code="lot-1")
        self.origin = self.create_location(self.entity, "origin")
        self.destination = self.create_location(self.entity, "destination")

    def create_location(self, entity, code):
        warehouse = Warehouse.objects.create(tenant=entity.tenant, code=code, name=code)
        WarehouseAssignment.objects.create(warehouse=warehouse, entity=entity)
        return Location.objects.create(tenant=entity.tenant, warehouse=warehouse, code="bin", name="Bin")

    def movement(self, kind, quantity, **fields):
        return {
            "reference": uuid4(), "kind": kind, "quantity": Decimal(quantity),
            "entity": self.entity.pk, "batch": self.batch.pk, **fields,
        }

    def balance(self, location):
        return StockBalance.objects.get(batch=self.batch, location=location).quantity


class InventoryTests(InventoryFixtures, TestCase):
    client_class = APIClient

    def setUp(self):
        super().setUp()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(self.user, self.tenant)}")

    def send(self, payload):
        return self.client.post(reverse("inventory-movement-list"), payload, format="json")

    def receive(self, quantity="10"):
        response = self.send(self.movement("receipt", quantity, destination=self.origin.pk))
        self.assertEqual(response.status_code, 201, response.data)
        return response

    def test_reuse_warehouse_create_location_and_expiring_batch(self):
        warehouse = Warehouse.objects.create(tenant=self.tenant, code="extra", name="Extra")
        assignment = self.client.post(
            reverse("inventory-warehouse-list"), {"warehouse": warehouse.pk, "entity": self.entity.pk},
            format="json",
        )
        self.assertEqual(assignment.status_code, 201, assignment.data)
        location = self.client.post(
            reverse("inventory-location-list"), {"warehouse": warehouse.pk, "code": "A1", "name": "A1"},
            format="json",
        )
        self.assertEqual(location.status_code, 201, location.data)
        self.assertEqual(Location.objects.get(pk=location.data["id"]).warehouse, warehouse)
        batch = self.client.post(
            reverse("inventory-batch-list"),
            {"entity": self.entity.pk, "product": self.product.pk, "code": "expiring", "expiry_date": "2027-05-01"},
            format="json",
        )
        self.assertEqual(batch.status_code, 201, batch.data)
        self.assertEqual(batch.data["expiry_date"], "2027-05-01")

    def test_receipt_records_ledger_audit_and_warehouse_balance(self):
        response = self.receive("10.125")
        second_bin = Location.objects.create(
            tenant=self.tenant, warehouse=self.origin.warehouse, code="bin-2", name="Bin 2"
        )
        second = self.send(self.movement("receipt", "1", destination=second_bin.pk))
        self.assertEqual(second.status_code, 201, second.data)
        entry, = response.data["entries"]
        self.assertEqual((entry["location"], entry["delta"], entry["balance_after"]), (self.origin.pk, "10.125", "10.125"))
        self.assertTrue(AuditEvent.objects.filter(
            tenant=self.tenant, actor=self.user, action="inventory.receipt", target=str(response.data["id"])
        ).exists())
        warehouse = self.client.get(reverse("inventory-balance-list"))
        self.assertEqual(warehouse.status_code, 200, warehouse.data)
        self.assertEqual(warehouse.data, [{
            "warehouse": self.origin.warehouse_id, "entity": self.entity.pk, "product": self.product.pk,
            "batch": self.batch.pk, "quantity": "11.125",
        }])
        bins = self.client.get(reverse("inventory-location-balance-list"))
        self.assertEqual(bins.status_code, 200, bins.data)
        self.assertEqual(
            {row["location"]: row["quantity"] for row in bins.data},
            {self.origin.pk: "10.125", second_bin.pk: "1.000"},
        )

    def test_issue_decrements_only_its_batch(self):
        self.receive()
        another = Batch.objects.create(entity=self.entity, product=self.product, code="lot-2")
        receipt = self.send(self.movement("receipt", "5", batch=another.pk, destination=self.origin.pk))
        self.assertEqual(receipt.status_code, 201, receipt.data)
        response = self.send(self.movement("issue", "3", source=self.origin.pk))
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["entries"][0]["delta"], "-3.000")
        self.assertEqual(self.balance(self.origin), Decimal("7"))
        self.assertEqual(StockBalance.objects.get(batch=another, location=self.origin).quantity, Decimal("5"))

    def test_transfer_posts_source_and_destination_entries(self):
        self.receive()
        response = self.send(self.movement("transfer", "4", source=self.origin.pk, destination=self.destination.pk))
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            [(entry["location"], entry["delta"], entry["balance_after"]) for entry in response.data["entries"]],
            [(self.origin.pk, "-4.000", "6.000"), (self.destination.pk, "4.000", "4.000")],
        )
        self.assertEqual(self.balance(self.origin), Decimal("6"))
        self.assertEqual(self.balance(self.destination), Decimal("4"))

    def test_insufficient_stock_rejects_issue_and_transfer(self):
        self.receive()
        for kind, extra in (("issue", {}), ("transfer", {"destination": self.destination.pk})):
            with self.subTest(kind=kind):
                response = self.send(self.movement(kind, "11", source=self.origin.pk, **extra))
                self.assertEqual(response.status_code, 400, response.data)
                self.assertEqual(response.data["quantity"], "Insufficient stock.")
        self.assertEqual(StockMovement.objects.count(), 1)
        self.assertEqual(LedgerEntry.objects.count(), 1)
        self.assertEqual(AuditEvent.objects.filter(action__startswith="inventory.").count(), 1)
        self.assertEqual(self.balance(self.origin), Decimal("10"))
        self.assertFalse(StockBalance.objects.filter(location=self.destination).exists())

    def test_transfer_rolls_back_after_partial_ledger_write(self):
        self.receive()
        payload = self.movement("transfer", "4", source=self.origin.pk, destination=self.destination.pk)
        bulk_create = LedgerEntry.objects.bulk_create

        def fail_after_first_entry(entries):
            self.assertEqual(self.balance(self.origin), Decimal("6"))
            self.assertEqual(self.balance(self.destination), Decimal("4"))
            bulk_create(entries[:1])
            self.assertEqual(LedgerEntry.objects.filter(movement__reference=payload["reference"]).count(), 1)
            raise RuntimeError("Injected transfer failure")

        with patch("inventory.services.LedgerEntry.objects.bulk_create", side_effect=fail_after_first_entry):
            with self.assertRaisesMessage(RuntimeError, "Injected transfer failure"):
                post_movement(self.user, self.tenant, **payload)
        self.assertFalse(StockMovement.objects.filter(reference=payload["reference"]).exists())
        self.assertFalse(LedgerEntry.objects.filter(movement__reference=payload["reference"]).exists())
        self.assertFalse(AuditEvent.objects.filter(action="inventory.transfer").exists())
        self.assertEqual(self.balance(self.origin), Decimal("10"))
        self.assertFalse(StockBalance.objects.filter(location=self.destination).exists())

    def test_duplicate_retry_returns_original_even_after_balance_changes(self):
        payload = self.movement("receipt", "10", destination=self.origin.pk)
        original = self.send(payload)
        self.assertEqual(original.status_code, 201, original.data)
        issue = self.send(self.movement("issue", "2", source=self.origin.pk))
        self.assertEqual(issue.status_code, 201, issue.data)
        retry = self.send({**payload, "quantity": "10.000", "source": None})
        self.assertEqual(retry.status_code, 200, retry.data)
        self.assertEqual(retry.data, original.data)
        conflict = self.send({**payload, "quantity": "12.000"})
        self.assertEqual(conflict.status_code, 409, conflict.data)
        self.assertEqual(StockMovement.objects.count(), 2)
        self.assertEqual(LedgerEntry.objects.count(), 2)
        self.assertEqual(AuditEvent.objects.filter(action="inventory.receipt").count(), 1)
        self.assertEqual(self.balance(self.origin), Decimal("8"))

    def test_reject_cross_tenant_and_cross_entity_movements(self):
        foreign = Tenant.objects.create(name="Foreign", slug="foreign")
        foreign_entity = LegalEntity.objects.create(tenant=foreign, name="Foreign", code="foreign")
        separate_entity = LegalEntity.objects.create(tenant=self.tenant, name="Separate", code="separate")
        for entity in (foreign_entity, separate_entity):
            with self.subTest(entity=entity.pk):
                location = self.create_location(entity, "foreign")
                response = self.send(self.movement("receipt", "1", destination=location.pk))
                self.assertEqual(response.status_code, 400, response.data)
                response = self.send(self.movement("receipt", "1", entity=entity.pk, destination=location.pk))
                self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(StockBalance.objects.exists())

    def test_read_permission_cannot_post(self):
        RolePermission.objects.filter(role=self.role, resource="inventory", action="post").delete()
        response = self.send(self.movement("receipt", "1", destination=self.origin.pk))
        self.assertEqual(response.status_code, 403, response.data)
        self.assertFalse(StockMovement.objects.exists())


class ConcurrentInventoryTests(InventoryFixtures, TransactionTestCase):
    def parallel_posts(self, payloads):
        barrier = Barrier(len(payloads))

        def run(payload):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                movement, created = post_movement(self.user, self.tenant, **payload)
                return movement.pk, created
            except ValidationError as exc:
                return str(exc.detail["quantity"])
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(payloads)) as executor:
            futures = [executor.submit(run, payload) for payload in payloads]
            return [future.result(timeout=20) for future in futures]

    def test_concurrent_issues_cannot_oversell(self):
        post_movement(self.user, self.tenant, **self.movement("receipt", "10", destination=self.origin.pk))
        issues = [self.movement("issue", "7", source=self.origin.pk) for _ in range(2)]
        results = self.parallel_posts(issues)
        self.assertEqual(results.count("Insufficient stock."), 1, results)
        self.assertEqual(sum(isinstance(result, tuple) for result in results), 1)
        self.assertEqual(self.balance(self.origin), Decimal("3"))
        self.assertEqual(StockMovement.objects.filter(kind="issue").count(), 1)

    def test_concurrent_receipt_retries_post_only_once(self):
        payload = self.movement("receipt", "5", destination=self.origin.pk)
        first, second = self.parallel_posts([payload, payload])
        self.assertEqual(first[0], second[0])
        self.assertCountEqual([first[1], second[1]], [True, False])
        self.assertEqual(self.balance(self.origin), Decimal("5"))
        self.assertEqual(LedgerEntry.objects.count(), 1)
        self.assertEqual(AuditEvent.objects.filter(action="inventory.receipt").count(), 1)
