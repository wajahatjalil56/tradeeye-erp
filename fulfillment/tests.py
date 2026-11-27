from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import DatabaseError, close_old_connections, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from identity.models import AuditEvent, LegalEntity, Membership, Role, RolePermission, Tenant
from identity.security import mint_token
from inventory.models import Batch, LedgerEntry, StockBalance, StockMovement, WarehouseAssignment
from inventory.services import post_movement
from masterdata.models import Brand, Category, Distributor, Location, PriceList, Product, Unit, Warehouse
from sales.models import Line, Order

from .models import Dispatch, DispatchAllocation, Pick
from .services import audit, create_pick, order_lines, post_dispatch


class DispatchFixtures:
    def setUp(self):
        self.tenant = Tenant.objects.create(name="Dispatch", slug="dispatch")
        self.entity = LegalEntity.objects.create(tenant=self.tenant, name="Main", code="main")
        self.user = get_user_model().objects.create_user(username="dispatch-operator")
        self.role = Role.objects.create(tenant=self.tenant, code="dispatch", name="Dispatch")
        Membership.objects.create(tenant=self.tenant, role=self.role, user=self.user)
        for resource, actions in (("fulfillment", ("read", "pick", "dispatch")), ("inventory", ("post",))):
            RolePermission.objects.bulk_create([
                RolePermission(tenant=self.tenant, role=self.role, resource=resource, action=action)
                for action in actions
            ])
        self.product = Product.objects.create(
            tenant=self.tenant, code="sku", name="SKU",
            brand=Brand.objects.create(tenant=self.tenant, code="brand", name="Brand"),
            category=Category.objects.create(tenant=self.tenant, code="category", name="Category"),
            unit=Unit.objects.create(tenant=self.tenant, code="each", name="Each"),
        )
        self.distributor = Distributor.objects.create(tenant=self.tenant, code="dist", name="Distributor")
        self.today = timezone.localdate()
        self.price_list = PriceList.objects.create(
            tenant=self.tenant, code="list", name="List", version=1,
            valid_from=self.today, valid_to=self.today,
        )
        self.warehouse = self.create_warehouse(self.entity, "warehouse")
        self.origin = Location.objects.create(tenant=self.tenant, warehouse=self.warehouse, code="A", name="A")
        self.other_bin = Location.objects.create(tenant=self.tenant, warehouse=self.warehouse, code="B", name="B")
        self.order = self.create_order()

    def create_warehouse(self, entity, code):
        warehouse = Warehouse.objects.create(tenant=entity.tenant, code=code, name=code)
        WarehouseAssignment.objects.create(warehouse=warehouse, entity=entity)
        return warehouse

    def create_order(self, quantity=10, status="confirmed"):
        order = Order.objects.create(
            tenant=self.tenant, entity=self.entity, distributor=self.distributor, kind="primary",
            price_list=self.price_list, maker=self.user, status=status, total=quantity, reference=uuid4(),
        )
        Line.objects.create(
            order=order, tenant=self.tenant, product=self.product, quantity=quantity,
            unit_price=1, discount=0, total=quantity,
        )
        return order

    def receive(self, code, amount, days=None, location=None):
        batch, _ = Batch.objects.get_or_create(
            entity=self.entity, product=self.product, code=code,
            defaults={"expiry_date": self.today + timedelta(days=days) if days is not None else None},
        )
        post_movement(
            self.user, self.tenant, reference=uuid4(), kind="receipt", entity=self.entity.pk,
            batch=batch.pk, destination=(location or self.origin).pk, quantity=Decimal(amount),
        )
        return batch

    def pick_payload(self, order=None, **fields):
        return {"order": (order or self.order).pk, "warehouse": self.warehouse.pk, "reference": uuid4(), **fields}

    def quantities(self, quantity):
        return [{"product": self.product.pk, "quantity": Decimal(quantity)}]

    def make_pick(self, order=None, **fields):
        pick, _ = create_pick(self.user, self.tenant, **self.pick_payload(order, **fields))
        return pick


