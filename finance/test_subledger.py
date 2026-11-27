from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import DatabaseError, close_old_connections, connections, transaction
from django.test import TransactionTestCase
from django.urls import reverse
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from identity.models import AuditEvent, LegalEntity, Membership, Role, RolePermission, Tenant
from identity.security import mint_token
from masterdata.models import Customer, Supplier

from .models import Account, Intent, Journal, Line, OpenItem, Period
from .services import post


class SubledgerTests(TransactionTestCase):
    client_class = APIClient

    def setUp(self):
        call_command("install_ledger_guards", verbosity=0)
        key = uuid4().hex[:12]
        self.tenant = Tenant.objects.create(name="Synthetic finance", slug=f"finance-{key}")
        self.entity = LegalEntity.objects.create(tenant=self.tenant, name="Main", code="MAIN")
        self.period = Period.objects.create(
            tenant=self.tenant, entity=self.entity, start=date(2026, 1, 1), end=date(2026, 12, 31),
        )
        self.maker = self.user(self.tenant, f"maker-{key}", ("read", "draft"))
        self.checker = self.user(self.tenant, f"checker-{key}", ("read", "configure", "post", "close"))
        self.cash = self.account("cash", "asset")
        self.income = self.account("sales", "income")
        self.expense = self.account("expense", "expense")
        self.ar_control = self.account("ar", "asset")
        self.ap_control = self.account("ap", "liability")
        customer = Customer.objects.create(tenant=self.tenant, code="C", name="Synthetic customer")
        vendor = Supplier.objects.create(tenant=self.tenant, code="V", name="Synthetic vendor")
        self.ar = self.party("AR", customer, self.ar_control, "100.00")
        self.ap = self.party("AP", vendor, self.ap_control, "0.00")

    def user(self, tenant, username, grants):
        user = get_user_model().objects.create_user(username=username)
        role = Role.objects.create(tenant=tenant, code=username, name=username)
        Membership.objects.create(user=user, tenant=tenant, role=role)
        RolePermission.objects.bulk_create([
            RolePermission(tenant=tenant, role=role, resource="finance", action=grant) for grant in grants
        ])
        return user

    def account(self, code, kind):
        return Account.objects.create(tenant=self.tenant, entity=self.entity, code=code, name=code, kind=kind)

    def auth(self, user, tenant=None):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(user, tenant or self.tenant)}")

    def send(self, route, payload, *, args=(), status=201):
        response = self.client.post(reverse(route, args=args), payload, format="json")
        self.assertEqual(response.status_code, status, response.data)
        return response.data

    def party(self, side, record, control, limit):
        self.auth(self.checker)
        return self.send("finance-parties", {
            "entity": self.entity.pk, "side": side, "party_id": record.pk,
            "control": control.pk, "credit_limit": limit,
        })["id"]

    def draft(self, party, amount, offset, *, status=201, day="2026-02-01", **fields):
        self.auth(self.maker)
        payload = {
            "party_id": party, "period_id": self.period.pk, "day": day, "reference": str(uuid4()),
            "offset_id": offset.pk, "amount": amount, **fields,
        }
        response = self.send("finance-subledger-drafts", payload, status=status)
        return response["intent"] if status == 201 else None

    def doc(self, party, amount, offset, number, **fields):
        return self.draft(party, amount, offset, document_no=number, due="2026-02-01", **fields)

    def allocate(self, party, amount, allocations, **fields):
        return self.draft(party, amount, self.cash, day="2026-02-15", allocations=[
            {"item": item, "amount": value} for item, value in allocations
        ], **fields)

    def posted(self, intent, status=200):
        self.auth(self.checker)
        return self.send("finance-intent-post", {}, args=[intent], status=status)

    def report(self, name, **query):
        response = self.client.get(reverse(name), {"entity": self.entity.pk, **query})
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def balances(self, ar, ap):
        self.assertEqual(self.report("finance-reconcile"), [
            {"account": control.pk, "subledger": amount, "gl": amount, "difference": "0.00", "matched": True}
            for control, amount in ((self.ar_control, ar), (self.ap_control, ap))
        ])

    def test_api_ar_ap_credit_settlement_and_ageing(self):
        first = self.doc(self.ar, "60.00", self.income, "I1")
        self.posted(first)
        second = self.doc(self.ar, "40.00", self.income, "I2")
        self.posted(second)
        rejected = self.doc(self.ar, "0.01", self.income, "I3")
        before = list(Line.objects.values())
        self.assertIn("Credit limit", str(self.posted(rejected, 400)))
        self.assertEqual(list(Line.objects.values()), before)
        response = self.client.get(reverse("finance-credit", args=[self.ar]))
        self.assertEqual(response.data, {"headroom": "0.00"})
        self.doc(self.ap, "80.00", self.income, "BAD", status=400)
        bill = self.doc(self.ap, "80.00", self.expense, "B1")
        bill_journal = self.posted(bill)
        self.assertEqual(self.posted(bill), bill_journal)
        ids = {row["document"]: row["item"] for row in self.report("finance-ageing", day="2026-02-01")}
        self.assertEqual(set(ids), {"I1", "I2", "B1"})
        self.allocate(self.ar, "10.00", [(ids["I1"], "5.00")], status=400)
        self.allocate(self.ar, "10.00", [(ids["I1"], "5.00"), (ids["I1"], "5.00")], status=400)
        self.allocate(self.ar, "10.00", [(ids["B1"], "10.00")], status=400)
        self.allocate(self.ap, "81.00", [(ids["B1"], "81.00")], status=400)
        part = self.allocate(self.ar, "50.00", [(ids["I1"], "30.00"), (ids["I2"], "20.00")])
        receipt = self.posted(part)
        self.assertEqual(self.posted(part), receipt)
        payment = self.allocate(self.ap, "30.00", [(ids["B1"], "30.00")])
        self.posted(payment)
        self.balances("50.00", "-50.00")
        partial = self.report("finance-ageing", day="2026-03-10")
        self.assertEqual([(r["document"], r["balance"], r["bucket"]) for r in partial], [
            ("I1", "30.00", "31-60"), ("I2", "20.00", "31-60"), ("B1", "50.00", "31-60"),
        ])
        for day, bucket in (
            ("2026-02-01", "current"), ("2026-02-02", "1-30"), ("2026-03-04", "31-60"),
            ("2026-04-03", "61-90"), ("2026-05-03", "90+"),
        ):
            self.assertEqual({r["bucket"] for r in self.report("finance-ageing", day=day)}, {bucket})
        history = self.report("finance-ageing", day="2026-02-14")
        self.assertEqual([r["balance"] for r in history], ["60.00", "40.00", "80.00"])
        self.posted(self.allocate(self.ar, "50.00", [(ids["I1"], "30.00"), (ids["I2"], "20.00")]))
        self.posted(self.allocate(self.ap, "50.00", [(ids["B1"], "50.00")]))
        self.balances("0.00", "0.00")
        self.assertEqual(self.report("finance-ageing", day="2026-03-10"), [])
        self.auth(self.maker)
        for journal in (bill_journal, receipt):
            self.send("finance-journal-reverse", {
                "reference": str(uuid4()), "date": "2026-02-15", "period": self.period.pk, "reason": "Synthetic",
            }, args=[journal["id"]], status=400)

    def test_duplicate_guards_control_bypass_and_rollback(self):
        ref = str(uuid4())
        draft = self.doc(self.ar, "40.00", self.income, "I1", reference=ref)
        self.doc(self.ar, "20.00", self.income, "I2", reference=ref, status=400)
        self.doc(self.ar, "20.00", self.income, "I1", status=400)
        self.assertEqual(Intent.objects.count(), 1)
        self.assertEqual(OpenItem.objects.count(), 1)

        with patch("finance.services.audit", side_effect=RuntimeError("Injected posting failure")):
            with self.assertRaisesMessage(RuntimeError, "Injected posting failure"):
                post(self.checker, self.tenant, draft)
        self.assertFalse(Journal.objects.exists())
        self.assertFalse(Line.objects.exists())
        self.auth(self.checker)
        self.balances("0.00", "0.00")

        self.auth(self.maker)
        manual = self.send("finance-intent-list", {
            "entity": self.entity.pk, "period": self.period.pk, "date": "2026-02-01",
            "reference": str(uuid4()), "memo": "Invalid direct control posting",
            "lines": [
                {"account": self.ar_control.pk, "debit": "40.00", "credit": "0.00"},
                {"account": self.income.pk, "debit": "0.00", "credit": "40.00"},
            ],
        })
        self.assertIn("Control accounts", str(self.posted(manual["id"], 400)))
        self.assertFalse(Journal.objects.exists())
        self.posted(draft)
        self.send("finance-period-close", {}, args=[self.period.pk], status=200)
        self.doc(self.ap, "15.00", self.expense, "B1", status=400)

    def test_other_tenant_cannot_read_draft_post_or_write_cross_scope_line(self):
        draft = self.doc(self.ar, "40.00", self.income, "I1")
        journal = self.posted(draft)
        foreign = Tenant.objects.create(name="Foreign", slug="foreign-finance")
        entity = LegalEntity.objects.create(tenant=foreign, name="Other", code="OTHER")
        foreign_account = Account.objects.create(tenant=foreign, entity=entity, code="F", name="F", kind="asset")
        user = self.user(foreign, "foreign-checker", ("read", "draft", "post"))
        self.auth(user, foreign)
        self.assertEqual(self.report("finance-ageing"), [])
        self.assertEqual(self.report("finance-reconcile"), [])
        self.send("finance-intent-post", {}, args=[draft], status=404)
        self.send("finance-subledger-drafts", {
            "party_id": self.ar, "period_id": self.period.pk, "day": "2026-02-01",
            "reference": str(uuid4()), "offset_id": self.income.pk, "amount": "1",
            "document_no": "FOREIGN", "due": "2026-02-01",
        }, status=400)
        with self.assertRaisesMessage(DatabaseError, "Invalid scope"), transaction.atomic():
            Line.objects.create(journal_id=journal["id"], account=foreign_account, debit=1, credit=0)

    def test_parallel_posts_cannot_exceed_credit_or_allocation(self):
        def race(intents, error):
            barrier = Barrier(2)

            def worker(intent):
                close_old_connections()
                try:
                    barrier.wait(timeout=10)
                    post(self.checker, self.tenant, intent)
                    return "posted"
                except ValidationError as exc:
                    self.assertIn(error, str(exc))
                    return "blocked"
                finally:
                    connections.close_all()

            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertCountEqual(list(pool.map(worker, intents)), ["posted", "blocked"])

        race([self.doc(self.ar, "60.00", self.income, number) for number in ("I1", "I2")], "Credit limit")
        item = OpenItem.objects.get(intent__journal__isnull=False).pk
        race([self.allocate(self.ar, "40.00", [(item, "40.00")]) for _ in range(2)], "outstanding")
        self.auth(self.checker)
        self.balances("20.00", "0.00")

    def test_reconciliation_detects_discrepancy(self):
        draft = self.doc(self.ar, "25.00", self.income, "I1")
        self.posted(draft)
        OpenItem.objects.filter(intent_id=draft).update(amount="24.00")
        row = self.report("finance-reconcile")[0]
        self.assertEqual((row["subledger"], row["gl"], row["difference"], row["matched"]),
                         ("24.00", "25.00", "1.00", False))
