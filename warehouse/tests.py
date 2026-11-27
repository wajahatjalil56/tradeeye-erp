from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import close_old_connections, connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework.exceptions import PermissionDenied, ValidationError

from finance.models import Account, Journal, Period
from fulfillment.models import DispatchAllocation
from fulfillment.tests import DispatchFixtures
from identity.models import AuditEvent, Membership, RolePermission, Tenant
from identity.security import mint_token
from inventory.models import Batch, LedgerEntry, StockBalance, StockMovement
from inventory.services import post_movement
from masterdata.models import Location
from procurement.services import approve_order, create_order, inspect_goods, post_goods, receive_goods
from procurement.tests import ProcurementFixtures

from . import accounting, services
from .api import COMMANDS
from .models import CostPool, DeliveryLine, Operation, SupplierBill
from .services import execute


class WarehouseAPI:
    client_class = APIClient

    def setUp(self):
        super().setUp()
        for permission in {"read", *(value[0] for value in COMMANDS.values())}:
            RolePermission.objects.create(tenant=self.tenant, role=self.role, resource="warehouse", action=permission)
        self.checker = get_user_model().objects.create_user(username="warehouse-checker")
        Membership.objects.create(tenant=self.tenant, role=self.role, user=self.checker)
        self.authenticate(self.user)

    def authenticate(self, actor):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(actor, self.tenant)}")

    def command(self, action, *, reference=None, expected=201, **payload):
        response = self.client.post(reverse("warehouse-operation", args=[action]), {
            "reference": reference or uuid4(), "entity": self.entity.pk, **payload,
        }, format="json")
        self.assertEqual(response.status_code, expected, response.data)
        return response.data["result"] if expected < 300 else response.data

    def stock(self, batch, location):
        return StockBalance.objects.get(batch_id=batch, location_id=location).quantity


