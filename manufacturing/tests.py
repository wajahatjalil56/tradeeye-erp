from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connections, transaction
from django.db.models import Sum
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from finance.models import Account, Line, Period
from identity.models import LegalEntity, Membership, Role, RolePermission, Tenant
from identity.security import mint_token
from inventory.models import Batch, StockBalance, StockMovement, WarehouseAssignment
from inventory.services import hold_stock, post_movement
from masterdata.models import Brand, Category, Location, Product, Unit, Warehouse
from warehouse.accounting import value_movement
from warehouse.models import ControlBin, CostPool, Operation, ValuationSettings, ValuedMovement
from warehouse.services import move

from .models import Consumption, Run


class ManufacturingFixture(TransactionTestCase):
    def setUp(self):
        call_command("install_ledger_guards", verbosity=0)
        self.today = timezone.localdate()
        self.tenant = Tenant.objects.create(name="Test FMCG", slug="test-fmcg")
        self.entity = LegalEntity.objects.create(tenant=self.tenant, name="Factory", code="F")
        self.warehouse = Warehouse.objects.create(tenant=self.tenant, name="Plant", code="PLANT")
        WarehouseAssignment.objects.create(warehouse=self.warehouse, entity=self.entity)
        self.regular = Location.objects.create(tenant=self.tenant, warehouse=self.warehouse, code="A", name="Available")
        self.quarantine = Location.objects.create(
            tenant=self.tenant, warehouse=self.warehouse, code="Q", name="Quality",
        )
        ControlBin.objects.create(location=self.quarantine, kind=ControlBin.Kind.QUARANTINE)
        shared = {
            "tenant": self.tenant,
            "brand": Brand.objects.create(tenant=self.tenant, code="brand", name="Brand"),
            "category": Category.objects.create(tenant=self.tenant, code="category", name="Category"),
            "unit": Unit.objects.create(tenant=self.tenant, code="each", name="Each"),
        }
        self.raw = Product.objects.create(code="raw", name="Material", **shared)
        self.finished = Product.objects.create(code="finished", name="Finished", **shared)
        self.maker, self.checker, self.quality = [self.actor(self.tenant, name) for name in ("draft", "post", "inspect")]
        self.period = Period.objects.create(
            tenant=self.tenant, entity=self.entity, start=self.today, end=self.today + timedelta(days=30),
        )
        self.inventory = self.account("inventory", "asset")
        self.wip = self.account("wip", "asset")
        variance = self.account("variance", "expense")
        ValuationSettings.objects.create(
            operation=self.operation(self.checker, "valuation-config"), entity=self.entity,
            accounts={"inventory": self.inventory.pk, "variance": variance.pk}, price_tolerance=0,
        )
        self.later = self.receipt("later", 4, 20)
        self.sooner = self.receipt("sooner", 4, 7)
        self.receipt("expired", 3, -1)

    def actor(self, tenant, name):
        user = get_user_model().objects.create_user(username=name)
        role = Role.objects.create(tenant=tenant, code=name, name=name)
        RolePermission.objects.bulk_create([
            RolePermission(tenant=tenant, role=role, resource=resource, action=action)
            for resource, actions in {
                "manufacturing": ["draft", "approve", "read", "quality"],
                "inventory": ["post", "hold"],
                "finance": ["post", "draft"],
            }.items() for action in actions
        ])
        Membership.objects.create(tenant=tenant, role=role, user=user)
        return user

    def account(self, code, kind):
        return Account.objects.create(tenant=self.tenant, entity=self.entity, code=code, name=code, kind=kind)

    def operation(self, actor, kind):
        return Operation.objects.create(
            reference=uuid4(), tenant=self.tenant, entity=self.entity, kind=kind, actor=actor, payload={},
        )

    @transaction.atomic
    def receipt(self, code, quantity, expiry_days):
        batch = Batch.objects.create(
            entity=self.entity, product=self.raw, code=code, expiry_date=self.today + timedelta(days=expiry_days),
        )
        movement, _ = post_movement(
            self.maker, self.tenant, uuid4(), "receipt", self.entity.pk, batch.pk, quantity,
            destination=self.regular.pk,
        )
        value_movement(self.operation(self.checker, "value"), movement.pk, Decimal("2.50"), "Synthetic fixture")
        return batch

    def request(self, user, action, payload=None, *, tenant=None):
        client = APIClient()
        token = mint_token(user, tenant or self.tenant)
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        url = f"/api/v1/manufacturing/{action}/"
        return client.get(url) if payload is None else client.post(url, payload, format="json")

    def draft_bom(self):
        response = self.request(self.maker, "bom", {
            "entity": self.entity.pk, "product": self.finished.pk, "revision": 1,
            "materials": [{"product": self.raw.pk, "quantity": 2}],
        })
        self.assertEqual(response.status_code, 200, response.data)
        return response.data["id"]

    def run_for(self, quantity):
        bom = self.draft_bom()
        response = self.request(self.checker, f"approve-bom/{bom}", {})
        self.assertEqual(response.status_code, 200, response.data)
        response = self.request(self.maker, "run", {"bom": bom, "warehouse": self.warehouse.pk, "quantity": quantity})
        self.assertEqual(response.status_code, 200, response.data)
        return response.data["id"]

    def issue_payload(self):
        return {"date": self.today.isoformat(), "period": self.period.pk, "wip": self.wip.pk}

    def finish_payload(self):
        return {
            "date": self.today.isoformat(), "period": self.period.pk, "inventory": self.inventory.pk,
            "batch": "FG-001", "expiry": (self.today + timedelta(days=30)).isoformat(),
            "quarantine_bin": self.quarantine.pk,
        }

    def assert_balance(self, account, expected):
        result = Line.objects.filter(account=account).aggregate(d=Sum("debit", default=0), c=Sum("credit", default=0))
        self.assertEqual(result["d"] - result["c"], Decimal(expected))

