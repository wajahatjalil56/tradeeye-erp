from django.conf import settings
from django.db import models
from django.db.models import F, Q


class Employee(models.Model):
    tenant = models.ForeignKey("identity.Tenant", on_delete=models.PROTECT)
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)
    org_unit = models.ForeignKey("identity.OrgUnit", on_delete=models.PROTECT)
    code = models.CharField(max_length=32)
    name = models.CharField(max_length=150)
    position = models.CharField(max_length=100)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="hr_employee_code"),
        ]


class Attendance(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT)
    day = models.DateField()
    present = models.BooleanField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["employee", "day"], name="hr_attendance_day"),
        ]


class Leave(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT)
    start = models.DateField()
    end = models.DateField()
    maker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    checker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True)
    approved = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(end__gte=F("start")), name="hr_leave_dates"),
        ]


class Salary(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT)
    effective = models.DateField()
    basic = models.DecimalField(max_digits=14, decimal_places=2)
    allowance = models.DecimalField(max_digits=14, decimal_places=2)
    deduction = models.DecimalField(max_digits=14, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["employee", "effective"], name="hr_salary_version"),
            models.CheckConstraint(
                condition=Q(basic__gt=0, allowance__gte=0, deduction__gte=0, deduction__lte=F("basic") + F("allowance")),
                name="hr_salary_amount",
            ),
        ]


class Payroll(models.Model):
    tenant = models.ForeignKey("identity.Tenant", on_delete=models.PROTECT)
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)
    month = models.DateField()
    intent = models.OneToOneField("finance.Intent", on_delete=models.PROTECT)
    journal = models.OneToOneField("finance.Journal", on_delete=models.PROTECT, null=True)
    payable = models.ForeignKey("finance.Account", null=True, on_delete=models.PROTECT)
    controller = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "entity", "month"], name="hr_payroll_month"),
        ]


class Payslip(models.Model):
    run = models.ForeignKey(Payroll, on_delete=models.PROTECT, related_name="slips")
    calculation = models.JSONField(default=dict)
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT)
    basic = models.DecimalField(max_digits=14, decimal_places=2)
    allowance = models.DecimalField(max_digits=14, decimal_places=2)
    deduction = models.DecimalField(max_digits=14, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["run", "employee"], name="hr_slip_employee"),
        ]


class HRRecord(models.Model):
    tenant = models.ForeignKey("identity.Tenant", on_delete=models.PROTECT)
    entity = models.ForeignKey("identity.LegalEntity", on_delete=models.PROTECT)
    employee = models.ForeignKey(Employee, null=True, on_delete=models.PROTECT)
    kind = models.CharField(max_length=32)
    key = models.CharField(max_length=100)
    day = models.DateField()
    payload = models.JSONField()
    leave = models.OneToOneField(Leave, null=True, on_delete=models.PROTECT)
    maker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    checker = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "entity", "kind", "key"], name="hr6b_record_key"),
        ]


class BankBatch(models.Model):
    run = models.OneToOneField(Payroll, on_delete=models.PROTECT)
    intent = models.OneToOneField("finance.Intent", on_delete=models.PROTECT)
    journal = models.OneToOneField("finance.Journal", null=True, on_delete=models.PROTECT)
    bank = models.ForeignKey("finance.Account", on_delete=models.PROTECT)
    evidence = models.JSONField(default=dict)
    reference = models.CharField(max_length=100)
    controller = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["bank", "reference"], name="hr6b_bank_ref"),
        ]


class BankEvidenceClaim(models.Model):
    batch = models.OneToOneField(BankBatch, on_delete=models.PROTECT, related_name="evidence_claim")
    provider = models.CharField(max_length=100)
    debit_account = models.CharField(max_length=100)
    payment_id = models.CharField(max_length=100)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["provider", "debit_account", "payment_id"], name="hr_evidence_payment_key"),
        ]