class ReceivingTests(WarehouseAPI, ProcurementFixtures, TestCase):
    def inspected_receipt(self):
        order = self.approved_order()
        receipt, _ = receive_goods(self.user, self.tenant, **self.receipt_payload(order))
        inspect_goods(self.user, self.tenant, receipt.pk, **self.inspection_payload(receipt, "5", "1"))
        return order, post_goods(self.user, self.tenant, receipt.pk).lines.get()

    def test_quarantine_retention_release_and_close_order(self):
        order, line = self.inspected_receipt()
        quarantine = self.command("control-bin", warehouse=self.location.warehouse_id, code="QA", name="QA", kind="quarantine")
        ref = uuid4()
        args = dict(grn_line=line.pk, location=quarantine["location"], quantity="1.000", ownership="supplier", reason="Inspection failed")
        retained = self.command("retain-rejected", reference=ref, **args)
        self.assertEqual(self.command("retain-rejected", reference=ref, expected=200, **args), retained)
        self.command("retain-rejected", reference=ref, expected=409, **{**args, "reason": "Different"})
        self.command("retain-rejected", expected=400, **args)
        batch = line.stock_movement.batch_id
        self.assertEqual(self.stock(batch, quarantine["location"]), 1)
        direct = self.client.post(reverse("inventory-movement-list"), {
            "reference": uuid4(), "kind": "issue", "entity": self.entity.pk, "batch": batch,
            "source": quarantine["location"], "quantity": "1.000",
        }, format="json")
        self.assertEqual(direct.status_code, 400, direct.data)
        storage = self.create_location(self.entity, "different")
        self.command("putaway", expected=400, source=self.location.pk, destination=storage.pk, batch=batch, quantity="5")
        self.assertEqual(order.lines.get().outstanding_quantity, 4)
        self.command("close-order", order=order.pk, reason="Supplier cancelled the remainder")
        order.refresh_from_db()
        self.assertEqual(order.status, "closed")
        self.assertEqual(order.lines.get().available_to_receive, 0)

        self.authenticate(self.checker)
        self.command("quarantine-disposition", expected=400, case=retained["case"], disposition="release",
                     quantity="1", destination=self.location.pk, reason="Reinspection passed")
        self.command("quarantine-disposition", case=retained["case"], disposition="release",
                     accept_ownership=True, quantity="1", destination=self.location.pk, reason="Reinspection passed")
        self.assertEqual(self.stock(batch, quarantine["location"]), 0)
        self.assertEqual(self.stock(batch, self.location.pk), 6)

    def test_transit_partial_receipt_and_count_variance(self):
        _, line = self.inspected_receipt()
        batch = line.stock_movement.batch_id
        end = self.create_location(self.entity, "destination")
        transit = self.command("control-bin", warehouse=self.location.warehouse_id, code="TR", name="Transit", kind="transit")
        sent = self.command("transit-dispatch", batch=batch, quantity="4", source=self.location.pk, destination=end.pk,
                            transit=transit["location"])
        self.assertEqual(self.command("transit-receive", shipment=sent["shipment"], quantity="3")["remaining"], "1.000")
        self.assertEqual(self.stock(batch, end.pk), 3)
        self.command("transit-receive", expected=400, shipment=sent["shipment"], quantity="2")
        self.authenticate(self.checker)
        self.command("transit-discrepancy", shipment=sent["shipment"], quantity="1", reason="Damaged in transit")
        self.assertEqual(self.stock(batch, transit["location"]), 0)
        count = self.command("count-open", batch=batch, location=end.pk)["count"]
        self.command("count-record", count=count, counted="2", reason="One missing")
        self.command("count-approve", expected=403, count=count)
        self.authenticate(self.user)
        self.command("count-approve", count=count)
        result = self.command("count-post", count=count)
        self.assertEqual(self.stock(batch, end.pk), 2)
        self.assertEqual(LedgerEntry.objects.get(movement_id=result["movement"]).delta, -1)

    def test_count_detects_stock_movement_and_rollback(self):
        _, line = self.inspected_receipt()
        batch = line.stock_movement.batch_id
        count = self.command("count-open", batch=batch, location=self.location.pk)["count"]
        self.command("count-record", count=count, counted="4", reason="Variance")
        self.authenticate(self.checker)
        self.command("count-approve", count=count)
        post_movement(self.user, self.tenant, uuid4(), "issue", self.entity.pk, batch, Decimal("1"), source=self.location.pk)
        self.command("count-post", count=count, expected=400)
        ref = uuid4()
        with patch("warehouse.services.AuditEvent.objects.create", side_effect=RuntimeError("Injected failure")):
            with self.assertRaisesMessage(RuntimeError, "Injected failure"):
                self.command("control-bin", reference=ref, warehouse=self.location.warehouse_id, code="OTHER", name="Bin", kind="quarantine")
        self.assertFalse(Operation.objects.filter(reference=ref).exists())
        self.assertFalse(self.location.warehouse.location_set.filter(code="OTHER").exists())

    def test_cross_tenant_entity_rejected(self):
        foreign = Tenant.objects.create(name="Foreign", slug="foreign")
        other_entity = foreign.legalentity_set.create(name="Other", code="OTHER")
        response = self.client.post(reverse("warehouse-operation", args=["count-open"]), {
            "reference": uuid4(), "entity": other_entity.pk, "batch": 1, "location": self.location.pk
        }, format="json")
        self.assertEqual(response.status_code, 400)

    def test_receiving_policy_requires_an_independent_approver_and_inspector(self):
        self.command("receiving-policy", warehouse=self.location.warehouse_id)
        order, _ = create_order(self.user, self.tenant, **self.order_payload())
        with self.assertRaises(PermissionDenied):
            approve_order(self.user, self.tenant, order.pk)
        approve_order(self.checker, self.tenant, order.pk)
        receipt, _ = receive_goods(self.user, self.tenant, **self.receipt_payload(order))
        with self.assertRaises(PermissionDenied):
            inspect_goods(self.user, self.tenant, receipt.pk, **self.inspection_payload(receipt))
        self.assertEqual(inspect_goods(self.checker, self.tenant, receipt.pk, **self.inspection_payload(receipt)).status, "inspected")


class DeliveryTests(WarehouseAPI, DispatchFixtures, TestCase):
    def test_pack_partial_delivery_and_return_inspection(self):
        batch = self.receive("lot", "8", 1)
        pick = self.make_pick(lines=self.quantities("6"))
        packed = self.command("pack", pick=pick.pk, lines=self.quantities("6"), trip="Trip 1")
        shipped = self.command("ship", packing=packed["packing"])
        allocation = DispatchAllocation.objects.get(dispatch_id=shipped["dispatch"])
        before = LedgerEntry.objects.count()
        arguments = {
            "shipment": shipped["shipment"], "proof": "Synthetic delivery confirmation",
            "lines": [{"allocation": allocation.pk, "delivered": "5", "refused": "1"}],
        }
        ref = uuid4()
        proof = self.command("delivery", reference=ref, **arguments)
        self.assertEqual(proof["outcome"], "partial")
        self.assertEqual(self.command("delivery", reference=ref, expected=200, **arguments), proof)
        self.assertEqual(LedgerEntry.objects.count(), before)
        line = DeliveryLine.objects.get(allocation=allocation)
        self.command("inspect-return", delivery_line=line.pk, accepted="1", rejected="0",
                     location=self.origin.pk, reason="Sealed and accepted")
        line.refresh_from_db()
        self.assertEqual((line.delivered, line.refused, line.returned), (5, 1, 1))
        self.assertEqual(self.stock(batch.pk, self.origin.pk), 3)
        self.assertEqual(LedgerEntry.objects.count(), before + 1)
        self.assertEqual(AuditEvent.objects.filter(action="warehouse.delivery").count(), 1)


