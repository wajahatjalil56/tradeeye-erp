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
from inventory.models import Batch, LedgerEntry, StockBalance, StockMovement, WarehouseAssignment
from masterdata.models import Brand, Category, Location, Product, Supplier, Unit, Warehouse

from .models import GoodsReceipt, GoodsReceiptLine, PurchaseOrder
from .services import approve_order, audit, create_order, inspect_goods, post_goods, receive_goods


class ProcurementFixtures:
    def setUp(self):
        self.tenant = Tenant.objects.create(name="Procurement", slug="procurement")
        self.entity = LegalEntity.objects.create(tenant=self.tenant, name="Main", code="main")
        self.user = get_user_model().objects.create_user(username="procurement-operator")
        self.role = Role.objects.create(tenant=self.tenant, code="procurement", name="Procurement")
        Membership.objects.create(tenant=self.tenant, user=self.user, role=self.role)
        for resource, actions in (
            ("procurement", ("read", "draft", "approve", "cancel", "receive", "inspect", "post")),
            ("inventory", ("post",)),
        ):
            RolePermission.objects.bulk_create([
                RolePermission(tenant=self.tenant, role=self.role, resource=resource, action=action)
                for action in actions
            ])
        self.supplier = Supplier.objects.create(tenant=self.tenant, code="supplier", name="Supplier")
        self.location = self.create_location(self.entity, "warehouse")
        self.product = Product.objects.create(
            tenant=self.tenant, code="sku", name="SKU",
            brand=Brand.objects.create(tenant=self.tenant, code="brand", name="Brand"),
            category=Category.objects.create(tenant=self.tenant, code="category", name="Category"),
            unit=Unit.objects.create(tenant=self.tenant, code="each", name="Each"),
        )

    def create_location(self, entity, code):
        warehouse = Warehouse.objects.create(tenant=entity.tenant, code=code, name=code)
        WarehouseAssignment.objects.create(warehouse=warehouse, entity=entity)
        return Location.objects.create(tenant=entity.tenant, warehouse=warehouse, code="bin", name="Bin")

    def order_payload(self):
        return {
            "reference": uuid4(), "entity": self.entity.pk, "supplier": self.supplier.pk,
            "warehouse": self.location.warehouse_id,
            "lines": [{"product": self.product.pk, "quantity": Decimal("10.000")}],
        }

    def approved_order(self):
        order, _ = create_order(self.user, self.tenant, **self.order_payload())
        return approve_order(self.user, self.tenant, order.pk)

    def receipt_payload(self, order, quantity="6", lot="lot-1"):
        return {
            "reference": uuid4(), "order": order.pk, "location": self.location.pk,
            "lines": [{
                "order_line": order.lines.get().pk, "lot_code": lot, "expiry_date": None,
                "received_quantity": Decimal(quantity).quantize(Decimal("0.001")),
            }],
        }

    def inspection_payload(self, receipt, accepted="4", rejected="2"):
        return {"lines": [{
            "line": receipt.lines.get().pk,
            "accepted_quantity": Decimal(accepted), "rejected_quantity": Decimal(rejected),
        }]}


