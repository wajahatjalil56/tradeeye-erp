from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

from django.db import close_old_connections, connections
from django.test import TestCase, TransactionTestCase
from rest_framework.exceptions import ValidationError

from identity.models import RolePermission
from inventory.models import StockBalance, StockHold, StockMovement
from inventory.services import hold_stock

from .models import Dispatch
from .services import order_lines, post_dispatch
from .tests import DispatchFixtures


class HoldDispatchFixtures(DispatchFixtures):
    def setUp(self):
        super().setUp()
        RolePermission.objects.create(tenant=self.tenant, role=self.role, resource="inventory", action="hold")

    def hold(self, batch, quantity):
        return hold_stock(
            self.user, self.tenant, reference=uuid4(), entity=self.entity.pk,
            warehouse=self.warehouse.pk, location=self.origin.pk, batch=batch.pk,
            quantity=Decimal(quantity), reason="Quality review",
        )


class HoldDispatchTests(HoldDispatchFixtures, TestCase):
    def test_fefo_only_allocates_available_quantity(self):
        earliest = self.receive("earliest", "5", 1)
        blocked = self.receive("blocked", "10", 2)
        later = self.receive("later", "10", 3)
        self.hold(earliest, "3")
        self.hold(blocked, "10")
        pick = self.make_pick(lines=self.quantities("6"))
        self.assertEqual(
            [(row["batch"], row["quantity"]) for row in pick.lines.get().planned],
            [(earliest.pk, "2.000"), (later.pk, "4.000")],
        )
        dispatch, _ = post_dispatch(self.user, self.tenant, pick.pk, uuid4())
        self.assertEqual(
            list(dispatch.allocations.values_list("movement__batch_id", "movement__quantity")),
            [(earliest.pk, 2), (later.pk, 4)],
        )
        self.assertEqual(StockBalance.objects.get(batch=earliest).available_quantity, 0)
        self.assertEqual(StockBalance.objects.get(batch=blocked).quantity, 10)

    def test_hold_after_draft_reallocates_or_rejects_shortfall(self):
        earliest = self.receive("earliest", "8", 1)
        later = self.receive("later", "4", 5)
        draft = self.make_pick(lines=self.quantities("6"))
        self.assertEqual(draft.lines.get().planned[0]["batch"], earliest.pk)
        self.hold(earliest, "8")
        ref = uuid4()
        with self.assertRaisesMessage(ValidationError, "Insufficient eligible stock"):
            post_dispatch(self.user, self.tenant, draft.pk, ref)
        self.assertFalse(Dispatch.objects.exists())
        self.assertFalse(StockMovement.objects.filter(kind="issue").exists())
        result, _ = post_dispatch(self.user, self.tenant, draft.pk, ref, lines=self.quantities("4"))
        allocation = result.allocations.get()
        self.assertEqual((allocation.movement.batch_id, allocation.movement.quantity), (later.pk, 4))
        self.assertEqual(order_lines(self.order).get().fulfilled_quantity, 4)


class ConcurrentHoldDispatchTests(HoldDispatchFixtures, TransactionTestCase):
    def test_concurrent_hold_and_dispatch_cannot_overcommit(self):
        batch = self.receive("lot", "10", 1)
        draft = self.make_pick(lines=self.quantities("6"))
        barrier = Barrier(2)

        def run(action):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                action()
                return True
            except ValidationError:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            hold = executor.submit(run, lambda: self.hold(batch, "7"))
            dispatch = executor.submit(run, lambda: post_dispatch(self.user, self.tenant, draft.pk, uuid4()))
            hold_won, dispatch_won = hold.result(timeout=20), dispatch.result(timeout=20)
        self.assertNotEqual(hold_won, dispatch_won)
        balance = StockBalance.objects.get(batch=batch)
        self.assertEqual((balance.quantity, balance.held_quantity), (10, 7) if hold_won else (4, 0))
        self.assertEqual(StockHold.objects.count(), int(hold_won))
        self.assertEqual(Dispatch.objects.count(), int(dispatch_won))