class ConcurrentCountTests(WarehouseAPI, ProcurementFixtures, TransactionTestCase):
    def test_count_variance_and_issue_share_one_stock_lock(self):
        batch = Batch.objects.create(entity=self.entity, product=self.product, code="count")
        post_movement(self.user, self.tenant, uuid4(), "receipt", self.entity.pk, batch.pk, Decimal("10"),
                      destination=self.location.pk)
        count = self.command("count-open", batch=batch.pk, location=self.location.pk)["count"]
        self.command("count-record", count=count, counted="7", reason="Three units missing")
        self.authenticate(self.checker)
        self.command("count-approve", count=count)
        barrier = Barrier(2)

        def run(task):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                task()
                return True
            except ValidationError as exc:
                self.assertIn("Stock moved", str(exc.detail))
                return False
            finally:
                connections.close_all()

        def count_post():
            execute(self.checker, self.tenant, "count-post", "post_count", services.post_count,
                    uuid4(), self.entity.pk, count=count)

        def issue():
            post_movement(self.user, self.tenant, uuid4(), "issue", self.entity.pk, batch.pk, Decimal("1"),
                          source=self.location.pk)

        with ThreadPoolExecutor(max_workers=2) as executor:
            count_result = executor.submit(run, count_post)
            issue_result = executor.submit(run, issue)
            count_posted, issue_posted = count_result.result(timeout=20), issue_result.result(timeout=20)
        self.assertTrue(issue_posted)
        self.assertEqual(self.stock(batch.pk, self.location.pk), 6 if count_posted else 9)
        self.assertEqual(LedgerEntry.objects.count(), 3 if count_posted else 2)