class DispatchTests(DispatchFixtures, TestCase):
    client_class = APIClient

    def setUp(self):
        super().setUp()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(self.user, self.tenant)}")

    def pick_api(self, payload):
        result = self.client.post(reverse("fulfillment-pick-list"), payload, format="json")
        self.assertEqual(result.status_code, 201, result.data)
        return result

    def dispatch_api(self, pick_id, reference=None, **fields):
        return self.client.post(
            reverse("fulfillment-pick-dispatch", args=[pick_id]),
            {"reference": reference or uuid4(), **fields}, format="json",
        )

    def test_fefo_ties_expired_undated_and_multi_batch_dispatch(self):
        self.receive("expired", "100", -1)
        undated = self.receive("undated", "10")
        later = self.receive("later", "2", 10)
        tie_z = self.receive("z-code", "2", 2)
        tie_a = self.receive("a-code", "1", 2, self.other_bin)
        self.receive("a-code", "1", 2, self.origin)
        due_today = self.receive("today", "2", 0)
        expected = [
            (due_today.pk, self.origin.pk, "2.000"),
            (tie_a.pk, self.origin.pk, "1.000"),
            (tie_a.pk, self.other_bin.pk, "1.000"),
            (tie_z.pk, self.origin.pk, "2.000"),
            (later.pk, self.origin.pk, "2.000"),
            (undated.pk, self.origin.pk, "2.000"),
        ]
        draft = self.pick_api(self.pick_payload())
        planned = draft.data["lines"][0]["planned"]
        self.assertEqual([(row["batch"], row["location"], row["quantity"]) for row in planned], expected)
        self.assertEqual(draft.data["lines"][0]["shortfall"], "0.000")
        self.assertFalse(StockMovement.objects.filter(kind="issue").exists())
        result = self.dispatch_api(draft.data["id"])
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(
            [(row["batch"], row["location"], row["quantity"]) for row in result.data["allocations"]], expected,
        )
        self.assertEqual(LedgerEntry.objects.filter(movement__kind="issue").count(), 6)
        self.assertEqual(order_lines(self.order).get().fulfilled_quantity, 10)

    def test_replans_at_dispatch_and_honors_location(self):
        original = self.receive("original", "8", 1)
        alternative = self.receive("alternative", "8", 5)
        self.receive("other-bin", "8", 0, self.other_bin)
        draft = self.pick_api(self.pick_payload(location=self.origin.pk, lines=self.quantities("5")))
        self.assertEqual(draft.data["lines"][0]["planned"][0]["batch"], original.pk)
        Batch.objects.filter(pk=original.pk).update(expiry_date=self.today - timedelta(days=1))
        result = self.dispatch_api(draft.data["id"])
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(result.data["allocations"][0]["batch"], alternative.pk)
        self.assertEqual(result.data["allocations"][0]["location"], self.origin.pk)

    def test_partial_dispatch_and_outstanding_next_pick(self):
        self.receive("lot", "10", 1)
        draft = self.pick_api(self.pick_payload(lines=self.quantities("6")))
        dispatched = self.dispatch_api(draft.data["id"], lines=self.quantities("3.500"))
        self.assertEqual(dispatched.status_code, 201, dispatched.data)
        result = self.client.get(reverse("fulfillment-order", args=[self.order.pk]))
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(
            (result.data[0]["ordered_quantity"], result.data[0]["fulfilled_quantity"], result.data[0]["outstanding_quantity"]),
            ("10.000", "3.500", "6.500"),
        )
        next_draft = self.pick_api(self.pick_payload())
        self.assertEqual(next_draft.data["lines"][0]["requested_quantity"], "6.500")
        self.assertEqual(self.dispatch_api(next_draft.data["id"]).status_code, 201)
        self.assertEqual(order_lines(self.order).get().fulfilled_quantity, 10)

    def test_shortfall_and_stock_changed_after_draft(self):
        batch = self.receive("lot", "4", 3)
        short = self.pick_api(self.pick_payload())
        self.assertEqual(short.data["lines"][0]["shortfall"], "6.000")
        self.assertEqual(self.dispatch_api(short.data["id"]).status_code, 400)
        feasible = self.pick_api(self.pick_payload(lines=self.quantities("4")))
        post_movement(
            self.user, self.tenant, reference=uuid4(), kind="issue", entity=self.entity.pk,
            batch=batch.pk, source=self.origin.pk, quantity=Decimal("1"),
        )
        rejected = self.dispatch_api(feasible.data["id"])
        self.assertEqual(rejected.status_code, 400, rejected.data)
        self.assertIn("Insufficient eligible stock", str(rejected.data))
        self.assertFalse(Dispatch.objects.exists())
        self.assertEqual(order_lines(self.order).get().fulfilled_quantity, 0)

    def test_confirmed_order_scope_and_permissions(self):
        foreign = Tenant.objects.create(name="Foreign", slug="foreign")
        foreign_entity = LegalEntity.objects.create(tenant=foreign, name="Foreign", code="foreign")
        wrong_entity = LegalEntity.objects.create(tenant=self.tenant, name="Other", code="other")
        url = reverse("fulfillment-pick-list")
        for entity in (foreign_entity, wrong_entity):
            with self.subTest(entity=entity.pk):
                warehouse = self.create_warehouse(entity, "alternate")
                self.assertEqual(self.client.post(url, self.pick_payload(warehouse=warehouse.pk), format="json").status_code, 400)
                location = Location.objects.create(tenant=entity.tenant, warehouse=warehouse, code="X", name="X")
                self.assertEqual(self.client.post(url, self.pick_payload(location=location.pk), format="json").status_code, 400)
        unconfirmed = self.create_order(status="reviewed")
        self.assertEqual(self.client.post(url, self.pick_payload(unconfirmed), format="json").status_code, 400)

        self.receive("lot", "10")
        pick = self.make_pick()
        RolePermission.objects.filter(role=self.role, resource="fulfillment", action="dispatch").delete()
        self.assertEqual(self.dispatch_api(pick.pk).status_code, 403)
        foreign_role = Role.objects.create(tenant=foreign, code="dispatch", name="Dispatch")
        Membership.objects.create(tenant=foreign, role=foreign_role, user=self.user)
        for resource, actions in (("fulfillment", ("read", "pick", "dispatch")), ("inventory", ("post",))):
            for action in actions:
                RolePermission.objects.create(tenant=foreign, role=foreign_role, resource=resource, action=action)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(self.user, foreign)}")
        self.assertEqual(self.client.post(url, self.pick_payload(), format="json").status_code, 404)
        self.assertEqual(self.dispatch_api(pick.pk).status_code, 404)
        self.assertEqual(self.client.get(reverse("fulfillment-order", args=[self.order.pk])).status_code, 404)

    def test_idempotency_and_posted_records_read_only(self):
        self.receive("lot", "10")
        payload = self.pick_payload()
        draft = self.pick_api(payload)
        reference = uuid4()
        pick_id = draft.data["id"]
        first = self.dispatch_api(pick_id, reference)
        self.assertEqual(first.status_code, 201, first.data)
        retry = self.dispatch_api(pick_id, reference)
        self.assertEqual(retry.status_code, 200, retry.data)
        self.assertEqual(first.data, retry.data)
        self.assertEqual(self.dispatch_api(pick_id, reference, lines=self.quantities("9")).status_code, 409)
        self.assertEqual(self.dispatch_api(pick_id).status_code, 409)
        preview = self.client.post(reverse("fulfillment-pick-list"), payload, format="json")
        self.assertEqual(preview.status_code, 200, preview.data)
        self.assertEqual(preview.data, draft.data)
        detail = self.client.get(reverse("fulfillment-pick-detail", args=[pick_id]))
        self.assertEqual(detail.data["status"], "dispatched")
        url = reverse("fulfillment-dispatch-detail", args=[first.data["id"]])
        self.assertEqual(self.client.patch(url, {}, format="json").status_code, 405)
        self.assertEqual(self.client.delete(url).status_code, 405)
        self.assertEqual(StockMovement.objects.filter(kind="issue").count(), 1)
        self.assertEqual(AuditEvent.objects.filter(action="fulfillment.dispatch").count(), 1)

    def test_failure_rolls_back_dispatch_fulfillment_stock_ledger_and_audit(self):
        self.receive("a", "3")
        self.receive("b", "7")
        pick = self.make_pick()
        reference = uuid4()

        def fail_after_audit(user, record, action, **details):
            audit(user, record, action, **details)
            self.assertEqual(order_lines(self.order).get().fulfilled_quantity, 10)
            self.assertEqual(StockMovement.objects.filter(kind="issue").count(), 2)
            self.assertEqual(LedgerEntry.objects.filter(movement__kind="issue").count(), 2)
            raise RuntimeError("Injected dispatch failure")

        with patch("fulfillment.services.audit", side_effect=fail_after_audit):
            with self.assertRaisesMessage(RuntimeError, "Injected dispatch failure"):
                post_dispatch(self.user, self.tenant, pick.pk, reference)
        self.assertFalse(Dispatch.objects.exists())
        self.assertFalse(DispatchAllocation.objects.exists())
        self.assertFalse(StockMovement.objects.filter(kind="issue").exists())
        self.assertFalse(LedgerEntry.objects.filter(movement__kind="issue").exists())
        self.assertFalse(AuditEvent.objects.filter(action__in=["inventory.issue", "fulfillment.dispatch"]).exists())
        self.assertEqual(list(StockBalance.objects.order_by("quantity").values_list("quantity", flat=True)), [3, 7])
        self.assertEqual(Pick.objects.get(pk=pick.pk).status, "draft")
        self.assertEqual(order_lines(self.order).get().fulfilled_quantity, 0)
        self.assertTrue(post_dispatch(self.user, self.tenant, pick.pk, reference)[1])

    def test_database_rejects_dispatch_edits_and_deletes(self):
        self.receive("lot", "10")
        pick = self.make_pick()
        dispatch, _ = post_dispatch(self.user, self.tenant, pick.pk, uuid4())
        with self.assertRaisesMessage(DatabaseError, "Posted dispatch records are immutable"), transaction.atomic():
            DispatchAllocation.objects.filter(dispatch=dispatch).update(order_line=self.order.lines.get())
        with self.assertRaisesMessage(DatabaseError, "Posted dispatch records are immutable"), transaction.atomic():
            self.assertEqual(DispatchAllocation.objects.filter(dispatch=dispatch).count(), 1)
            DispatchAllocation.objects.filter(dispatch=dispatch).delete()


