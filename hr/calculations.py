from decimal import Decimal

from django.conf import settings
from rest_framework.exceptions import ValidationError

from .advanced import SCHEMES, ZERO, money, rule_contribution
from .models import HRRecord


def payroll_snapshots(salaries, tenant, entity, month, end):
    approved = HRRecord.objects.filter(tenant=tenant, entity_id=entity, checker__isnull=False)
    rules = {}
    if settings.HR_DEMO_MODE:
        rules = {
            rule.payload["scheme"]: rule for rule in approved.filter(
                kind="statutory_rule", day__lte=month, payload__payroll_mode="synthetic",
            ).order_by("day", "pk")
        }
    overtime_rules = list(approved.filter(kind="overtime_rule", day__lte=end).order_by("-day", "-pk"))
    overtime = {}
    for row in approved.filter(kind="overtime", employee_id__in=salaries, day__range=(month, end)):
        if "shift" not in row.payload:
            continue
        rule = next((item for item in overtime_rules if item.day <= row.day), None)
        if rule is None:
            raise ValidationError("Approved scheduled overtime requires an effective overtime pay rule")
        amount = money(money(row.payload["units"]) * money(rule.payload["hourly_rate"]))
        overtime.setdefault(row.employee_id, []).append(
            {"record": row.pk, "rule": rule.pk, "amount": str(amount)}
        )

    snapshots, employer_total = [], ZERO
    for employee, salary in salaries.items():
        extras = overtime.get(employee, [])
        allowance = salary.allowance + sum((Decimal(row["amount"]) for row in extras), ZERO)
        gross = salary.basic + allowance
        deduction = salary.deduction
        calculation = {"salary": salary.pk, "overtime": extras, "statutory": {}}
        for scheme in sorted(SCHEMES & rules.keys()):
            rule = rules[scheme]
            base = salary.basic if rule.payload["basis"] == "basic" else gross
            employee_share = rule_contribution(base, rule.payload["rate"], rule.payload)
            employer_share = rule_contribution(base, rule.payload.get("employer_rate", 0), rule.payload)
            deduction += employee_share
            employer_total += employer_share
            calculation["statutory"][scheme] = {
                "rule": rule.pk, "basis_amount": str(base), "employee": str(employee_share),
                "employer": str(employer_share), "mode": "synthetic",
            }
        if deduction > gross or max(allowance, deduction) > Decimal("999999999999.99"):
            raise ValidationError("Calculated payroll exceeds payslip limits")
        snapshots.append({
            "employee_id": employee, "basic": salary.basic, "allowance": allowance,
            "deduction": deduction, "calculation": calculation,
        })
    return snapshots, employer_total
