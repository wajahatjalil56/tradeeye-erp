from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier

from django.db import close_old_connections, connections
from django.utils import timezone
from django.test import TransactionTestCase
from rest_framework.exceptions import ValidationError

from finance.models import Journal
from identity.models import AuditEvent, LegalEntity, Tenant

from . import advanced, tests
from .models import BankBatch


class AdvancedTests(TransactionTestCase):
    client_class = tests.PayrollTests.client_class
    user = tests.PayrollTests.user
    auth = tests.PayrollTests.auth
    send = tests.PayrollTests.send
    get = tests.PayrollTests.get
    employee_data = tests.PayrollTests.employee_data
    salary = tests.PayrollTests.salary
    prepare = tests.PayrollTests.prepare
    def setUp(self):
        tests.PayrollTests.setUp(self)
        self.writer = self.user(self.tenant, "advanced-maker", hr=(
            "advanced_write", "advanced_sensitive_write", "bank_prepare",
        ))
        self.reviewer = self.user(self.tenant, "advanced-checker", hr=(
            "advanced_approve", "advanced_sensitive_approve", "advanced_sensitive_read", "advanced_read",
            "bank_review", "leave_read",
        ))
        self.signer = self.user(self.tenant, "signatory", hr=("bank_settle", "payroll_read"),
                                finance=("read", "post"))
        self.bank = self.account_for_bank()

    def account_for_bank(self):
        from finance.models import Account

        return Account.objects.create(tenant=self.tenant, entity=self.entity, kind="asset", code="BANK", name="Bank")

    def record(self, kind, key, payload=None, employee=None, day=None, expected=200):
        self.auth(self.writer)
        return self.send("hr-advanced-records", {
            "entity": self.entity.pk, "employee": employee, "kind": kind, "key": key,
            "payload": payload or {}, "day": (day or timezone.localdate()).isoformat(),
        }, expected=expected)

    def approve(self, record, expected=200):
        self.auth(self.reviewer)
        return self.send("hr-advanced-approve", args=[record["id"]], expected=expected)

    def test_lifecycle_generic_workflows_and_kpis(self):
        self.approve(self.record("exit", "E-out", employee=self.employee))
        self.auth(self.ordinary)
        self.assertFalse(self.get("hr-employee-detail", args=[self.employee])["active"])
        self.approve(self.record("hire", "E-in", employee=self.employee))
        for kind in ("requisition", "candidate", "shift", "overtime", "attendance_correction",
                     "appraisal", "course", "training", "grievance", "payroll_audit"):
            employee = self.employee if kind in advanced.EMPLOYEE_REQUIRED else None
            obj = self.record(kind, kind, {"units": "2"}, employee)
            self.assertEqual(self.record(kind, kind, {"units": "2"}, employee), obj)
            self.record(kind, kind, {"units": "3"}, employee, expected=400)
            self.send("hr-advanced-approve", args=[obj["id"]], expected=403)
            self.approve(obj)
        result = self.get("hr-advanced-kpis", entity=self.entity.pk, day=timezone.localdate().isoformat())
        self.assertEqual(result["active_employees"], 1)
        self.assertEqual(result["approved_records"]["overtime"], 1)
        self.assertNotIn("appraisal", result["approved_records"])

    def test_leave_balance_backdated_and_concurrent_debits(self):
        first, second, third = (date(2026, 1, d) for d in (1, 2, 3))
        self.approve(self.record("leave_credit", "C", {"units": "5"}, self.employee, first))
        self.approve(self.record("leave_debit", "D2", {"units": "2"}, self.employee, third))
        self.approve(self.record("leave_debit", "D1", {"units": "4"}, self.employee, second), expected=400)
        drafts = [self.record("leave_debit", f"race-{i}", {"units": "2"}, self.employee, third) for i in range(2)]

        def consume(key):
            try:
                return advanced.approve(self.reviewer, self.tenant, key).pk
            except ValidationError:
                return None

        results = self.parallel(consume, [row["id"] for row in drafts])
        self.assertEqual(sum(result is not None for result in results), 1)
        self.auth(self.reviewer)
        self.assertEqual(self.get("hr-leave-balance", args=[self.employee], day=third.isoformat())["balance"], "1.00")

    def test_approved_effective_dated_statutory_estimates(self):
        for scheme in advanced.SCHEMES:
            early = self.record("statutory_rule", f"{scheme}-a", {
                "scheme": scheme, "authority": "Synthetic test policy A", "rate": "5", "cap": "8000",
            }, day=date(2026, 1, 1))
            latest = self.record("statutory_rule", f"{scheme}-b", {
                "scheme": scheme, "authority": "Synthetic test policy B", "rate": "10",
            }, day=date(2026, 2, 1))
            self.approve(early)
            query = {"entity": self.entity.pk, "scheme": scheme, "base": "10000.00", "day": "2026-02-01"}
            self.assertEqual(self.get("hr-statutory-estimate", **query), {"rule": early["id"], "amount": "400.00"})
            self.approve(latest)
            self.assertEqual(self.get("hr-statutory-estimate", **query), {"rule": latest["id"], "amount": "1000.00"})
            query["day"] = "2025-01-01"
            self.get("hr-statutory-estimate", **query, expected=400)
            self.auth(self.ordinary)
            self.get("hr-statutory-estimate", **query, expected=403)

    def released(self):
        self.auth(self.maker)
        self.salary()
        run = self.prepare()
        self.auth(self.checker)
        return self.send("hr-payroll-release", args=[run["id"]], expected=200)

    def batch_input(self, run):
        return {
            "run_id": run["id"], "period_id": self.period.pk, "bank_id": self.bank.pk,
            "day": "2026-01-31", "reference": "SYNTHETIC-EXTERNAL-1",
        }

    def test_bank_settlement_reconciliation_and_access(self):
        run = self.released()
        self.auth(self.signer)
        before = self.get("hr-payroll-reconcile", args=[run["id"]])
        self.assertEqual(before, {"net": "110.00", "accrual": "110.00", "paid": "0.00",
                                  "outstanding": "110.00", "gl_outstanding": "110.00", "difference": "0.00"})
        self.auth(self.writer)
        batch = self.send("hr-bank-prepare", self.batch_input(run))
        self.send("hr-bank-prepare", self.batch_input(run), expected=400)
        self.auth(self.signer)
        self.send("hr-bank-settle", args=[batch["id"]], expected=403)
        self.auth(self.reviewer)
        self.send("hr-bank-review", args=[batch["id"]], expected=200)
        self.send("hr-bank-settle", args=[batch["id"]], expected=403)
        self.auth(self.finance)
        intent = BankBatch.objects.get(pk=batch["id"]).intent_id
        self.get("finance-intent-detail", args=[intent], expected=404)
        self.send("finance-intent-post", args=[intent], expected=404)
        self.get("hr-payroll-reconcile", args=[run["id"]], expected=403)
        self.auth(self.signer)
        settled = self.send("hr-bank-settle", args=[batch["id"]], expected=200)
        self.assertEqual(settled, self.send("hr-bank-settle", args=[batch["id"]], expected=200))
        after = self.get("hr-payroll-reconcile", args=[run["id"]])
        self.assertEqual(after, {"net": "110.00", "accrual": "110.00", "paid": "110.00",
                                 "outstanding": "0.00", "gl_outstanding": "0.00", "difference": "0.00"})
        self.assertEqual(Journal.objects.count(), 2)
        self.auth(self.finance)
        self.send("finance-journal-reverse", args=[settled["journal"]], expected=400)
        other = Tenant.objects.create(name="Foreign", slug="foreign-advanced")
        LegalEntity.objects.create(tenant=other, name="Foreign", code="F")
        user = self.user(other, "other-signer", hr=("payroll_read", "bank_settle"), finance=("post",))
        self.auth(user, other)
        self.get("hr-payroll-reconcile", args=[run["id"]], expected=404)
        self.send("hr-bank-settle", args=[batch["id"]], expected=404)

    def test_concurrent_batch_preparation_review_and_settlement(self):
        run = self.released()
        payload = self.batch_input(run)
        payload["day"] = date.fromisoformat(payload["day"])

        def prepare(_):
            try:
                return advanced.prepare_batch(self.writer, self.tenant, **payload).pk
            except ValidationError:
                return None

        results = self.parallel(prepare, range(2))
        batch, = [key for key in results if key is not None]
        self.assertEqual(self.parallel(lambda _: advanced.review_batch(self.reviewer, self.tenant, batch).controller_id,
                                       range(2)), [self.reviewer.pk] * 2)
        journals = self.parallel(lambda _: advanced.settle(self.signer, self.tenant, batch).journal_id, range(2))
        self.assertEqual(journals, [BankBatch.objects.get(pk=batch).journal_id] * 2)
        self.assertEqual(AuditEvent.objects.filter(action="hr.bank_review").count(), 1)
        self.assertEqual(AuditEvent.objects.filter(action="hr.bank_settle").count(), 1)
        self.assertEqual(Journal.objects.count(), 2)

    def parallel(self, action, values):
        barrier = Barrier(2)

        def worker(value):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return action(value)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(worker, values))
