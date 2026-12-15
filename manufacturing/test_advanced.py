from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier, Event
from uuid import uuid4

from django.db import DatabaseError, connections, transaction
from django.test import SimpleTestCase
from django.urls import reverse
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from finance.models import Journal
from finance.services import require_reversible
from fulfillment.models import Dispatch
from fulfillment.services import create_pick, post_dispatch
from identity.models import Membership, RolePermission, Tenant
from identity.security import mint_token
from inventory.models import StockBalance, StockHold, StockMovement
from inventory.services import hold_stock, post_movement, release_stock
from masterdata.models import Distributor, PriceList, Product
from sales.models import Line, Order
from warehouse.delivery import ship
from warehouse.models import CostPool, Packing
from warehouse.reporting import operational_report

from . import advanced
from .models import CostCharge, RecallLot, Run
from .tests import ManufacturingFixture


class PlanningTests(SimpleTestCase):
    def test_recursive_stock_netting_and_shared_demand(self):
        graph = {1: {2: 2, 3: 1}, 2: {4: 3}, 3: {4: 2}}
        rows = advanced.explode(graph, 1, 4, {2: 6, 4: 5})
        self.assertEqual(rows, [
            {"product": 2, "required": 8, "available": 6, "shortage": 2},
            {"product": 3, "required": 4, "available": 0, "shortage": 4},
            {"product": 4, "required": 14, "available": 5, "shortage": 9},
        ])
        self.assertEqual(advanced.explode({1: {2: 1}, 2: {3: 5}}, 1, 1, {2: 1}), [
            {"product": 2, "required": 1, "available": 1, "shortage": 0},
        ])

    def test_cycle_detected_even_if_component_is_in_stock(self):
        with self.assertRaisesMessage(ValidationError, "Circular BOM"):
            advanced.explode({1: {2: 1}, 2: {1: 1}}, 1, 1, {2: 100})


