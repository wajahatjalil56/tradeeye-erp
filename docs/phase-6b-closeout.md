# Phase 6B development acceptance

Development verification passed on November 30, 2026 using synthetic fixtures and disposable PostgreSQL 17. Business acceptance remains **Pending** on both approvals below. The sign-off tag `phase-6b-hr-payroll-verified` is pending.

The final tested code and test checkpoint is `68c8a150d4c3572dd92497e72942c6aaab73dbe4`. It includes the Phase 6B implementation, HR migrations and tests added after the initial development checkpoint `26b4933282fdda01eb3e17ce9a531784144d64d3`. The Increment 1 baseline is `13e7d3c66808cdfa9cb43169f4fc1d16a13a39f7`. The working tree contained no uncommitted Phase 6B code or tests at verification.

| Area | Verified evidence |
| --- | --- |
| Typed HR workflows | Requisition and candidate linkage, course and training linkage, appraisal scoring, and shift scheduling with overlap rejection use independently approved records. Overtime requires an approved employee shift and an effective hourly rule. Two hours at a synthetic PKR 5.00 added PKR 10.00 to payroll. |
| Leave balances | Increment 1 approval posts one linked debit. Two concurrent approvals of one request produce one debit. Insufficient balance rolls back the approval. The development calculation uses inclusive calendar days and approved credits. Historical approvals retain their existing records. |
| Payroll approval and protections | Three distinct actors prepare, review and release accruals. PostgreSQL rejects changes or deletion of posted payslips, changes to posted payroll runs, and edits or deletion of their Finance intents. |
| Bank settlement | An internal PKR handoff summary is available after controller review. Evidence checks match the external reference and full amount. The controller verifies evidence before a separate signatory posts. Concurrent preparation, review and settlement and duplicate release tests passed. |
| GL reconciliation | Per-run reconciliation passed. Live control-account reconciliation for two runs showed PKR 110.00 outstanding in payroll and GL, difference PKR 0.00. An injected independent GL posting increased GL to PKR 111.00 and surfaced a PKR -1.00 difference. |
| Statutory posting | Independent approvals and effective dates drive explicitly synthetic rules. The live combined overtime and statutory journal debited PKR 133.00 and credited PKR 114.00 net pay and PKR 19.00 deductions and employer contributions. Later versions left posted snapshots intact. |

## Open approvals

| Approval | Status | Approved inputs and acceptance testing required |
| --- | --- | --- |
| Statutory payroll | **Pending** | Supply approved, effective-dated inputs for income tax, EOBI and social security with expected examples. Income tax inputs must cover employee and entity applicability, taxable earnings and exclusions, period and annualization rules, rates or slabs, caps or thresholds, shares where applicable, and rounding. EOBI inputs must cover employees and employers, wage base, caps or thresholds, employee and employer shares, and rounding. Social security inputs must cover jurisdiction, employees and employers, wage base, thresholds or caps, contribution rates and shares, and rounding. Verify calculations and resulting payroll and GL postings against approved examples before acceptance. |
| Bank export and payment evidence | **Pending** | Supply the approved bank schema, beneficiary fields, control totals and delivery format. Supply an authoritative bank statement or confirmation source, required evidence fields, matching rules and the controller's verification procedure. Verify the export and evidence workflow with approved bank samples before acceptance. Development tests exercised the internal handoff and synthetic reference and amount matching. |

## November 30 Docker Compose verification

Docker Compose built the final tested checkpoint from tracked files and used disposable PostgreSQL 17. The full suite used Django's default test discovery.

| Check | Result | Exit code |
| --- | --- | --- |
| Compose API build and PostgreSQL startup | Image built and PostgreSQL became healthy | 0 each |
| `python manage.py check` | 0 system check issues | 0 |
| `python manage.py makemigrations --check --dry-run` | No changes detected | 0 |
| Fresh `migrate --noinput`, `migrate --check` and `migrate --plan` | All migrations applied, including HR through `0004`. The final plan was empty. | 0 each |
| `python manage.py test hr --verbosity 2` | 12 passed in 9.587 s, 0 failed, 0 skipped | 0 |
| `python manage.py test --verbosity 2` | 107 passed in 44.000 s, 0 failed, 0 skipped | 0 |

### Increment 1 upgrade

A second disposable Compose database was migrated with the Increment 1 code. Its initial HR migration status showed only `hr.0001_initial` applied. The Increment 1 fixture created and released one synthetic payroll and approved one leave request before the upgrade. The Phase 6B plan and upgrade applied exactly the following migrations.

- `hr.0002_bankbatch_hrrecord`
- `hr.0003_bankbatch_evidence_hrrecord_leave_payroll_controller_and_more`
- `hr.0004_freeze_posted_payroll`

The final HR status showed all four migrations applied and the final migration plan was empty. The before and after snapshots matched for the posted run, Finance intent and journal links, payslip amounts, and the leave approval and checker. The Increment 1 build, PostgreSQL startup, initial migrate and HR status, fixture creation, pre-upgrade plan retry, upgrade migrate, `migrate --check`, final plan and HR status, reconciliation and snapshot comparison each exited 0. The first pre-upgrade plan invocation exited 1 because Compose rejected the `--no-build` flag. The corrected invocation ran before any upgrade migration was applied.

### Payroll-to-GL reconciliation

| Synthetic case | Payroll outstanding | GL outstanding | Payroll less GL |
| --- | --- | --- | --- |
| Single run before settlement | PKR 110.00 | PKR 110.00 | PKR 0.00 |
| Single run after PKR 110.00 settlement | PKR 0.00 | PKR 0.00 | PKR 0.00 |
| Two runs in the control account | PKR 110.00 | PKR 110.00 | PKR 0.00 |
| Two runs after an independent PKR 1.00 GL credit | PKR 110.00 | PKR 111.00 | PKR -1.00 |
| Posted Increment 1 run after upgrade | PKR 110.00 | PKR 110.00 | PKR 0.00 |

The statutory and overtime fixture posted PKR 133.00 in debits, balanced by PKR 114.00 net pay and PKR 19.00 in deductions and employer contributions.

## November 28 verification

The following Docker Compose command exited 0. Django system checks and migration drift checks passed. Focused HR ran 12 tests in 8.039 seconds. The full suite ran 107 tests in 24.294 seconds, including Phase 4B Finance and Phase 5 Warehouse.

~~~sh
docker compose run --rm --build -e POSTGRES_DB=hr6f_5807b8b5 api sh -c 'python manage.py check && python manage.py makemigrations --check --dry-run && python manage.py migrate --noinput && python manage.py migrate --check && python manage.py migrate --plan && python manage.py test hr --verbosity 2 && python manage.py test core identity masterdata sales finance inventory procurement fulfillment warehouse hr --verbosity 2'
~~~

On a separate disposable copy of the Increment 1 schema, migrations hr.0002 through hr.0004 applied, the migration plan became empty and the upgrade command exited 0. The live API script exited 0 and revoked 29 temporary tokens. Full logs are in C:\Users\DELL\AppData\Local\Temp under tradeeye-phase6b-closeout-hr6f_5807b8b5.