class ProcurementTests(ProcurementFixtures, TestCase):
    client_class = APIClient

    def setUp(self):
        super().setUp()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(self.user, self.tenant)}")

    def send(self, name, payload=None, pk=None, method="post"):
        url = reverse(f"procurement-{name}", args=[pk] if pk is not None else None)
        return getattr(self.client, method)(url, payload if payload is not None else {}, format="json")

    def receipt(self, order, quantity="6", lot="lot-1"):
        result = self.send("receipt-list", self.receipt_payload(order, quantity, lot))
        self.assertEqual(result.status_code, 201, result.data)
        return GoodsReceipt.objects.get(pk=result.data["id"])

    def test_full_api_flow_and_partial_receipt(self):
        new_order = self.send("order-list", self.order_payload())
        self.assertEqual(new_order.status_code, 201, new_order.data)
        order = PurchaseOrder.objects.get(pk=new_order.data["id"])
        approved = self.send("order-approve", pk=order.pk)
        self.assertEqual(approved.status_code, 200, approved.data)
        self.assertEqual(approved.data["status"], "approved")

        receipt = self.receipt(order)
        pending = self.client.get(reverse("procurement-order-detail", args=[order.pk])).data["lines"][0]
        self.assertEqual(pending["received_quantity"], "0.000")
        self.assertEqual(pending["reserved_quantity"], "6.000")
        self.assertEqual(pending["available_to_receive"], "4.000")
        early = self.send("receipt-post", pk=receipt.pk)
        self.assertEqual(early.status_code, 400, early.data)
        self.assertFalse(StockMovement.objects.exists())

        inspected = self.send("receipt-inspect", self.inspection_payload(receipt), receipt.pk)
        self.assertEqual(inspected.status_code, 200, inspected.data)
        self.assertFalse(StockMovement.objects.exists())
        posted = self.send("receipt-post", pk=receipt.pk)
        self.assertEqual(posted.status_code, 200, posted.data)
        self.assertEqual(posted.data["status"], "posted")
        self.assertEqual(posted.data["lines"][0]["rejected_quantity"], "2.000")
        movement = StockMovement.objects.get()
        self.assertEqual(posted.data["lines"][0]["stock_movement"], movement.pk)
        self.assertEqual(movement.quantity, Decimal("4"))
        self.assertEqual(StockBalance.objects.get().quantity, Decimal("4"))
        self.assertEqual(LedgerEntry.objects.get().delta, Decimal("4"))
        line = order.lines.get()
        self.assertEqual((line.received_quantity, line.reserved_quantity, line.outstanding_quantity), (6, 0, 4))
        self.assertEqual(AuditEvent.objects.filter(action__startswith="procurement.").count(), 5)
        self.assertTrue(AuditEvent.objects.filter(action="inventory.receipt").exists())

        second = self.receipt(order, "4", "lot-2")
        self.assertEqual(self.send(
            "receipt-inspect", self.inspection_payload(second, "4", "0"), second.pk
        ).status_code, 200)
        self.assertEqual(self.send("receipt-post", pk=second.pk).status_code, 200)
        self.assertEqual(order.lines.get().outstanding_quantity, 0)

    def test_order_edit_approval_and_cancellation_rules(self):
        po, _ = create_order(self.user, self.tenant, **self.order_payload())
        lines = {"lines": [{"product": self.product.pk, "quantity": "5.500"}]}
        self.assertEqual(self.send("order-lines", lines, po.pk, method="put").status_code, 200)
        self.assertEqual(po.lines.get().ordered_quantity, Decimal("5.500"))
        RolePermission.objects.filter(role=self.role, resource="procurement", action="approve").delete()
        self.assertEqual(self.send("order-approve", pk=po.pk).status_code, 403)
        RolePermission.objects.create(tenant=self.tenant, role=self.role, resource="procurement", action="approve")
        self.assertEqual(self.send("order-approve", pk=po.pk).status_code, 200)
        self.assertEqual(self.send("order-lines", lines, po.pk, method="put").status_code, 400)
        self.assertEqual(self.send("order-cancel", pk=po.pk).status_code, 200)
        self.assertEqual(self.send("receipt-list", self.receipt_payload(po)).status_code, 400)

    def test_received_quantity_cannot_exceed_order_across_pending_lots(self):
        order = self.approved_order()
        self.receipt(order, "6")
        payload = self.receipt_payload(order, "3", "lot-2")
        payload["lines"].append({**payload["lines"][0], "lot_code": "lot-3", "received_quantity": "2"})
        response = self.send("receipt-list", payload)
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(order.lines.get().reserved_quantity, 6)
        self.assertEqual(GoodsReceipt.objects.count(), 1)
        self.assertEqual(self.send("order-cancel", pk=order.pk).status_code, 400)

    def test_invalid_inspection_and_all_rejected_receipt(self):
        order = self.approved_order()
        receipt = self.receipt(order)
        invalid = self.send("receipt-inspect", self.inspection_payload(receipt, "3", "2"), receipt.pk)
        self.assertEqual(invalid.status_code, 400, invalid.data)
        self.assertIsNone(receipt.lines.get().accepted_quantity)
        checked = self.send("receipt-inspect", self.inspection_payload(receipt, "0", "6"), receipt.pk)
        self.assertEqual(checked.status_code, 200, checked.data)
        posted = self.send("receipt-post", pk=receipt.pk)
        self.assertEqual(posted.status_code, 200, posted.data)
        self.assertEqual(posted.data["lines"][0]["rejected_quantity"], "6.000")
        self.assertIsNone(posted.data["lines"][0]["stock_movement"])
        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(Batch.objects.exists())
        self.assertEqual(order.lines.get().received_quantity, 6)

    def test_idempotent_workflow_and_changed_payload_conflicts(self):
        po_payload = self.order_payload()
        created = self.send("order-list", po_payload)
        order = PurchaseOrder.objects.get(pk=created.data["id"])
        approve_order(self.user, self.tenant, order.pk)
        grn_payload = self.receipt_payload(order)
        created_grn = self.send("receipt-list", grn_payload)
        receipt = GoodsReceipt.objects.get(pk=created_grn.data["id"])
        inspection = self.inspection_payload(receipt)
        initial_inspection = self.send("receipt-inspect", inspection, receipt.pk)
        posting = self.send("receipt-post", pk=receipt.pk)
        self.assertEqual(posting.status_code, 200, posting.data)

        po_retry = self.send("order-list", po_payload)
        receipt_retry = self.send("receipt-list", grn_payload)
        for retry, original in ((po_retry, created), (receipt_retry, created_grn)):
            self.assertEqual(retry.status_code, 200, retry.data)
            self.assertEqual(retry.data, original.data)
        self.assertEqual(self.send("receipt-inspect", inspection, receipt.pk).data, initial_inspection.data)
        self.assertEqual(self.send("receipt-post", pk=receipt.pk).data, posting.data)
        self.assertEqual(self.send("receipt-post", {"quantity": 2}, receipt.pk).status_code, 400)

        po_payload["lines"][0]["quantity"] = "9"
        self.assertEqual(self.send("order-list", po_payload).status_code, 409)
        grn_payload["lines"][0]["received_quantity"] = "5"
        self.assertEqual(self.send("receipt-list", grn_payload).status_code, 409)
        self.assertEqual(self.send("receipt-inspect", self.inspection_payload(receipt, "3", "3"), receipt.pk).status_code, 409)
        self.assertEqual(StockMovement.objects.count(), 1)
        self.assertEqual(AuditEvent.objects.filter(action="procurement.grn.post").count(), 1)

    def test_cross_tenant_and_wrong_entity_are_rejected(self):
        foreign = Tenant.objects.create(name="Foreign", slug="foreign")
        foreign_entity = LegalEntity.objects.create(tenant=foreign, name="Foreign", code="foreign")
        foreign_supplier = Supplier.objects.create(tenant=foreign, code="foreign", name="Foreign")
        other_entity = LegalEntity.objects.create(tenant=self.tenant, name="Other", code="other")
        wrong_location = self.create_location(other_entity, "other")
        foreign_location = self.create_location(foreign_entity, "foreign")

        self.assertEqual(self.send("order-list", {**self.order_payload(), "supplier": foreign_supplier.pk}).status_code, 400)
        self.assertEqual(self.send("order-list", {**self.order_payload(), "entity": other_entity.pk}).status_code, 400)
        self.assertEqual(self.send("order-list", {**self.order_payload(), "entity": foreign_entity.pk}).status_code, 400)
        order = self.approved_order()
        for location in (wrong_location, foreign_location):
            payload = {**self.receipt_payload(order), "location": location.pk}
            self.assertEqual(self.send("receipt-list", payload).status_code, 400)
        another_order = self.approved_order()
        payload = self.receipt_payload(order)
        payload["lines"][0]["order_line"] = another_order.lines.get().pk
        self.assertEqual(self.send("receipt-list", payload).status_code, 400)

        receipt = self.receipt(order)
        foreign_role = Role.objects.create(tenant=foreign, code="procurement", name="Procurement")
        Membership.objects.create(user=self.user, tenant=foreign, role=foreign_role)
        for action in ("read", "receive", "inspect"):
            RolePermission.objects.create(tenant=foreign, role=foreign_role, resource="procurement", action=action)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(self.user, foreign)}")
        self.assertEqual(self.send("receipt-list", self.receipt_payload(order)).status_code, 404)
        self.assertEqual(self.send("receipt-inspect", self.inspection_payload(receipt), receipt.pk).status_code, 404)
        self.assertEqual(self.client.get(reverse("procurement-receipt-detail", args=[receipt.pk])).status_code, 404)

    def test_post_requires_inventory_grant(self):
        receipt = self.receipt(self.approved_order())
        inspect_goods(self.user, self.tenant, receipt.pk, **self.inspection_payload(receipt))
        RolePermission.objects.filter(role=self.role, resource="inventory").delete()
        self.assertEqual(self.send("receipt-post", pk=receipt.pk).status_code, 403)
        self.assertFalse(StockMovement.objects.exists())

    def test_post_failure_rolls_back_grn_po_batch_ledger_and_audit(self):
        order = self.approved_order()
        receipt = self.receipt(order)
        inspect_goods(self.user, self.tenant, receipt.pk, **self.inspection_payload(receipt))

        def fail_after_post(user, tenant, action, record):
            audit(user, tenant, action, record)
            self.assertEqual(record.status, GoodsReceipt.Status.POSTED)
            self.assertEqual(order.lines.get().received_quantity, 6)
            self.assertEqual(StockBalance.objects.get().quantity, 4)
            self.assertEqual(LedgerEntry.objects.count(), 1)
            self.assertEqual(AuditEvent.objects.filter(action="inventory.receipt").count(), 1)
            raise RuntimeError("Injected GRN posting failure")

        with patch("procurement.services.audit", side_effect=fail_after_post):
            with self.assertRaisesMessage(RuntimeError, "Injected GRN posting failure"):
                post_goods(self.user, self.tenant, receipt.pk)
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, GoodsReceipt.Status.INSPECTED)
        self.assertIsNone(receipt.posted_at)
        self.assertIsNone(receipt.lines.get().stock_movement_id)
        po_line = order.lines.get()
        self.assertEqual((po_line.received_quantity, po_line.reserved_quantity), (0, 6))
        for model in (Batch, StockMovement, StockBalance, LedgerEntry):
            self.assertFalse(model.objects.exists())
        self.assertFalse(AuditEvent.objects.filter(action__in=["inventory.receipt", "procurement.grn.post"]).exists())
        self.assertEqual(post_goods(self.user, self.tenant, receipt.pk).status, GoodsReceipt.Status.POSTED)


