# Phase 6B development acceptance

Status **Pending**. The November 28 verification used synthetic data and disposable PostgreSQL. Increment 1 is based on 13e7d3c66808cdfa9cb43169f4fc1d16a13a39f7. The initial Phase 6B development checkpoint is 26b4933282fdda01eb3e17ce9a531784144d64d3.

| Area | Verified evidence |
| --- | --- |
| Typed HR workflows | Requisition and candidate linkage, course and training linkage, appraisal scoring, and shift scheduling with overlap rejection use independently approved records. Overtime requires an approved employee shift and an effective hourly rule. Two hours at a synthetic PKR 5.00 added PKR 10.00 to payroll. |
| Leave balances | Increment 1 approval posts one linked debit. Two concurrent approvals of one request produce one debit. Insufficient balance rolls back the approval. The development calculation uses inclusive calendar days and approved credits. Historical approvals retain their existing records. |
| Payroll approval and protections | Three distinct actors prepare, review and release accruals. PostgreSQL rejects changes or deletion of posted payslips, changes to posted payroll runs, and edits or deletion of their Finance intents. |
| Bank settlement | An internal PKR handoff summary is available after controller review. Evidence checks match the external reference and full amount. The controller verifies evidence before a separate signatory posts. Concurrent preparation, review and settlement and duplicate release tests passed. |
| GL reconciliation | Per-run reconciliation passed. Live control-account reconciliation for two runs showed PKR 110.00 outstanding in payroll and GL, difference PKR 0.00. An injected independent GL posting increased GL to PKR 111.00 and surfaced a PKR -1.00 difference. |
| Statutory posting | Independent approvals and effective dates drive explicitly synthetic rules. The live combined overtime and statutory journal debited PKR 133.00 and credited PKR 114.00 net pay and PKR 19.00 deductions and employer contributions. Later versions left posted snapshots intact. |

## Open decisions

- **Income tax** Approve employee and entity applicability, effective dates, taxable earnings and exclusions, period and annualization rules, rates or slabs, caps or thresholds, shares where applicable, and rounding.
- **EOBI** Approve covered employees and employers, effective dates, wage base and caps or thresholds, employee and employer shares, and rounding.
- **Social security** Approve jurisdiction and covered employees and employers, effective dates, wage base, thresholds or caps, contribution rates and shares, and rounding.
- **Bank** Supply the approved bank export schema, beneficiary fields, control totals and delivery format. Supply the authoritative statement or confirmation source, required evidence fields and how the controller verifies them. The current summary is an internal handoff and the evidence check validates input consistency.

## Verification

The following Docker Compose command exited 0. Django system checks and migration drift checks passed. Focused HR ran 12 tests in 8.039 seconds. The full suite ran 107 tests in 24.294 seconds, including Phase 4B Finance and Phase 5 Warehouse.

~~~sh
docker compose run --rm --build -e POSTGRES_DB=hr6f_5807b8b5 api sh -c 'python manage.py check && python manage.py makemigrations --check --dry-run && python manage.py migrate --noinput && python manage.py migrate --check && python manage.py migrate --plan && python manage.py test hr --verbosity 2 && python manage.py test core identity masterdata sales finance inventory procurement fulfillment warehouse hr --verbosity 2'
~~~

On a separate disposable copy of the Increment 1 schema, migrations hr.0002 through hr.0004 applied, the migration plan became empty and the upgrade command exited 0. The live API script exited 0 and revoked 29 temporary tokens. Full logs are in C:\Users\DELL\AppData\Local\Temp under tradeeye-phase6b-closeout-hr6f_5807b8b5. The Phase 6B sign-off tag is pending.
