import json
from decimal import Decimal
from io import StringIO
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
from .models import CarrierResource, CostPool, DeliveryLine, Operation, Packing, SupplierBill, SupplierPayment, WarehouseScope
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
    def test_warehouse_access_list_detail_reports_print_and_two_endpoints(self):
        order, line = self.inspected_receipt()
        batch = line.stock_movement.batch_id
        other = self.create_location(self.entity, "another")
        other_order, _ = create_order(
            self.user, self.tenant, **{**self.order_payload(), "warehouse": other.warehouse_id}
        )
        post_movement(self.user, self.tenant, uuid4(), "receipt", self.entity.pk, batch, Decimal("10"),
                      destination=other.pk)
        membership = Membership.objects.get(tenant=self.tenant, user=self.user)
        scope = WarehouseScope.objects.create(membership=membership)
        scope.warehouses.add(self.location.warehouse)
        orders = self.client.get(reverse("procurement-order-list"))
        self.assertEqual([row["id"] for row in orders.data], [order.pk])
        self.assertEqual(self.client.get(reverse("procurement-order-detail", args=[other_order.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("procurement-order-approve", args=[other_order.pk]), {}, format="json").status_code, 404)
        self.assertEqual(self.client.get(reverse("warehouse-print", args=["receiving", line.receipt_id])).status_code, 200)
        response = self.client.get(reverse("warehouse-report", args=["stock"]), {"entity": self.entity.pk})
        self.assertEqual({row["location_id"] for row in response.data}, {self.location.pk})
        payload = {"reference": str(uuid4()), "kind": "transfer", "entity": self.entity.pk, "batch": batch,
                   "source": self.location.pk, "destination": other.pk, "quantity": "1"}
        url = reverse("inventory-movement-list")
        self.assertEqual(self.client.post(url, payload, format="json").status_code, 403)
        self.assertEqual(self.stock(batch, other.pk), 10)
        scope.warehouses.add(other.warehouse)
        self.assertEqual(self.client.post(url, payload, format="json").status_code, 201)
        self.assertEqual(self.stock(batch, other.pk), 11)
        self.assertEqual(self.stock(batch, self.location.pk), 4)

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

    def test_receiving_reports_totals_and_trace_date_filter(self):
        order, line = self.inspected_receipt()
        pending, _ = receive_goods(self.user, self.tenant, **self.receipt_payload(order, "1", "pending"))
        batch = line.stock_movement.batch
        batch.expiry_date = timezone.localdate()
        batch.save(update_fields=["expiry_date"])

        def report(name, **filters):
            value = self.client.get(reverse("warehouse-report", args=[name]), {"entity": self.entity.pk, **filters})
            self.assertEqual(value.status_code, 200, value.data)
            return value.data

        row, = report("open-pos")
        self.assertEqual(tuple(Decimal(row[k]) for k in ("ordered", "received", "accepted", "rejected", "outstanding")),
                         (10, 6, 5, 1, 4))
        self.assertEqual(report("grn-exceptions")[0]["id"], pending.pk)
        self.assertEqual(report("expiry", days=0)[0]["batch"], batch.pk)
        self.assertEqual(report("low-stock", threshold=4), [])
        self.assertEqual(Decimal(report("low-stock", threshold=5)[0]["available"]), 5)
        self.assertEqual(report("trace", **{"from": "2000-01-01", "through": "2000-01-02"}), [])
        self.assertEqual(report("trace")[0]["id"], line.stock_movement_id)



    def test_historical_attribution_preserves_stock_and_scope(self):
        order, line = self.inspected_receipt()
        other = self.create_location(self.entity, "historical-other")
        batch = line.stock_movement.batch_id
        retained_bin = self.command("control-bin", kind="quarantine", warehouse=order.warehouse_id,
                                    code="history", name="History")["location"]
        self.command("retain-rejected", grn_line=line.pk, location=retained_bin, quantity="1",
                     ownership="supplier", reason="Historical receipt")
        transit = self.command("control-bin", kind="transit", warehouse=order.warehouse_id,
                               code="transit-history", name="Historical transit")["location"]
        ref = uuid4()
        self.command("transit-dispatch", reference=ref, batch=batch, quantity="1", source=self.location.pk,
                     destination=other.pk, transit=transit)
        ambiguous = Operation.objects.get(reference=ref)
        ambiguous.warehouses.clear()
        foreign_tenant = Tenant.objects.create(name="Foreign", slug="history-foreign")
        invalid = Operation.objects.create(
            tenant=foreign_tenant, entity=self.entity, reference=uuid4(), kind="control-bin",
            actor=self.user, payload={}, result={"location": retained_bin},
        )
        deterministic = list(Operation.objects.filter(tenant=self.tenant).exclude(pk=ambiguous.pk).order_by("pk"))
        for operation in deterministic:
            operation.warehouses.clear()
        stock = list(StockBalance.objects.order_by("pk").values())
        ledger = list(LedgerEntry.objects.order_by("pk").values())
        gl = list(Journal.objects.order_by("pk").values())
        reports = reverse("warehouse-report", args=["operations"])

        def visible():
            response = self.client.get(reports, {"entity": self.entity.pk})
            self.assertEqual(response.status_code, 200)
            return {row["id"] for row in response.data}

        expected = {operation.pk for operation in deterministic}
        self.assertEqual(visible(), expected | {ambiguous.pk})
        scope = WarehouseScope.objects.create(membership=Membership.objects.get(tenant=self.tenant, user=self.user))
        scope.warehouses.add(order.warehouse, other.warehouse)
        self.assertEqual(visible(), set())

        preview = StringIO()
        call_command("warehouse_attribution", stdout=preview)
        preview = json.loads(preview.getvalue())
        self.assertEqual(preview["deterministic"], len(expected))
        candidates = {row["id"]: row["candidate_warehouse_ids"] for row in preview["review"]}
        self.assertEqual(candidates, {ambiguous.pk: sorted([order.warehouse_id, other.warehouse_id]), invalid.pk: []})
        self.assertEqual(visible(), set())
        call_command("warehouse_attribution", apply=True, stdout=StringIO())
        self.assertEqual(visible(), expected)
        report = StringIO()
        call_command("warehouse_attribution", apply=True, stdout=report)
        self.assertEqual(json.loads(report.getvalue())["applied"], 0)
        self.assertEqual(list(StockBalance.objects.order_by("pk").values()), stock)
        self.assertEqual(list(LedgerEntry.objects.order_by("pk").values()), ledger)
        self.assertEqual(list(Journal.objects.order_by("pk").values()), gl)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(self.user, foreign_tenant)}")
        self.assertEqual(self.client.get(reports, {"entity": self.entity.pk}).status_code, 403)


class DeliveryTests(WarehouseAPI, DispatchFixtures, TestCase):
    def test_full_and_failed_pod_master_refs_and_rejected_return(self):
        batch = self.receive("lot", "8", 1)
        driver = self.command("carrier-resource", kind="driver", code="D1", name="Synthetic Driver")["resource"]
        vehicle = self.command("carrier-resource", kind="vehicle", code="V1", name="Synthetic Vehicle")["resource"]
        for delivered, refused, outcome in (("2", "0", "full"), ("0", "2", "failed")):
            pick = self.make_pick(lines=self.quantities("2"))
            packed = self.command("pack", pick=pick.pk, lines=self.quantities("2"), driver=driver, vehicle=vehicle)
            packing = Packing.objects.get(pk=packed["packing"])
            self.assertEqual((packing.driver_reference, packing.vehicle_reference), ("D1", "V1"))
            sent = self.command("ship", packing=packing.pk)
            allocation = DispatchAllocation.objects.get(dispatch_id=sent["dispatch"])
            args = dict(shipment=sent["shipment"], proof="Synthetic POD",
                        lines=[{"allocation": allocation.pk, "delivered": delivered, "refused": refused}])
            ref = uuid4()
            before = LedgerEntry.objects.count()
            proof = self.command("delivery", reference=ref, **args)
            self.assertEqual(proof["outcome"], outcome)
            self.assertEqual(self.command("delivery", reference=ref, expected=200, **args), proof)
            self.command("delivery", expected=400, **args)
            self.assertEqual(LedgerEntry.objects.count(), before)
            line = DeliveryLine.objects.get(allocation=allocation)
            if outcome == "failed":
                args = dict(delivery_line=line.pk, accepted="0", rejected="2", location=self.origin.pk,
                            reason="Damaged, approved for dock disposal")
                RolePermission.objects.filter(role=self.role, resource="warehouse", action="disposition").delete()
                self.command("inspect-return", expected=403, **args)
                RolePermission.objects.create(tenant=self.tenant, role=self.role, resource="warehouse", action="disposition")
                result = self.command("inspect-return", **args)
                self.assertEqual(result["rejected_disposition"], "dock-disposal")
                self.assertEqual(LedgerEntry.objects.count(), before)
                self.command("inspect-return", expected=400, **args)
            for doc, pk, word in (
                ("picking", pick.pk, b"Picking"), ("packing", packing.operation_id, b"Packing"),
                ("dispatch", sent["dispatch"], b"Dispatch"), ("delivery", line.proof_id, b"Delivery"),
            ):
                printed = self.client.get(reverse("warehouse-print", args=[doc, pk]))
                self.assertEqual(printed.status_code, 200)
                self.assertIn(word, printed.content)
        self.assertEqual(self.stock(batch.pk, self.origin.pk), 4)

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
        RolePermission.objects.create(tenant=self.tenant, role=self.role, resource="warehouse", action="ap_read")
        self.treasurer = get_user_model().objects.create_user(username="warehouse-treasurer")
        Membership.objects.create(tenant=self.tenant, role=self.role, user=self.treasurer)

    def test_carton_matching_price_override_and_ap_partial_and_final_settlement(self):
        self.product.units_per_carton = 6
        self.product.save(update_fields=["units_per_carton"])
        po = self.order_payload()
        po["lines"] = [{"product": self.product.pk, "quantity": Decimal("2"), "uom": "carton", "unit_cost": Decimal("60")}]
        order, _ = create_order(self.user, self.tenant, **po)
        approve_order(self.checker, self.tenant, order.pk)
        self.assertEqual(order.lines.get().ordered_quantity, 12)
        self.product.units_per_carton = 8
        self.product.save(update_fields=["units_per_carton"])
        payload = self.receipt_payload(order, "1")
        payload["lines"][0]["uom"] = "carton"
        bad = self.receipt_payload(order, "0.5")
        bad["lines"][0]["uom"] = "carton"
        with self.assertRaisesMessage(ValidationError, "whole cartons"):
            receive_goods(self.user, self.tenant, **bad)
        receipt, _ = receive_goods(self.user, self.tenant, **payload)
        self.assertEqual(receipt.lines.get().received_quantity, 6)
        inspect_goods(self.checker, self.tenant, receipt.pk, **self.inspection_payload(receipt, "6", "0"))
        line = post_goods(self.user, self.tenant, receipt.pk).lines.get()
        self.assertEqual(self.stock(line.stock_movement.batch_id, self.location.pk), 6)
        bill = self.command("bill-draft", supplier=self.supplier.pk, number="AP-1", invoice_date=timezone.localdate().isoformat(),
                            lines=[{"grn_line": line.pk, "quantity": "6", "unit_price": "11"}])["bill"]
        self.authenticate(self.checker)
        self.assertEqual(self.command("value-movement", movement=line.stock_movement_id)["value_delta"], "60.00")
        self.command("bill-match", bill=bill, expected=403, exception_reason="Approved freight charge")
        RolePermission.objects.create(tenant=self.tenant, role=self.role, resource="warehouse", action="price_exception")
        self.command("bill-match", bill=bill, expected=400)
        self.assertEqual(self.command("bill-match", bill=bill, exception_reason="Approved freight charge")["price_variance"], "6.00")
        bank = Account.objects.create(tenant=self.tenant, entity=self.entity, code="bank", name="Bank", kind="asset")

        def draft(ref, amount):
            self.authenticate(self.user)
            return self.command("payment-draft", supplier=self.supplier.pk, external_reference=ref,
                                payment_date=timezone.localdate().isoformat(), bank_account=bank.pk,
                                proof="Synthetic transfer confirmation",
                                allocations=[{"bill": bill, "amount": amount}])["payment"]

        def approve(payment):
            self.authenticate(self.treasurer)
            reason = "Checked payment proof and matching"
            reference = uuid4()
            first = self.command("payment-approve", payment=payment, reason=reason, reference=reference)
            self.assertEqual(self.command("payment-approve", payment=payment, reason=reason, reference=reference, expected=200), first)
            self.command("payment-post", payment=payment, expected=403)
            self.authenticate(self.checker)

        def balance(expected):
            result = self.client.get(reverse("warehouse-report", args=["ap"]), {"entity": self.entity.pk})
            self.assertEqual(result.status_code, 200, result.data)
            self.assertEqual((Decimal(result.data["subledger"]), Decimal(result.data["gl_ap"]),
                              Decimal(result.data["difference"])), (expected, expected, 0))

        first = draft("BANK-1", "20.00")
        self.command("payment-post", payment=first, expected=403)
        self.authenticate(self.checker)
        self.command("payment-post", payment=first, expected=400)
        approve(first)
        ref = uuid4()
        result = self.command("payment-post", payment=first, reference=ref)
        self.assertEqual(self.command("payment-post", payment=first, reference=ref, expected=200), result)
        balance(46)
        excessive = draft("BANK-2", "50.00")
        approve(excessive)
        self.command("payment-post", payment=excessive, expected=400)
        final = draft("BANK-3", "46.00")
        approve(final)
        create_audit = AuditEvent.objects.create

        def fail_before_commit(**data):
            if data["action"] == "warehouse.payment-post":
                raise RuntimeError("Injected payment failure")
            return create_audit(**data)

        with patch("warehouse.services.AuditEvent.objects.create", side_effect=fail_before_commit):
            with self.assertRaisesMessage(RuntimeError, "Injected payment failure"):
                self.command("payment-post", payment=final)
        self.assertIsNone(SupplierPayment.objects.get(pk=final).journal_id)
        balance(46)
        self.command("payment-post", payment=final)
        balance(0)

    def test_supplier_return_company_writeoff_and_adjustment_journals(self):
        payload = self.order_payload()
        payload["lines"][0]["unit_cost"] = Decimal("20")
        order, _ = create_order(self.user, self.tenant, **payload)
        approve_order(self.checker, self.tenant, order.pk)
        grn, _ = receive_goods(self.user, self.tenant, **self.receipt_payload(order))
        inspect_goods(self.checker, self.tenant, grn.pk, **self.inspection_payload(grn, "4", "2"))
        line = post_goods(self.user, self.tenant, grn.pk).lines.get()
        qa = self.command("control-bin", kind="quarantine", warehouse=self.location.warehouse_id, code="QA", name="QA")["location"]
        cases = [self.command("retain-rejected", grn_line=line.pk, location=qa, quantity="1",
                              ownership=ownership, reason="Synthetic rejection")
                 for ownership in ("supplier", "company")]
        batch = line.stock_movement.batch_id
        self.authenticate(self.checker)
        for index, disposition in enumerate(("supplier-return", "write-off")):
            args = dict(case=cases[index]["case"], quantity="1", disposition=disposition, reason="Approved disposition")
            ref = uuid4()
            result = self.command("quarantine-disposition", reference=ref, **args)
            self.assertEqual(result["remaining"], "0.000")
            self.assertEqual(self.command("quarantine-disposition", reference=ref, expected=200, **args), result)
            self.command("quarantine-disposition", expected=400, **args)
            cases[index]["disposed_movement"] = result["movement"]
        self.assertEqual(self.stock(batch, qa), 0)
        self.assertEqual(self.command("value-movement", movement=line.stock_movement_id)["value_delta"], "80.00")
        self.assertEqual(self.command("value-movement", movement=cases[0]["movement"])["value_delta"], "0.00")
        self.assertEqual(self.command("value-movement", movement=cases[1]["movement"], unit_cost="20",
                                      evidence="Documented title and cost")["value_delta"], "20.00")
        self.authenticate(self.user)
        self.assertEqual(self.command("value-movement", movement=cases[0]["disposed_movement"])["value_delta"], "0.00")
        self.assertEqual(self.command("value-movement", movement=cases[1]["disposed_movement"])["value_delta"], "-20.00")
        self.command("adjust-draft", batch=batch, location=self.location.pk, quantity="1", direction="issue",
                     classification="damage", reason="Synthetic damage")
        draft = Operation.objects.get(kind="adjust-draft", entity=self.entity)
        self.command("adjust-post", draft=draft.pk, expected=403)
        self.authenticate(self.checker)
        adjustment = self.command("adjust-post", draft=draft.pk)
        self.authenticate(self.user)
        self.assertEqual(self.command("value-movement", movement=adjustment["movement"])["value_delta"], "-20.00")
        self.assertEqual(self.stock(batch, self.location.pk), 3)
        response = self.client.get(reverse("warehouse-report", args=["valuation"]), {"entity": self.entity.pk})
        self.assertEqual(Decimal(response.data["difference"]), 0)
        self.assertEqual(Decimal(response.data["gl_inventory"]), 60)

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