class ConcurrentProcurementTests(ProcurementFixtures, TransactionTestCase):
    def parallel(self, function, inputs):
        barrier = Barrier(len(inputs))

        def run(payload):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return function(self.user, self.tenant, **payload)
            except ValidationError as exc:
                return str(exc.detail["lines"])
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(inputs)) as executor:
            futures = [executor.submit(run, payload) for payload in inputs]
            return [future.result(timeout=20) for future in futures]

    def test_concurrent_receipts_cannot_exceed_order_quantity(self):
        order = self.approved_order()
        results = self.parallel(receive_goods, [self.receipt_payload(order, "7") for _ in range(2)])
        self.assertEqual(sum(isinstance(result, tuple) for result in results), 1, results)
        self.assertIn("exceeds", next(result for result in results if isinstance(result, str)))
        self.assertEqual(order.lines.get().reserved_quantity, 7)
        self.assertEqual(GoodsReceipt.objects.count(), 1)
        self.assertEqual(GoodsReceiptLine.objects.count(), 1)

    def test_concurrent_post_retries_create_one_stock_movement(self):
        order = self.approved_order()
        receipt, _ = receive_goods(self.user, self.tenant, **self.receipt_payload(order))
        inspect_goods(self.user, self.tenant, receipt.pk, **self.inspection_payload(receipt))
        results = self.parallel(post_goods, [{"receipt_id": receipt.pk}] * 2)
        self.assertEqual([result.pk for result in results], [receipt.pk, receipt.pk])
        self.assertEqual(StockMovement.objects.count(), 1)
        self.assertEqual(LedgerEntry.objects.count(), 1)
        self.assertEqual(StockBalance.objects.get().quantity, Decimal("4"))
        self.assertEqual(AuditEvent.objects.filter(action="procurement.grn.post").count(), 1)
