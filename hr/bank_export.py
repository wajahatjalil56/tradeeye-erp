import csv
import re
from decimal import Decimal
from io import StringIO

from django.conf import settings
from rest_framework.exceptions import ValidationError


TEST_FORMAT = "TEST-CSV-v1"
TEST_FIELDS = ("batch_id", "payment_reference", "employee_code", "beneficiary_account", "currency", "amount")
SAFE_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def export_test_csv(batch, net):
    by_employee = settings.HR_TEST_BANK_BENEFICIARIES
    if not isinstance(by_employee, dict) or not by_employee:
        raise ValidationError("TEST-CSV-v1 requires synthetic beneficiary configuration")
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(TEST_FIELDS)
    total, count = Decimal("0.00"), 0
    for slip in batch.run.slips.select_related("employee").order_by("employee_id"):
        amount = slip.basic + slip.allowance - slip.deduction
        if not amount:
            continue
        employee_code = slip.employee.code
        account = by_employee.get(str(slip.employee_id))
        if not (
            isinstance(account, str) and account.startswith("TEST-")
            and all(SAFE_IDENTIFIER.fullmatch(value) for value in (batch.reference, employee_code, account))
        ):
            raise ValidationError("Invalid or missing synthetic beneficiary data")
        count += 1
        writer.writerow((f"TEST-BATCH-{batch.pk}", f"{batch.reference}-{count}", employee_code, account, "PKR", amount))
        total += amount
    if total != net:
        raise ValidationError("Synthetic export total differs from the payroll payable")
    return output.getvalue(), count, total
