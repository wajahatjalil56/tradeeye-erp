from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from uuid import uuid4

from django.db import transaction
from django.db.models import Count, Sum
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from finance.models import Account, Intent, Line, Period
from finance.services import post
from identity.models import LegalEntity

from .bank_evidence import check_legacy_claims, claim_evidence, evidence_key
from .bank_export import export_test_csv
from .models import BankBatch, BankEvidenceClaim, Employee, HRRecord, Payroll
from .scope import require_demo
from .services import audit, require


ZERO = Decimal("0.00")
KINDS = {
    "hire", "exit", "requisition", "candidate", "shift", "overtime", "leave_credit",
    "leave_debit", "attendance_correction", "statutory_rule", "appraisal", "course",
    "training", "grievance", "payroll_audit", "overtime_rule",
}
SENSITIVE = {"statutory_rule", "payroll_audit", "grievance", "appraisal", "overtime_rule"}
EMPLOYEE_REQUIRED = {
    "hire", "exit", "shift", "overtime", "leave_credit", "leave_debit",
    "attendance_correction", "appraisal", "training",
}
LEAVE_KINDS = {"leave_credit", "leave_debit"}
SCHEMES = {"income_tax", "EOBI", "social_security"}


def money(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or not ZERO <= amount <= Decimal("999999999999"):
            raise ValueError()
        return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValidationError("Invalid nonnegative amount") from exc


def contribution(base, rate, cap=None):
    amount, percent = money(base), money(rate)
    if percent > 100:
        raise ValidationError("Rate exceeds 100 percent")
    if cap is not None:
        amount = min(amount, money(cap))
    return (amount * percent / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def rule_contribution(base, rate, payload):
    base = money(base)
    if "threshold" in payload and base < money(payload["threshold"]):
        return ZERO
    return contribution(base, rate, payload.get("cap"))


@transaction.atomic
def record(user, tenant, entity, kind, key, day, payload, employee=None):
    if kind not in KINDS or not key or len(key) > 100 or not isinstance(payload, dict):
        raise ValidationError("Invalid HR record")
    require(user, tenant, "advanced_sensitive_write" if kind in SENSITIVE else "advanced_write")
    if kind == "statutory_rule":
        require_demo("Synthetic statutory rules")
    if not LegalEntity.objects.filter(tenant=tenant, pk=entity).exists():
        raise ValidationError("Invalid legal entity")
    if employee is not None and not Employee.objects.filter(tenant=tenant, entity_id=entity, pk=employee).exists():
        raise ValidationError("Invalid employee")
    if kind in EMPLOYEE_REQUIRED and employee is None:
        raise ValidationError("Employee required")
    if kind in LEAVE_KINDS | {"overtime"} and money(payload.get("units")) <= ZERO:
        raise ValidationError("Positive units required")
    from .workflows import validate_payload

    validate_payload(kind, payload, day)
    if kind in LEAVE_KINDS and key.startswith("legacy-leave:"):
        raise ValidationError("Reserved leave reference")
    if kind == "statutory_rule":
        if (
            payload.get("scheme") not in SCHEMES or not isinstance(payload.get("authority"), str)
            or not payload["authority"].strip() or employee is not None
        ):
            raise ValidationError("Supply a scheme and policy reference for the legal entity")
        contribution(0, payload.get("rate"), payload.get("cap"))
        if "payroll_mode" in payload:
            if payload["payroll_mode"] != "synthetic" or payload.get("basis") not in {"basic", "gross"}:
                raise ValidationError("Payroll rules require synthetic mode and a calculation basis")
            contribution(0, payload.get("employer_rate", 0), payload.get("cap"))
        if "threshold" in payload:
            if payload.get("payroll_mode") != "synthetic":
                raise ValidationError("A threshold requires synthetic mode")
            money(payload["threshold"])
    obj, created = HRRecord.objects.get_or_create(
        tenant=tenant, entity_id=entity, kind=kind, key=key,
        defaults={"day": day, "payload": payload, "employee_id": employee, "maker": user},
    )
    if not created and (obj.day, obj.payload, obj.employee_id) != (day, payload, employee):
        raise ValidationError("Conflicting reference")
    if created:
        audit(user, tenant, "advanced_create", obj)
    return obj


def leave_entries(employee):
    return HRRecord.objects.filter(
        tenant_id=employee.tenant_id, entity_id=employee.entity_id, employee=employee,
        checker__isnull=False, kind__in=LEAVE_KINDS,
    ).order_by("day", "pk")


def leave_delta(item):
    units = money(item.payload["units"])
    return units if item.kind == "leave_credit" else -units


def leave_balance(employee, day):
    return sum((leave_delta(row) for row in leave_entries(employee).filter(day__lte=day)), ZERO)


def validate_leave_debit(employee, obj):
    balance = leave_balance(employee, obj.day) + leave_delta(obj)
    if balance < ZERO:
        raise ValidationError("Insufficient leave balance")
    for later in leave_entries(employee).filter(day__gt=obj.day):
        balance += leave_delta(later)
        if balance < ZERO:
            raise ValidationError("Backdated debit would overdraw a later leave balance")


@transaction.atomic
def approve(user, tenant, pk):
    obj = HRRecord.objects.select_for_update(no_key=True).filter(tenant=tenant, entity__tenant=tenant, pk=pk).first()
    if obj is None:
        raise NotFound("Unknown HR record")
    require(user, tenant, "advanced_sensitive_approve" if obj.kind in SENSITIVE else "advanced_approve")
    if obj.kind == "statutory_rule":
        require_demo("Synthetic statutory rules")
    if obj.maker_id == user.pk:
        raise PermissionDenied("Independent checker required")
    if obj.checker_id is not None:
        return obj
    if obj.employee_id:
        employee = Employee.objects.select_for_update(no_key=True).get(
            pk=obj.employee_id, tenant=tenant, entity_id=obj.entity_id,
        )
        if obj.kind == "leave_debit":
            validate_leave_debit(employee, obj)
        if obj.kind in {"hire", "exit"}:
            if obj.day != timezone.localdate():
                raise ValidationError("Lifecycle changes must take effect today")
            employee.active = obj.kind == "hire"
            employee.save(update_fields=["active"])
    from .workflows import verify_approval

    verify_approval(obj)
    if obj.kind in {"statutory_rule", "overtime_rule"}:
        LegalEntity.objects.select_for_update(no_key=True).get(pk=obj.entity_id, tenant=tenant)
        if HRRecord.objects.filter(
            tenant=tenant, entity_id=obj.entity_id, kind=obj.kind, day=obj.day,
            checker__isnull=False, **({"payload__scheme": obj.payload["scheme"]} if obj.kind == "statutory_rule" else {}),
        ).exists():
            raise ValidationError("A rule is already approved for this scheme and effective date")
    obj.checker = user
    obj.save(update_fields=["checker"])
    audit(user, tenant, "advanced_approve", obj)
    return obj


def estimate(user, tenant, entity, scheme, day, base):
    require(user, tenant, "advanced_sensitive_read")
    require_demo("Statutory estimates")
    rule = HRRecord.objects.filter(
        tenant=tenant, entity_id=entity, entity__tenant=tenant, checker__isnull=False,
        kind="statutory_rule", payload__scheme=scheme, day__lte=day,
    ).order_by("-day").first()
    if rule is None:
        raise ValidationError("No approved rule effective on this date")
    amount = rule_contribution(base, rule.payload["rate"], rule.payload)
    return {"rule": rule.pk, "amount": str(amount)}


def run_payable(run):
    totals = run.slips.aggregate(basic=Sum("basic", default=ZERO), allowance=Sum("allowance", default=ZERO),
                                 deduction=Sum("deduction", default=ZERO))
    net = totals["basic"] + totals["allowance"] - totals["deduction"]
    if run.journal.intent_id != run.intent_id or (
        run.journal.tenant_id, run.journal.entity_id
    ) != (run.tenant_id, run.entity_id):
        raise ValidationError("Payroll journal scope does not match the run")
    if net == ZERO:
        return net, None
    # Increment 1 writes net pay as the first credit. Verify the actual guarded GL line.
    credits = run.journal.entries.filter(credit__gt=ZERO)
    payable = credits.filter(account_id=run.payable_id).first() if run.payable_id else credits.order_by("pk").first()
    if payable is None or payable.credit != net or not Account.objects.filter(
        pk=payable.account_id, tenant_id=run.tenant_id, entity_id=run.entity_id, kind="liability",
    ).exists():
        raise ValidationError("Cannot identify the payroll payable from the posted run")
    return net, payable.account_id


def released_runs(tenant):
    return Payroll.objects.filter(tenant=tenant, entity__tenant=tenant, journal__isnull=False).select_related("journal", "intent")


@transaction.atomic
def prepare_batch(user, tenant, run_id, period_id, bank_id, day, reference):
    require(user, tenant, "bank_prepare")
    require_demo("Bank batch preparation")
    run = released_runs(tenant).select_for_update(of=("self",), no_key=True).filter(pk=run_id).first()
    if run is None:
        raise ValidationError("Released payroll required")
    if not reference or len(reference) > 100:
        raise ValidationError("External bank reference required")
    reference = reference.strip().upper()
    if not reference:
        raise ValidationError("External bank reference required")
    if BankBatch.objects.filter(run=run).exists():
        raise ValidationError("Batch already exists")
    net, payable = run_payable(run)
    if net <= ZERO:
        raise ValidationError("No net payable")
    if not Account.objects.filter(pk=bank_id, tenant=tenant, entity_id=run.entity_id, kind="asset").exists():
        raise ValidationError("Invalid bank account")
    if day < run.intent.date or not Period.objects.filter(
        pk=period_id, tenant=tenant, entity_id=run.entity_id, closed=False, start__lte=day, end__gte=day,
    ).exists():
        raise ValidationError("Settlement requires an open period on or after the accrual date")
    intent = Intent.objects.create(
        tenant=tenant, entity_id=run.entity_id, period_id=period_id, date=day, reference=uuid4(),
        memo="Payroll bank settlement", maker=user,
        lines=[{"account": payable, "debit": str(net), "credit": "0.00"},
               {"account": bank_id, "debit": "0.00", "credit": str(net)}],
    )
    batch = BankBatch.objects.create(run=run, intent=intent, bank_id=bank_id, reference=reference)
    audit(user, tenant, "bank_prepare", batch)
    return batch


def locked_batch(tenant, pk):
    batch = BankBatch.objects.select_for_update(of=("self",), no_key=True).filter(
        pk=pk, run__tenant=tenant, run__entity__tenant=tenant, intent__tenant=tenant,
    ).select_related("intent").first()
    if batch is None:
        raise NotFound("Unknown bank batch")
    return batch


@transaction.atomic
def review_batch(user, tenant, pk):
    require(user, tenant, "bank_review")
    require_demo("Bank batch review")
    batch = locked_batch(tenant, pk)
    if batch.intent.maker_id == user.pk:
        raise PermissionDenied("Independent controller required")
    if batch.controller_id is None:
        batch.controller = user
        batch.save(update_fields=["controller"])
        audit(user, tenant, "bank_review", batch)
    return batch


@transaction.atomic
def settle(user, tenant, pk):
    require(user, tenant, "bank_settle")
    require_demo("Simulated bank settlement")
    batch = locked_batch(tenant, pk)
    if batch.journal_id is None:
        key = batch.evidence.get("payment_key")
        if not key:
            raise PermissionDenied("Controller verification with a configured payment evidence key is required")
        claim_evidence(batch, key)
    journal = post(user, tenant, batch.intent_id, bank_batch_id=batch.pk)
    if batch.journal_id is None:
        batch.journal = journal
        batch.save(update_fields=["journal"])
        audit(user, tenant, "bank_settle", batch)
    return batch


def reconcile(user, tenant, pk):
    require(user, tenant, "payroll_read")
    with transaction.atomic():
        run = released_runs(tenant).filter(pk=pk).first()
        if run is None:
            raise NotFound("Unknown released payroll")
        net, account = run_payable(run)
        batch = BankBatch.objects.select_for_update(of=("self",), no_key=True).filter(run=run).first()
        accrual = run.journal.entries.filter(account_id=account).aggregate(amount=Sum("credit", default=ZERO))["amount"]
        paid = ZERO
        if batch and batch.journal_id:
            paid = Line.objects.filter(journal_id=batch.journal_id, account_id=account).aggregate(
                amount=Sum("debit", default=ZERO),
            )["amount"]
        outstanding = ZERO if batch and batch.journal_id else net
        return {
            "net": str(net), "accrual": str(accrual), "paid": str(paid), "outstanding": str(outstanding),
            "gl_outstanding": str(accrual - paid), "difference": str(outstanding - (accrual - paid)),
        }


def kpis(user, tenant, entity, day):
    require(user, tenant, "advanced_read")
    if not LegalEntity.objects.filter(pk=entity, tenant=tenant).exists():
        raise NotFound("Unknown legal entity")
    breakdown = HRRecord.objects.filter(
        tenant=tenant, entity_id=entity, checker__isnull=False, day__lte=day,
    ).exclude(kind__in=SENSITIVE).values("kind").annotate(total=Count("pk")).order_by("kind")
    return {
        "active_employees": Employee.objects.filter(tenant=tenant, entity_id=entity, active=True).count(),
        "approved_records": {row["kind"]: row["total"] for row in breakdown},
    }

def record_leave_consumption(leave, user):
    employee = leave.employee
    if not leave_entries(employee).exists():
        raise ValidationError("An approved leave entitlement is required")
    debit = HRRecord(
        tenant_id=employee.tenant_id, entity_id=employee.entity_id, employee=employee,
        kind="leave_debit", key=f"legacy-leave:{leave.pk}", day=leave.start,
        payload={"units": str((leave.end - leave.start).days + 1)}, leave=leave,
        maker_id=leave.maker_id, checker=user,
    )
    validate_leave_debit(employee, debit)
    debit.save()
    audit(user, employee.tenant, "leave_consumption", debit)


@transaction.atomic
def export_batch(user, tenant, pk, *, test_csv=False):
    require(user, tenant, "bank_read")
    require_demo("Bank export")
    batch = locked_batch(tenant, pk)
    if batch.controller_id is None:
        raise ValidationError("Controller review is required before export")
    net, _ = run_payable(batch.run)
    if test_csv:
        return export_test_csv(batch, net)
    return {
        "format": "internal-payroll-summary-v1", "batch": batch.pk, "reference": batch.reference,
        "currency": "PKR", "amount": str(net), "payment_date": batch.intent.date,
    }


@transaction.atomic
def verify_evidence(user, tenant, pk, reference, amount, evidence_id):
    require(user, tenant, "bank_review")
    require_demo("Simulated payment evidence")
    batch = locked_batch(tenant, pk)
    if batch.controller_id != user.pk:
        raise PermissionDenied("The batch controller must verify payment evidence")
    net, _ = run_payable(batch.run)
    evidence_id = evidence_id.strip()
    if reference.strip().upper() != batch.reference or amount != net or not 0 < len(evidence_id) <= 100:
        raise ValidationError("Evidence must match the batch reference and payment amount")
    evidence = {"reference": batch.reference, "amount": str(net), "evidence_id": evidence_id}
    if batch.journal_id is not None and all(batch.evidence.get(field) == value for field, value in evidence.items()):
        return batch
    old_key = batch.evidence.get("payment_key")
    if old_key and batch.evidence.get("evidence_id") == evidence_id:
        key = old_key
    else:
        key = evidence_key(batch.bank_id, evidence_id)
    check_legacy_claims(batch, key)
    if BankEvidenceClaim.objects.filter(**key).exclude(batch=batch).exists():
        raise ValidationError("Payment evidence is already claimed by another batch")
    if batch.journal_id is not None or (
        old_key and old_key != key and not BankEvidenceClaim.objects.filter(**old_key).exclude(batch=batch).exists()
    ):
        raise ValidationError("Verified payment evidence cannot be replaced")
    evidence["payment_key"] = key
    if batch.evidence != evidence:
        batch.evidence = evidence
        batch.save(update_fields=["evidence"])
        audit(user, tenant, "bank_evidence_verify", batch)
    return batch


@transaction.atomic
def reconcile_control(user, tenant, entity, account):
    require(user, tenant, "payroll_read")
    control = Account.objects.select_for_update(no_key=True).filter(
        pk=account, tenant=tenant, entity_id=entity, entity__tenant=tenant, kind="liability",
    ).first()
    if control is None:
        raise NotFound("Unknown payroll liability account")
    runs = released_runs(tenant).filter(entity_id=entity)
    outstanding, count = ZERO, 0
    for run in runs:
        net, payable = run_payable(run)
        if payable == control.pk:
            count += 1
            if not BankBatch.objects.filter(run=run, journal__isnull=False).exists():
                outstanding += net
    if not count:
        raise ValidationError("No released payroll runs use this payable account")
    totals = Line.objects.filter(
        account=control, journal__tenant=tenant, journal__entity_id=entity,
    ).aggregate(credit=Sum("credit", default=ZERO), debit=Sum("debit", default=ZERO))
    gl = totals["credit"] - totals["debit"]
    return {"runs": count, "outstanding": str(outstanding), "gl_outstanding": str(gl), "difference": str(outstanding - gl)}