class AdvancedManufacturingTests(ManufacturingFixture):
    def product(self, code):
        return Product.objects.create(
            tenant=self.tenant, code=code, name=code, category=self.raw.category,
            brand=self.raw.brand, unit=self.raw.unit,
        )

    def bill(self, output, component, units, revision=1, *, approve=True):
        response = self.request(self.maker, "bom", {
            "entity": self.entity.pk, "product": output.pk, "revision": revision,
            "materials": [{"product": component.pk, "quantity": units}],
        })
        self.assertEqual(response.status_code, 200, response.data)
        pk = response.data["id"]
        if approve:
            response = self.request(self.checker, f"approve-bom/{pk}", {})
            self.assertEqual(response.status_code, 200, response.data)
        return pk

    def start(self, bom, quantity=1):
        response = self.request(self.maker, "run", {"bom": bom, "warehouse": self.warehouse.pk, "quantity": quantity})
        self.assertEqual(response.status_code, 200, response.data)
        run = response.data["id"]
        result = self.request(self.checker, f"issue/{run}", self.issue_payload())
        self.assertEqual(result.status_code, 200, result.data)
        return run

    def grant(self, user, resource, *actions):
        role = Membership.objects.get(tenant=self.tenant, user=user).role
        for action in actions:
            RolePermission.objects.create(tenant=self.tenant, role=role, resource=resource, action=action)

    def recall(self, lot):
        response = self.request(self.quality, "recall", {"lot": lot.pk, "reason": "Synthetic defect investigation"})
        self.assertEqual(response.status_code, 200, response.data)
        return response.data["id"]

    def charge_data(self, **overrides):
        return {
            "date": self.today.isoformat(), "period": self.period.pk, "key": "shift-01",
            "kind": "labour", "amount": "2.00", "credit": self.account("payroll-liability", "liability").pk,
            **overrides,
        }

    def test_latest_approved_child_and_cycle_prevention(self):
        sub = self.product("subassembly")
        root = self.bill(self.finished, sub, 2)
        self.bill(sub, self.raw, 1)
        self.bill(sub, self.raw, 3, revision=2)
        self.bill(sub, self.raw, 9, revision=3, approve=False)
        cycle = self.bill(sub, self.finished, 1, revision=4, approve=False)
        response = self.request(self.checker, f"approve-bom/{cycle}", {})
        self.assertEqual(response.status_code, 400, response.data)
        response = self.request(self.checker, "mrp", {
            "bom": root, "warehouse": self.warehouse.pk, "quantity": 2, "date": self.today.isoformat(),
        })
        self.assertEqual(response.status_code, 200, response.data)
        rows = {row["product"]: row for row in response.data}
        self.assertEqual(rows[self.raw.pk]["required"], 12)
        self.assertEqual(rows[self.raw.pk]["shortage"], 4)

    def test_charges_replay_and_close_into_finished_goods(self):
        run = self.start(self.bill(self.finished, self.raw, 2), quantity=2)
        labour = self.charge_data()
        overhead_account = self.account("overhead", "expense")
        overhead = {**labour, "key": "power", "kind": "overhead", "credit": overhead_account.pk}
        self.assertEqual(self.request(self.maker, f"charge/{run}", labour).status_code, 403)
        first = self.request(self.checker, f"charge/{run}", labour)
        self.assertEqual(first.status_code, 200, first.data)
        self.assertEqual(self.request(self.checker, f"charge/{run}", labour).data, first.data)
        self.assertEqual(self.request(self.checker, f"charge/{run}", {**labour, "amount": "2.01"}).status_code, 409)
        self.assertEqual(self.request(self.checker, f"charge/{run}", overhead).status_code, 200)
        self.assertEqual(CostCharge.objects.filter(run_id=run).count(), 2)
        self.assert_balance(self.wip, "14.00")
        self.assert_balance(self.inventory, "17.50")
        self.assert_balance(overhead_account, "-2.00")
        self.assertEqual(self.request(self.checker, f"finish/{run}", self.finish_payload()).status_code, 200)
        self.assert_balance(self.wip, "0.00")
        self.assert_balance(self.inventory, "31.50")
        self.assertEqual(CostPool.objects.get(product=self.finished).value, Decimal("14.00"))
        self.assertEqual(self.request(self.checker, f"charge/{run}", labour).data, first.data)
        self.assertEqual(self.request(self.checker, f"charge/{run}", {**labour, "key": "late"}).status_code, 400)
        charge = CostCharge.objects.get(pk=first.data["id"])
        with self.assertRaisesMessage(ValidationError, "Manufacturing reversal"):
            require_reversible(charge.journal.intent_id)
        with self.assertRaises(DatabaseError), transaction.atomic():
            CostCharge.objects.filter(pk=charge.pk).update(amount=Decimal("0.01"))

    def test_closed_period_leaves_charge_cost_and_journal_unchanged(self):
        run = self.start(self.bill(self.finished, self.raw, 2))
        self.period.closed = True
        self.period.save(update_fields=["closed"])
        count = Journal.objects.count()
        response = self.request(self.checker, f"charge/{run}", self.charge_data())
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(Journal.objects.count(), count)
        self.assertFalse(CostCharge.objects.exists())
        self.assertEqual(Run.objects.get(pk=run).cost, Decimal("5.00"))
        self.assert_balance(self.wip, "5.00")

    def test_concurrent_charge_and_finish_reconcile_once(self):
        run = self.start(self.bill(self.finished, self.raw, 2))
        charge = self.charge_data()
        barrier = Barrier(2)

        def submit(action, payload):
            try:
                barrier.wait(timeout=10)
                return self.request(self.checker, f"{action}/{run}", payload).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            charge_request = pool.submit(submit, "charge", charge)
            finish_request = pool.submit(submit, "finish", self.finish_payload())
            self.assertEqual(finish_request.result(timeout=25), 200)
            charge_status = charge_request.result(timeout=25)
        self.assertIn(charge_status, {200, 400})
        posted = charge_status == 200
        self.assertEqual(CostCharge.objects.count(), int(posted))
        self.assert_balance(self.wip, "0.00")
        self.assert_balance(self.inventory, "29.50" if posted else "27.50")
        self.assertEqual(CostPool.objects.get(product=self.finished).value, Decimal("7.00" if posted else "5.00"))

    def test_recall_walks_forward_and_blocks_open_and_quarantined_runs(self):
        first = self.start(self.bill(self.finished, self.raw, 3), quantity=2)
        result = self.request(self.checker, f"finish/{first}", self.finish_payload())
        self.assertEqual(result.status_code, 200, result.data)
        release = {"date": self.today.isoformat(), "bin": self.quarantine.pk, "decision": "pass", "evidence": "QC-001"}
        result = self.request(self.quality, f"release/{first}", release)
        self.assertEqual(result.status_code, 200, result.data)
        intermediate = self.product("second-stage")
        second = self.start(self.bill(intermediate, self.finished, 1))
        result = self.request(self.checker, f"finish/{second}", {**self.finish_payload(), "batch": "FG-002"})
        self.assertEqual(result.status_code, 200, result.data)
        open_run = self.start(self.bill(self.product("third-stage"), self.finished, 1))
        hold = self.hold(self.later, uuid4())
        recall = self.recall(self.later)
        lots = self.request(self.quality, f"recall/{recall}")
        self.assertEqual(lots.status_code, 200, lots.data)
        self.assertEqual(set(lots.data), {self.later.pk, Run.objects.get(pk=first).output_id, Run.objects.get(pk=second).output_id})
        self.assertEqual(self.request(self.quality, f"release/{second}", release).status_code, 400)
        self.assertEqual(self.request(self.checker, f"finish/{open_run}", {
            **self.finish_payload(), "batch": "FG-003",
        }).status_code, 400)
        self.grant(self.maker, "inventory", "release", "read")
        release_stock(self.maker, self.tenant, hold.pk, "Remove the ordinary hold")
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(self.maker, self.tenant)}")
        availability = client.get(reverse("inventory-availability-list"))
        self.assertEqual(availability.status_code, 200, availability.data)
        rows = [row for row in availability.data if row["batch"] == self.later.pk]
        self.assertEqual(rows[0]["on_hand_quantity"], "2.000")
        self.assertEqual(rows[0]["available_quantity"], "0.000")
        with self.assertRaisesMessage(ValidationError, "lot is recalled"):
            post_movement(self.checker, self.tenant, uuid4(), "issue", self.entity.pk, self.later.pk, Decimal(1),
                          source=self.regular.pk)
        with self.assertRaises(DatabaseError), transaction.atomic():
            RecallLot.objects.filter(recall_id=recall, lot=self.later).delete()
        outsider = Tenant.objects.create(name="Outsider", slug="outsider")
        visitor = self.actor(outsider, "visitor")
        self.assertEqual(self.request(visitor, f"recall/{recall}", tenant=outsider).status_code, 404)
        self.assertEqual(self.request(visitor, "recall", {"lot": self.later.pk, "reason": "foreign"},
                                      tenant=outsider).status_code, 404)
        self.assertEqual(self.request(visitor, f"charge/{open_run}", self.charge_data(), tenant=outsider).status_code, 404)

    def hold(self, batch, reference):
        hold, _ = hold_stock(self.maker, self.tenant, reference, self.entity.pk, self.warehouse.pk, self.regular.pk,
                             batch.pk, Decimal(1), "Fixture hold")
        return hold

    def make_pick(self, quantity):
        self.grant(self.maker, "fulfillment", "pick", "dispatch")
        distributor = Distributor.objects.create(tenant=self.tenant, code="dist", name="Distributor")
        price = PriceList.objects.create(
            tenant=self.tenant, code="list", name="List", version=1, valid_from=self.today, valid_to=self.today,
        )
        order = Order.objects.create(
            tenant=self.tenant, reference=uuid4(), kind="primary", entity=self.entity, distributor=distributor,
            price_list=price, maker=self.maker, status="confirmed", total=quantity,
        )
        Line.objects.create(tenant=self.tenant, order=order, product=self.raw, quantity=quantity,
                            unit_price=1, discount=0, total=quantity)
        pick, _ = create_pick(self.maker, self.tenant, uuid4(), order.pk, self.warehouse.pk)
        return pick

    def test_existing_packing_stops_even_if_alternate_stock_could_ship(self):
        pick = self.make_pick(1)
        packing = Packing.objects.create(
            pick=pick, operation=self.operation(self.maker, "pack"),
            lines=[{"product": self.raw.pk, "quantity": "1.000"}],
        )
        self.recall(self.sooner)
        with self.assertRaisesMessage(ValidationError, "The pick includes a recalled lot"), transaction.atomic():
            ship(self.operation(self.maker, "ship"), packing.pk)
        self.assertFalse(Dispatch.objects.filter(pick=pick).exists())
        self.recall(self.later)
        self.recall(self.raw.batch_set.get(code="expired"))
        report = operational_report(
            self.tenant, self.entity.pk, "low-stock", None, None, self.today, 0, 0, user=self.quality,
        )
        self.assertEqual(len(report), 1)
        self.assertEqual(Decimal(report[0]["available"]), 0)

    def test_recall_serializes_with_new_hold_and_dispatch(self):
        pick = self.make_pick(5)
        self.assertTrue(any(row["batch"] == self.sooner.pk for row in pick.lines.get().planned))
        hold_ref = uuid4()
        start_hold = Event()
        start_dispatch = Event()

        def run_concurrently(action, started):
            try:
                started.set()
                action()
                return None
            except ValidationError as exc:
                return str(exc.detail)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            with transaction.atomic():
                advanced.recall(self.quality, self.tenant, self.sooner.pk, "Synthetic recall before outbound posting")
                hold = pool.submit(run_concurrently, lambda: self.hold(self.sooner, hold_ref), start_hold)
                dispatch = pool.submit(run_concurrently, lambda: post_dispatch(
                    self.maker, self.tenant, pick.pk, uuid4(),
                ), start_dispatch)
                self.assertTrue(start_hold.wait(timeout=10))
                self.assertTrue(start_dispatch.wait(timeout=10))
            self.assertIn("lot is recalled", hold.result(timeout=20))
            self.assertIn("Insufficient eligible stock", dispatch.result(timeout=20))
        self.assertFalse(StockHold.objects.filter(reference=hold_ref).exists())
        self.assertFalse(Dispatch.objects.filter(pick=pick).exists())
        self.assertFalse(StockMovement.objects.filter(source=self.regular).exists())
        self.assertEqual(StockBalance.objects.get(batch=self.sooner, location=self.regular).quantity, 4)