class AccountingTests(WarehouseAPI, ProcurementFixtures, TransactionTestCase):
    def setUp(self):
        super().setUp()
        call_command("install_ledger_guards", verbosity=0)
        RolePermission.objects.create(tenant=self.tenant, role=self.role, resource="finance", action="post")
        today = timezone.localdate()
        Period.objects.create(tenant=self.tenant, entity=self.entity, start=today, end=today)
        accounts = {
            code: Account.objects.create(tenant=self.tenant, entity=self.entity, code=code, name=code, kind=kind).pk
            for code, kind in (("inventory", "asset"), ("grni", "liability"), ("ap", "liability"),
                               ("cogs", "expense"), ("variance", "expense"), ("opening", "equity"))
        }
        self.command("valuation-config", accounts=accounts, price_tolerance="0.2500")

    def test_supplier_receipt_putaway_and_invoice_reconcile(self):
        payload = self.order_payload()
        payload["lines"][0]["unit_cost"] = Decimal("100.0000")
        order, _ = create_order(self.user, self.tenant, **payload)
        approve_order(self.checker, self.tenant, order.pk)
        receipt, _ = receive_goods(self.user, self.tenant, **self.receipt_payload(order))
        inspect_goods(self.checker, self.tenant, receipt.pk, **self.inspection_payload(receipt, "5", "1"))
        line = post_goods(self.user, self.tenant, receipt.pk).lines.get()
        quarantine = self.command("control-bin", warehouse=self.location.warehouse_id, kind="quarantine", code="QA", name="QA")
        retained = self.command("retain-rejected", grn_line=line.pk, location=quarantine["location"],
                                quantity="1", ownership="supplier", reason="Rejected")
        storage = Location.objects.create(tenant=self.tenant, warehouse=self.location.warehouse, code="ST", name="Storage")
        transfer = self.command("putaway", source=self.location.pk, destination=storage.pk,
                                batch=line.stock_movement.batch_id, quantity="5")
        self.authenticate(self.checker)
        valued = self.command("value-movement", movement=line.stock_movement_id)
        self.assertEqual(valued["value_delta"], "500.00")
        self.assertEqual(self.command("value-movement", movement=retained["movement"])["value_delta"], "0.00")
        self.assertEqual(self.command("value-movement", movement=transfer["movement"])["value_delta"], "0.00")
        self.assertEqual(CostPool.objects.get().quantity, 5)
        self.authenticate(self.user)
        bill_args = {
            "supplier": self.supplier.pk, "invoice_date": timezone.localdate().isoformat(),
            "lines": [{"grn_line": line.pk, "quantity": "5", "unit_price": "100.10"}],
        }
        bill = self.command("bill-draft", number="SYN-1", **bill_args)
        self.command("bill-draft", expected=409, number="syn-1", **bill_args)
        excess = self.command("bill-draft", number="SYN-2", **bill_args)
        self.command("bill-match", expected=403, bill=bill["bill"])
        self.authenticate(self.checker)
        ref = uuid4()
        create_audit = AuditEvent.objects.create

        def fail_at_final_audit(**data):
            if data["action"] == "warehouse.bill-match":
                self.assertEqual(Journal.objects.count(), 2)
                raise RuntimeError("Injected final invoice audit failure")
            return create_audit(**data)

        with patch("warehouse.services.AuditEvent.objects.create", side_effect=fail_at_final_audit):
            with self.assertRaisesMessage(RuntimeError, "Injected final invoice audit failure"):
                self.command("bill-match", reference=ref, bill=bill["bill"])
        self.assertEqual(Journal.objects.count(), 1)
        self.assertFalse(Operation.objects.filter(reference=ref).exists())
        self.assertIsNone(SupplierBill.objects.get(pk=bill["bill"]).journal_id)
        matched = self.command("bill-match", reference=ref, bill=bill["bill"])
        self.assertEqual(matched["invoice_amount"], "500.50")
        self.assertEqual(self.command("bill-match", reference=ref, expected=200, bill=bill["bill"]), matched)
        self.command("bill-match", expected=400, bill=excess["bill"])
        self.assertEqual(Journal.objects.count(), 2)
        self.assertEqual(SupplierBill.objects.filter(journal__isnull=False).count(), 1)
        self.assertEqual(order.lines.get().outstanding_quantity, 4)
        result = self.client.get(reverse("warehouse-report", args=["valuation"]), {"entity": self.entity.pk})
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual((result.data["subledger"], result.data["gl_inventory"], result.data["difference"]),
                         ("500.00", "500.00", "0.00"))
        self.assertEqual(result.data["unvalued_movements"], [])

    def test_approved_opening_and_weighted_average_issue(self):
        batch = Batch.objects.create(entity=self.entity, product=self.product, code="opening")
        historic, _ = post_movement(
            self.user, self.tenant, uuid4(), "receipt", self.entity.pk, batch.pk, Decimal("2"),
            destination=self.location.pk,
        )
        snapshot = self.command("opening-draft", product=self.product.pk, quantity="2", value="20.00", evidence="Signed opening count")
        draft = Operation.objects.get(kind="opening-draft", entity=self.entity)
        self.assertEqual(snapshot["value"], "20.00")
        self.command("opening-post", expected=403, draft=draft.pk)
        self.authenticate(self.checker)
        self.command("opening-post", draft=draft.pk)
        self.command("value-movement", expected=400, movement=historic.pk, unit_cost="10", evidence="Already opened")
        receipt, _ = post_movement(
            self.user, self.tenant, uuid4(), "receipt", self.entity.pk, batch.pk, Decimal("2"),
            destination=self.location.pk,
        )
        self.command("value-movement", movement=receipt.pk, unit_cost="20", evidence="Synthetic receipt cost")
        issue, _ = post_movement(
            self.user, self.tenant, uuid4(), "issue", self.entity.pk, batch.pk, Decimal("1"), source=self.location.pk,
        )
        self.assertEqual(self.command("value-movement", movement=issue.pk)["value_delta"], "-15.00")
        pool = CostPool.objects.get(entity=self.entity, product=self.product)
        self.assertEqual((pool.quantity, pool.value), (3, 45))

    def test_concurrent_invoices_cannot_overbill_accepted_stock(self):
        payload = self.order_payload()
        payload["lines"][0]["unit_cost"] = Decimal("25")
        order, _ = create_order(self.user, self.tenant, **payload)
        approve_order(self.checker, self.tenant, order.pk)
        receipt, _ = receive_goods(self.user, self.tenant, **self.receipt_payload(order))
        inspect_goods(self.checker, self.tenant, receipt.pk, **self.inspection_payload(receipt, "5", "1"))
        line = post_goods(self.user, self.tenant, receipt.pk).lines.get()
        bills = [
            self.command("bill-draft", supplier=self.supplier.pk, number=number, invoice_date=timezone.localdate().isoformat(),
                         lines=[{"grn_line": line.pk, "quantity": "3", "unit_price": "25"}])["bill"]
            for number in ("INV-1", "INV-2")
        ]
        self.authenticate(self.checker)
        self.command("value-movement", movement=line.stock_movement_id)
        barrier = Barrier(2)

        def match(bill):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                execute(self.checker, self.tenant, "bill-match", "bill_match", accounting.match_bill,
                        uuid4(), self.entity.pk, bill=bill)
                return "posted"
            except ValidationError as exc:
                self.assertIn("exceeds", str(exc.detail))
                return "blocked"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            tasks = [executor.submit(match, bill) for bill in bills]
            outcomes = [task.result(timeout=20) for task in tasks]
        self.assertCountEqual(outcomes, ["posted", "blocked"])
        self.assertEqual(SupplierBill.objects.filter(journal__isnull=False).count(), 1)