class ConcurrentDispatchTests(DispatchFixtures, TransactionTestCase):
    def post_parallel(self, picks):
        barrier = Barrier(len(picks))

        def run(pick):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return post_dispatch(self.user, self.tenant, pick.pk, uuid4())
            except ValidationError as exc:
                return str(exc.detail["lines"])
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(picks)) as executor:
            futures = [executor.submit(run, pick) for pick in picks]
            return [future.result(timeout=20) for future in futures]

    def test_concurrent_dispatch_cannot_exceed_order(self):
        self.receive("lot", "30")
        picks = [self.make_pick(lines=self.quantities("7")) for _ in range(2)]
        results = self.post_parallel(picks)
        self.assertEqual(sum(isinstance(result, tuple) for result in results), 1)
        self.assertIn("remaining order", next(result for result in results if isinstance(result, str)))
        self.assertEqual(order_lines(self.order).get().fulfilled_quantity, 7)
        self.assertEqual(StockBalance.objects.get().quantity, 23)

    def test_concurrent_dispatch_across_orders_cannot_exceed_stock(self):
        self.receive("lot", "10")
        picks = [self.make_pick(order, lines=self.quantities("7")) for order in (self.order, self.create_order())]
        results = self.post_parallel(picks)
        self.assertEqual(sum(isinstance(result, tuple) for result in results), 1)
        self.assertIn("Insufficient eligible stock", next(result for result in results if isinstance(result, str)))
        self.assertEqual(Dispatch.objects.count(), 1)
        self.assertEqual(StockBalance.objects.get().quantity, 3)
