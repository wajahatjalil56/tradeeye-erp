from calendar import monthrange
from decimal import Decimal
from uuid import uuid4

from django.db import transaction
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from finance.models import Account, Intent, Period
from finance.services import audit as record_audit
from finance.services import post
from identity.models import LegalEntity
from identity.security import authorize

from .models import Employee, Leave, Payroll, Payslip, Salary


def require(user, tenant, action):
    if not authorize(user, tenant, "hr", action):
        raise PermissionDenied("HR permission required")


def audit(user, tenant, action, record):
    record_audit(user, tenant, f"hr.{action}", record)


@transaction.atomic
def approve_leave(user, tenant, pk):
    require(user, tenant, "leave_approve")
    leave = Leave.objects.filter(employee__tenant=tenant, employee__entity__tenant=tenant, pk=pk).first()
    if leave is None:
        raise NotFound("Unknown leave")
    Employee.objects.select_for_update(no_key=True).get(pk=leave.employee_id)
    leave.refresh_from_db()
    if leave.maker_id == user.pk:
        raise PermissionDenied("Independent checker required")
    if leave.approved:
        return leave
    if Leave.objects.filter(
        employee_id=leave.employee_id, approved=True, start__lte=leave.end, end__gte=leave.start,
    ).exists():
        raise ValidationError("Overlapping approved leave")
    from .advanced import record_leave_consumption

    record_leave_consumption(leave, user)
    leave.approved = True
    leave.checker = user
    leave.save(update_fields=["approved", "checker"])
    audit(user, tenant, "leave_approve", leave)
    return leave


@transaction.atomic
def prepare(user, tenant, entity, month, period, expense, payable, withholding):
    require(user, tenant, "payroll_prepare")
    if month.day != 1:
        raise ValidationError("Month must start on day 1")
    if LegalEntity.objects.select_for_update(no_key=True).filter(pk=entity, tenant=tenant).first() is None:
        raise ValidationError("Invalid legal entity")
    end = month.replace(day=monthrange(month.year, month.month)[1])
    if Period.objects.select_for_update().filter(
        pk=period, tenant=tenant, entity_id=entity, closed=False, start__lte=month, end__gte=end,
    ).first() is None:
        raise ValidationError("An open period covering the entire month is required")
    if Payroll.objects.filter(tenant=tenant, entity_id=entity, month=month).exists():
        raise ValidationError("Payroll already prepared")
    kinds = {expense: "expense", payable: "liability", withholding: "liability"}
    selected = dict(Account.objects.filter(
        pk__in=kinds, tenant=tenant, entity_id=entity,
    ).values_list("pk", "kind"))
    if len(kinds) != 3 or kinds != selected:
        raise ValidationError("Use distinct expense, payable and withholding accounts in the legal entity")

    employees = list(Employee.objects.select_for_update(no_key=True).filter(
        tenant=tenant, entity_id=entity, active=True,
    ).order_by("pk"))
    if not employees:
        raise ValidationError("No active employees")
    by_employee = {
        salary.employee_id: salary for salary in Salary.objects.filter(
            employee__in=employees, effective__lte=month,
        ).order_by("employee_id", "-effective").distinct("employee_id")
    }
    if len(by_employee) != len(employees):
        raise ValidationError("An active employee is missing a salary version effective at the start of the month")
    from .calculations import payroll_snapshots

    snapshots, employer = payroll_snapshots(by_employee, tenant, entity, month, end)
    gross = sum(row["basic"] + row["allowance"] for row in snapshots)
    deductions = sum(row["deduction"] for row in snapshots)
    rows = [{"account": expense, "debit": str(gross + employer), "credit": "0.00"}]
    for account, amount in ((payable, gross - deductions), (withholding, deductions + employer)):
        if amount:
            rows.append({"account": account, "debit": "0.00", "credit": str(amount)})
    if gross + employer > Decimal("9999999999999999.99"):
        raise ValidationError("Payroll exceeds the maximum journal entry amount")
    intent = Intent.objects.create(
        tenant=tenant, entity_id=entity, period_id=period, date=end, reference=uuid4(),
        memo="Payroll accrual", maker=user, lines=rows,
    )
    run = Payroll.objects.create(tenant=tenant, entity_id=entity, month=month, intent=intent, payable_id=payable)
    Payslip.objects.bulk_create([Payslip(run=run, **row) for row in snapshots])
    audit(user, tenant, "payroll_prepare", run)
    return run


@transaction.atomic
def review_payroll(user, tenant, pk):
    require(user, tenant, "payroll_review")
    run = Payroll.objects.select_for_update(no_key=True).filter(
        tenant=tenant, entity__tenant=tenant, pk=pk,
    ).select_related("intent").first()
    if run is None:
        raise NotFound("Unknown payroll")
    if user.pk == run.intent.maker_id:
        raise PermissionDenied("Independent payroll controller required")
    if run.journal_id is None and run.controller_id is None:
        run.controller = user
        run.save(update_fields=["controller"])
        audit(user, tenant, "payroll_review", run)
    return run


@transaction.atomic
def release(user, tenant, pk):
    require(user, tenant, "payroll_release")
    run = Payroll.objects.select_for_update(no_key=True).filter(
        tenant=tenant, entity__tenant=tenant, pk=pk,
    ).first()
    if run is None:
        raise NotFound("Unknown payroll")
    journal = post(user, tenant, run.intent_id, payroll_run_id=run.pk)
    if run.journal_id is None:
        run.journal = journal
        run.save(update_fields=["journal"])
        audit(user, tenant, "payroll_release", run)
    return run