class ManufacturingTests(ManufacturingFixture):
    def test_bom_approval_and_single_level_plan_exclude_held_and_expired(self):
        bom = self.draft_bom()
        query = {"bom": bom, "warehouse": self.warehouse.pk, "quantity": 4, "date": self.today.isoformat()}
        self.assertEqual(self.request(self.checker, "mrp", query).status_code, 404)
        self.assertEqual(self.request(self.maker, f"approve-bom/{bom}", {}).status_code, 403)
        self.assertEqual(self.request(self.checker, f"approve-bom/{bom}", {}).status_code, 200)
        hold_stock(
            self.maker, self.tenant, uuid4(), self.entity.pk, self.warehouse.pk, self.regular.pk, self.sooner.pk,
            Decimal("1.000"), "Fixture hold",
        )
        response = self.request(self.checker, "mrp", query)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data, [{"product": self.raw.pk, "required": 8, "available": 7, "shortage": 1}])

    def test_issue_finish_release_and_trace_reconcile_inventory_and_wip(self):
        run_id = self.run_for(3)
        issue = self.request(self.checker, f"issue/{run_id}", self.issue_payload())
        self.assertEqual(issue.status_code, 200, issue.data)
        self.assert_balance(self.wip, "15.00")
        self.assert_balance(self.inventory, "12.50")
        trace = self.request(self.maker, f"trace/{run_id}")
        self.assertEqual(trace.status_code, 200, trace.data)
        self.assertEqual([(row["lot_id"], row["quantity"], row["cost"]) for row in trace.data], [
            (self.sooner.pk, Decimal("4.000"), Decimal("10.00")),
            (self.later.pk, Decimal("2.000"), Decimal("5.00")),
        ])
        finished = self.request(self.checker, f"finish/{run_id}", self.finish_payload())
        self.assertEqual(finished.status_code, 200, finished.data)
        self.assertEqual(self.request(self.checker, f"finish/{run_id}", self.finish_payload()).status_code, 200)
        self.assertEqual(self.request(self.checker, f"finish/{run_id}", {
            **self.finish_payload(), "batch": "OTHER",
        }).status_code, 409)
        run = Run.objects.get(pk=run_id)
        self.assertEqual(StockBalance.objects.get(batch=run.output, location=self.quarantine).quantity, 3)
        self.assertFalse(StockBalance.objects.filter(batch=run.output, location=self.regular).exists())
        self.assertEqual(ValuedMovement.objects.get(movement=run.receipt).value_delta, Decimal("15.00"))
        self.assertEqual(CostPool.objects.get(product=self.finished).value, Decimal("15.00"))
        self.assert_balance(self.wip, "0.00")
        self.assert_balance(self.inventory, "27.50")

        release = {"date": self.today.isoformat(), "bin": self.quarantine.pk, "decision": "pass", "evidence": "QC-001"}
        self.assertEqual(self.request(self.checker, f"release/{run_id}", release).status_code, 403)
        result = self.request(self.quality, f"release/{run_id}", release)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(self.request(self.quality, f"release/{run_id}", release).status_code, 200)
        self.assertEqual(StockBalance.objects.get(batch=run.output, location=self.quarantine).quantity, 0)
        self.assertEqual(StockBalance.objects.get(batch=run.output, location=self.regular).quantity, 3)
        self.assert_balance(self.inventory, "27.50")

    def test_shortage_rolls_back_postings_and_balances(self):
        run_id = self.run_for(5)
        response = self.request(self.checker, f"issue/{run_id}", self.issue_payload())
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIsNone(Run.objects.get(pk=run_id).issued_on)
        self.assertFalse(Consumption.objects.filter(run_id=run_id).exists())
        self.assertEqual(StockMovement.objects.filter(kind="issue").count(), 0)
        self.assertEqual(StockBalance.objects.get(batch=self.sooner, location=self.regular).quantity, 4)
        self.assert_balance(self.wip, "0.00")
        self.assert_balance(self.inventory, "27.50")

    def test_warehouse_controlled_transfer_cannot_bypass_quality_release(self):
        run_id = self.run_for(1)
        self.assertEqual(self.request(self.checker, f"issue/{run_id}", self.issue_payload()).status_code, 200)
        self.assertEqual(self.request(self.checker, f"finish/{run_id}", self.finish_payload()).status_code, 200)
        run = Run.objects.get(pk=run_id)
        with self.assertRaisesMessage(ValidationError, "manufacturing quality release"):
            move(self.operation(self.checker, "transit"), "transfer", run.output_id, Decimal("1.000"),
                 self.quarantine.pk, self.regular.pk, controlled=True)

    def test_run_is_scoped_to_tenant(self):
        run_id = self.run_for(1)
        other = Tenant.objects.create(name="Other tenant", slug="other")
        user = self.actor(other, "outside")
        self.assertEqual(self.request(user, f"trace/{run_id}", tenant=other).status_code, 404)
        self.assertEqual(self.request(user, f"issue/{run_id}", self.issue_payload(), tenant=other).status_code, 404)

    def test_concurrent_issue_replay_consumes_once(self):
        run_id = self.run_for(1)
        barrier = Barrier(2)

        def issue():
            try:
                barrier.wait(timeout=10)
                return self.request(self.checker, f"issue/{run_id}", self.issue_payload()).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = [pool.submit(issue) for _ in range(2)]
            self.assertEqual([response.result(timeout=20) for response in responses], [200, 200])
        self.assertEqual(Consumption.objects.filter(run_id=run_id).count(), 1)
        self.assert_balance(self.wip, "5.00")
