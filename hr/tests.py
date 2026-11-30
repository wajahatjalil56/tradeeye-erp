from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import close_old_connections, connections
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from finance.models import Account, Journal, Period
from identity.models import AuditEvent, LegalEntity, Membership, OrgUnit, Role, RolePermission, Tenant
from identity.security import mint_token

from .models import Payroll
from .services import release


@override_settings(HR_DEMO_MODE=True)
class PayrollTests(TransactionTestCase):
    client_class = APIClient

    def setUp(self):
        call_command("install_ledger_guards", verbosity=0)
        suffix = uuid4().hex[:8]
        self.tenant = Tenant.objects.create(name="Synthetic tenant", slug=f"hr-{suffix}")
        self.entity = LegalEntity.objects.create(tenant=self.tenant, name="Main", code="MAIN")
        self.org = OrgUnit.objects.create(tenant=self.tenant, name="Payroll")
        self.maker = self.user(self.tenant, "maker", hr=(
            "employee_write", "attendance_write", "leave_write", "leave_approve",
            "salary_write", "payroll_read", "payroll_prepare", "payroll_release",
        ), finance=("read", "post"))
        self.checker = self.user(self.tenant, "checker", hr=("payroll_read", "payroll_release", "leave_approve"),
                                 finance=("read", "post", "close"))
        self.ordinary = self.user(self.tenant, "ordinary", hr=("employee_read", "attendance_read", "leave_read"))
        self.controller = self.user(self.tenant, "payroll-controller", hr=("payroll_read", "payroll_review"))
        self.finance = self.user(self.tenant, "finance", finance=("read", "post", "draft"))
        self.period = Period.objects.create(
            tenant=self.tenant, entity=self.entity, start=date(2026, 1, 1), end=date(2026, 1, 31),
        )
        self.expense, self.payable, self.withholding = [
            Account.objects.create(tenant=self.tenant, entity=self.entity, code=code, name=code, kind=kind)
            for code, kind in (("PAYROLL", "expense"), ("NETPAY", "liability"), ("DEDUCT", "liability"))
        ]
        self.auth(self.maker)
        self.employee = self.send("hr-employee-list", self.employee_data())["id"]

    def user(self, tenant, code, *, hr=(), finance=()):
        user = get_user_model().objects.create_user(username=f"{code}-{uuid4().hex[:8]}")
        role = Role.objects.create(tenant=tenant, code=code, name=code)
        Membership.objects.create(tenant=tenant, user=user, role=role)
        RolePermission.objects.bulk_create([
            RolePermission(tenant=tenant, role=role, resource=resource, action=action)
            for resource, actions in (("hr", hr), ("finance", finance)) for action in actions
        ])
        return user

    def auth(self, user, tenant=None):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {mint_token(user, tenant or self.tenant)}")

    def send(self, route, data=None, *, args=(), expected=201):
        result = self.client.post(reverse(route, args=args), data or {}, format="json")
        self.assertEqual(result.status_code, expected, result.data)
        return result.data

    def get(self, route, *, args=(), expected=200, **query):
        result = self.client.get(reverse(route, args=args), query)
        self.assertEqual(result.status_code, expected, result.data)
        return result.data

    def employee_data(self, **overrides):
        return {"entity": self.entity.pk, "org_unit": self.org.pk, "code": "E-1",
                "name": "Synthetic employee", "position": "Clerk", **overrides}

    def salary(self, *, effective="2026-01-01", basic="100.00", allowance="20.00", deduction="10.00", expected=201):
        return self.send("hr-salary-list", {
            "employee": self.employee, "effective": effective, "basic": basic,
            "allowance": allowance, "deduction": deduction,
        }, expected=expected)

    def prepare(self, expected=201, **overrides):
        return self.send("hr-payroll-list", {
            "entity": self.entity.pk, "period": self.period.pk, "month": "2026-01-01",
            "expense": self.expense.pk, "payable": self.payable.pk, "withholding": self.withholding.pk,
            **overrides,
        }, expected=expected)

    def test_registry_attendance_leave_and_tenant_scope(self):
        self.send("hr-employee-list", self.employee_data(), expected=400)
        today = timezone.localdate()
        attendance = {"employee": self.employee, "day": today.isoformat(), "present": True}
        self.send("hr-attendance-list", attendance)
        self.send("hr-attendance-list", attendance, expected=400)
        self.send("hr-attendance-list", {**attendance, "day": (today - timedelta(days=1)).isoformat()}, expected=400)
        leave = {"employee": self.employee, "start": today.isoformat(), "end": today.isoformat()}
        from .models import HRRecord

        HRRecord.objects.create(
            tenant=self.tenant, entity=self.entity, employee_id=self.employee, kind="leave_credit",
            key="opening", day=today, payload={"units": "1"}, maker=self.maker, checker=self.checker,
        )
        first = self.send("hr-leave-list", leave)
        overlapping = self.send("hr-leave-list", leave)
        self.send("hr-leave-approve", args=[first["id"]], expected=403)
        self.auth(self.checker)
        result = self.send("hr-leave-approve", args=[first["id"]], expected=200)
        self.assertTrue(result["approved"])
        self.assertEqual(self.send("hr-leave-approve", args=[first["id"]], expected=200), result)
        self.send("hr-leave-approve", args=[overlapping["id"]], expected=400)
        self.assertEqual(AuditEvent.objects.filter(action="hr.leave_approve").count(), 1)
        self.auth(self.ordinary)
        self.assertEqual([row["id"] for row in self.get("hr-employee-list")], [self.employee])
        self.assertEqual(len(self.get("hr-attendance-list")), 1)
        self.assertEqual(len(self.get("hr-leave-list")), 2)

        foreign = Tenant.objects.create(name="Other", slug="hr-foreign")
        org = OrgUnit.objects.create(tenant=foreign, name="Other")
        foreign_user = self.user(foreign, "viewer", hr=("employee_read", "attendance_write", "leave_approve"))
        self.auth(foreign_user, foreign)
        self.get("hr-employee-detail", args=[self.employee], expected=404)
        self.send("hr-attendance-list", attendance, expected=400)
        self.send("hr-leave-approve", args=[first["id"]], expected=404)
        self.auth(self.maker)
        self.send("hr-employee-list", self.employee_data(code="E-2", org_unit=org.pk), expected=400)

    def review_payroll(self, run):
        self.auth(self.controller)
        return self.send("hr-payroll-review", args=[run["id"]], expected=200)

    def test_payroll_snapshot_balances_permissions_and_retry(self):
        self.salary()
        self.salary(effective="2026-01-20", basic="200.00")
        self.salary(deduction="121.00", expected=400)
        self.salary(expected=400)
        run = self.prepare()
        self.assertEqual(run["slips"], [
            {"employee": self.employee, "basic": "100.00", "allowance": "20.00", "deduction": "10.00"},
        ])
        self.salary(effective="2025-12-15", basic="300.00")
        self.prepare(expected=400)
        self.send("hr-payroll-release", args=[run["id"]], expected=403)
        intent = Payroll.objects.get(pk=run["id"]).intent_id
        self.auth(self.ordinary)
        self.get("hr-salary-list", expected=403)
        self.get("hr-payroll-detail", args=[run["id"]], expected=403)
        self.auth(self.finance)
        self.get("hr-salary-list", expected=403)
        self.get("finance-intent-detail", args=[intent], expected=404)
        self.send("finance-intent-post", args=[intent], expected=404)
        self.send("hr-payroll-release", args=[run["id"]], expected=403)
        self.auth(self.checker)
        self.get("hr-salary-list", expected=403)
        self.send("hr-payroll-release", args=[run["id"]], expected=403)
        self.review_payroll(run)
        self.auth(self.checker)
        posted = self.send("hr-payroll-release", args=[run["id"]], expected=200)
        self.assertEqual(posted["slips"], run["slips"])
        self.assertEqual(self.send("hr-payroll-release", args=[run["id"]], expected=200), posted)
        self.assertEqual(Journal.objects.count(), 1)
        self.assertEqual(AuditEvent.objects.filter(action="hr.payroll_release").count(), 1)
        self.auth(self.finance)
        journal = self.get("finance-journal-detail", args=[posted["journal"]])
        self.assertNotIn("slips", journal)
        balances = {row["account"]: row["balance"] for row in self.get(
            "finance-journal-trial-balance", entity=self.entity.pk,
        )}
        self.assertEqual(balances, {self.expense.pk: "120.00", self.payable.pk: "-110.00", self.withholding.pk: "-10.00"})
        self.send("finance-journal-reverse", {
            "period": self.period.pk, "date": "2026-01-31", "reference": str(uuid4()), "reason": "Synthetic",
        }, args=[posted["journal"]], expected=400)

    def test_closed_period_and_missing_salary_leave_no_posting(self):
        self.prepare(expected=400)
        self.assertFalse(Payroll.objects.exists())
        self.salary()
        run = self.prepare()
        self.auth(self.checker)
        self.review_payroll(run)
        self.auth(self.checker)
        self.send("finance-period-close", args=[self.period.pk], expected=200)
        self.send("hr-payroll-release", args=[run["id"]], expected=400)
        self.assertFalse(Journal.objects.exists())
        self.assertIsNone(Payroll.objects.get(pk=run["id"]).journal_id)

    def test_simultaneous_release_creates_one_guarded_journal(self):
        self.salary()
        run = self.prepare()
        self.review_payroll(run)
        barrier = Barrier(2)

        def worker(_):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return release(self.checker, self.tenant, run["id"]).journal_id
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(worker, range(2)))
        self.assertEqual(ids, [Journal.objects.get().pk] * 2)
        self.assertEqual(AuditEvent.objects.filter(action="hr.payroll_release").count(), 1)
