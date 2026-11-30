# Phase 6B development acceptance

**Development scope accepted** on November 30, 2026 using synthetic fixtures and disposable PostgreSQL 17. Statutory automation and live bank export and payment-evidence integration were approved for deferral and remain in the backlog. Live acceptance is deferred.

The baseline tested code and test checkpoint is `68c8a150d4c3572dd92497e72942c6aaab73dbe4`. It includes the Phase 6B implementation, HR migrations and tests added after the initial development checkpoint `26b4933282fdda01eb3e17ce9a531784144d64d3`. The Increment 1 baseline is `13e7d3c66808cdfa9cb43169f4fc1d16a13a39f7`. The working tree contained no uncommitted Phase 6B code or tests at verification.

## Revised development acceptance

On November 30, 2026, the project owner approved deferring statutory payroll automation and live bank export and payment-evidence integration. Both items remain in the backlog with the inputs and acceptance tests listed under Backlog for live acceptance. This sign-off covers the existing HR workflows, the default controls that block live use, and the explicitly enabled synthetic payroll, bank and GL verification. The local development tag is `phase-6b-hr-payroll-dev-verified`. The live acceptance tag `phase-6b-hr-payroll-verified` remains pending.

The development changes build on `745a2b0ad6f0143b57b8f1ef8f7067cdcb23d63c`, which was the branch HEAD before this work. The existing migrations and cross-batch evidence uniqueness constraint are preserved. This update performs no data migration or journal rewrite.

### Default controls and demo scope

- `HR_DEMO_MODE` defaults to `0`. Outside demo mode, the API rejects synthetic statutory rule creation and approval, statutory estimates, bank batch preparation and review, both bank export layouts, simulated evidence and bank settlement.
- Payroll drafts and read/reconciliation endpoints remain available subject to their existing permissions. Outside demo mode, drafts exclude synthetic statutory amounts and payroll responses report `statutory_status: unconfigured`. New payroll posting is blocked until approved live statutory support is implemented. A permitted retry can return an existing payroll journal without posting again.
- Set `HR_DEMO_MODE=1` only in a dedicated demo or test environment using synthetic data. Payroll responses report `statutory_status: synthetic_only`. The existing bank evidence key and beneficiary settings apply inside demo mode. Demo mode enables the internal summary, `TEST-CSV-v1`, synthetic statutory fixtures and simulated settlement. Bank-specific export and authoritative evidence integration remain backlog work.

### Verification

Docker Compose project `tradeeye-phase6b-dev-verified-20261130-d271` used disposable PostgreSQL 17. Each Django command ran as `docker compose -p <project> run --rm --no-deps api python manage.py <command>`.

| Check | Exit | Result |
| --- | --- | --- |
| `docker compose -p <project> build api` and `docker compose -p <project> up --wait db` | 0 each | API image built and PostgreSQL ready |
| `shell -c 'from django.conf import settings; assert settings.HR_DEMO_MODE is False'` | 0 | Demo mode off by default |
| `shell -c 'from django.conf import settings; assert settings.HR_DEMO_MODE is True'` with `run -e HR_DEMO_MODE=1` | 0 | Demo mode on only by explicit opt-in |
| `check` | 0 | No issues |
| `makemigrations --check --dry-run` | 0 | No changes detected |
| `migrate --noinput`, `migrate --check`, `migrate --plan` | 0 each | Fresh schema applied through HR `0005` and final plan empty |
| `test hr --verbosity 2` | 0 | 20 passed in 9.099 s, 0 failed, 0 skipped |
| `test --verbosity 2` | 0 | 115 passed in 26.773 s, 0 failed, 0 skipped |
| `docker compose -p <project> down --volumes` | 0 | Disposable database removed |

The API regression tests confirmed that default mode rejects the deferred operations even with synthetic configuration and evidence present. A blocked real release created no journal. In demo mode, the synthetic PKR 100,000.00 gross fixture accrued PKR 103,500.00 and settled PKR 97,700.00 net. Payroll payable and GL outstanding were each PKR 0.00 with a PKR 0.00 difference. The same evidence could settle only one batch across different ERP references. Same-batch retries returned the existing settlement journal. The prior verified Increment 1 upgrade still applies to the unchanged migration set.

## Earlier development evidence

| Area | Verified evidence |
| --- | --- |
| Typed HR workflows | Requisition and candidate linkage, course and training linkage, appraisal scoring, and shift scheduling with overlap rejection use independently approved records. Overtime requires an approved employee shift and an effective hourly rule. Two hours at a synthetic PKR 5.00 added PKR 10.00 to payroll. |
| Leave balances | Increment 1 approval posts one linked debit. Two concurrent approvals of one request produce one debit. Insufficient balance rolls back the approval. The development calculation uses inclusive calendar days and approved credits. Historical approvals retain their existing records. |
| Payroll approval and protections | Three distinct actors prepare, review and release accruals. PostgreSQL rejects changes or deletion of posted payslips, changes to posted payroll runs, and edits or deletion of their Finance intents. |
| Bank settlement | An internal PKR handoff summary is available after controller review. Evidence checks match the external reference and full amount. The controller verifies evidence before a separate signatory posts. Concurrent preparation, review and settlement and duplicate release tests passed. |
| GL reconciliation | Per-run reconciliation passed. Live control-account reconciliation for two runs showed PKR 110.00 outstanding in payroll and GL, difference PKR 0.00. An injected independent GL posting increased GL to PKR 111.00 and surfaced a PKR -1.00 difference. |
| Statutory posting | Independent approvals and effective dates drive explicitly synthetic rules. The live combined overtime and statutory journal debited PKR 133.00 and credited PKR 114.00 net pay and PKR 19.00 deductions and employer contributions. Later versions left posted snapshots intact. |

## Backlog for live acceptance

| Backlog item | Status | Approved inputs and acceptance testing required |
| --- | --- | --- |
| Statutory payroll | **Deferred** | Supply approved, effective-dated inputs for income tax, EOBI and social security with expected examples. Income tax inputs must cover employee and entity applicability, taxable earnings and exclusions, period and annualization rules, rates or slabs, caps or thresholds, shares where applicable, and rounding. EOBI inputs must cover employees and employers, wage base, caps or thresholds, employee and employer shares, and rounding. Social security inputs must cover jurisdiction, employees and employers, wage base, thresholds or caps, contribution rates and shares, and rounding. Verify calculations and resulting payroll and GL postings against approved examples before acceptance. |
| Bank export and payment evidence | **Deferred** | Supply the approved bank schema, beneficiary fields, control totals and delivery format. Supply an authoritative bank statement or confirmation source, required evidence fields, matching rules and the controller's verification procedure. Verify the export and evidence workflow with approved bank samples before acceptance. Development tests exercised the internal handoff and synthetic reference and amount matching. |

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

## Acceptance input search and independent rerun

On November 30, 2026, the project files, local refs and Downloads were checked for approved inputs. `TradeEye_ERP_Phase_6B.md` in Downloads describes illustrative statutory logic and the bank settlement workflow. The downloaded enterprise blueprint and architecture documents describe requirements. The repository closeout records development fixtures and an internal bank handoff. No Finance/HR-approved statutory rules or bank-approved export and evidence specification were found in those sources, so no approved source, version or effective date could be recorded for either gate.

- **Statutory input required.** Finance/HR approval reference, rule versions and effective dates for income tax, EOBI and social security. Supply applicability, included and excluded earnings, calculation bases and periods, annualization where applicable, rates or slabs, thresholds and caps, employee and employer shares, rounding, and approved expected payroll and GL results for boundary cases and rule changes.
- **Bank input required.** The bank-approved versioned export layout and effective date, mandatory beneficiary and payment fields, row and batch controls, file and delivery format, and approved sample or validator. Supply the authoritative evidence source, matching fields and tolerances, which field uniquely identifies a payment, the scope of that uniqueness, controller verification steps, and approved example outcomes. A statement ID may identify a document with multiple payments. The specification must identify the payment within that source.

The source tree came from `a13ae2b8b633b27ccc101fbaab7f52158e89b7fc`, which differs from the tested code checkpoint only in this closeout. The rerun used tracked files, synthetic fixtures and disposable PostgreSQL 17. No migrations changed in this follow-up. The Increment 1 upgrade evidence above applies to the same migration set.

| Command | Exit | Observed result |
| --- | --- | --- |
| `docker compose -p <project> build api` | 0 | API image built |
| `docker compose -p <project> up --wait db` | 0 | Disposable PostgreSQL ready |
| `python manage.py check` | 0 | 0 system check issues |
| `python manage.py makemigrations --check --dry-run` | 0 | No changes detected |
| `python manage.py migrate --noinput` | 0 | Fresh schema applied through HR `0004` |
| `python manage.py migrate --check` | 0 | All migrations applied |
| `python manage.py migrate --plan` | 0 | No planned migration operations |
| `python manage.py test hr --verbosity 2` | 0 | 12 passed in 9.577 s, 0 failed, 0 skipped |
| `python manage.py test --verbosity 2` | 0 | 107 passed in 40.821 s, 0 failed, 0 skipped |
| `docker compose -p <project> down --volumes` | 0 | Disposable database removed |

Each Django command ran through `docker compose -p <project> run --rm --no-deps api`. The evidence probe used a second disposable project with the same API image. Its PostgreSQL startup, fresh migration, synthetic fixture piped into `docker compose -p <probe-project> -f compose.yaml -f <image-override> run --rm -T --no-deps api python manage.py shell`, and volume cleanup each exited 0. The probe exit code confirms successful execution and reproduction of the behavior below.

The rerun reproduced the payroll-to-GL values above for the single run, settled run, two-run control account and deliberate discrepancy. The synthetic statutory and overtime journal balanced at PKR 133.00, with PKR 114.00 net pay and PKR 19.00 in deductions and employer contributions. The stored calculation snapshot was preserved after a later synthetic rule was approved. Statutory liabilities under approved rules remain unverified.

The probe confirmed export access and controller-review gating, rejection of empty or mismatched evidence, and rejection of changes to verified evidence. Resubmitting identical evidence on the same batch was idempotent. Concurrent settlement retries in the HR suite produced one settlement journal. The settled synthetic run had a PKR 0.00 payroll-to-GL difference. The probe also reproduced acceptance of the same synthetic `evidence_id` on two batches with different references, each producing a settlement journal. This probe preceded the cross-batch evidence fix recorded below. The approved payment identifier and uniqueness scope are still required for bank acceptance. The bank file, its controls and the authoritative evidence workflow remain unverified.

### User-supplied bank CSV sample

The following synthetic sample was supplied in the Phase 6B chat on November 30, 2026. A strict Python CSV parse exited 0, found one row with six populated fields, and confirmed a decimal row sum of PKR 97,700.00. The sample has no separate batch control total. Its bank approval reference, version and effective date are pending.

~~~csv
batch_id,payment_reference,employee_code,beneficiary_account,currency,amount
TEST-BATCH-001,TEST-PAY-001,EMP-TEST-001,TEST-ACCOUNT-001,PKR,97700.00
~~~

Confirm whether this is the bank-approved sample and provide the versioned format rules, including how to validate multi-row batches and where the bank expects control totals. The authoritative evidence workflow and payment-identifier uniqueness decision remain pending.

### User-supplied simulated bank confirmation

The November 30, 2026 chat supplied source `SIMULATED_BANK_CONFIRMATION`, evidence ID `TEST-BANK-TXN-001`, status `SIMULATED_DEBIT_CONFIRMED`, and controller review label `TEST_REVIEW_PASSED`. The confirmation matched CSV batch `TEST-BATCH-001`, payment reference `TEST-PAY-001`, currency PKR, and amount 97,700.00. The source is simulated. Its bank approval reference, version and effective date were not supplied.

The current workflow was exercised on a disposable PostgreSQL 17 database using the supplied reference, amount and evidence ID. The fixture matched the external batch ID and currency to the CSV before calling the API. A controller performed the application review and evidence verification. The status and review labels were fixture metadata. The workflow rejected a wrong reference and a one-paisa mismatch. One verification event was recorded after an identical evidence replay. Two concurrent settlement calls returned the same journal. Accrued and paid amounts were both PKR 97,700.00. Payroll and GL outstanding were both PKR 0.00 and the difference was PKR 0.00.

Compose database startup, `python manage.py migrate --noinput`, the fixture piped into `docker compose run --rm -T --no-deps api python manage.py shell`, and database cleanup each exited 0. Bank acceptance still requires the approved export and control rules, confirmation source and review procedure, and unique payment identifier and scope. Statutory acceptance remains pending.

## Cross-batch evidence fix and synthetic verification

The settlement service claims a payment in the same PostgreSQL transaction that posts its settlement journal and links it to the batch. Migration `hr.0005_bankevidenceclaim` adds a unique constraint on provider, stable debit-account identifier and payment ID. ERP batch and payment references are matched during verification. The uniqueness check spans GL account aliases mapped to the same debit account. The controller can reverify a conflicting unposted batch with a different payment ID after another batch has claimed the original key.

For development, set `HR_BANK_EVIDENCE_ACCOUNTS` to a JSON object keyed by the local bank GL account ID. Example value `{"42":{"provider":"TEST-PROVIDER","debit_account":"TEST-DEBIT-001"}}`. Map aliases for the same external debit account to the same provider and debit-account strings. The controller's verification captures those configured values and the submitted bank payment ID. Identifiers are trimmed and case-sensitive. The independent signatory's successful settlement commits the claim and journal together.

### Legacy evidence review

Migration `0005` adds the claim table without rewriting historical evidence, batches or journals. The pre-migration rows lack an authoritative external payment namespace. The settlement gateway blocks reuse of a matching historical posted payment ID on the same account or a known alias. A matching posted ID with unresolved legacy scope requires review. Unposted legacy evidence must be verified with a configured key before settlement.

`python manage.py report_bank_evidence_duplicates` reports confirmed duplicate groups and unresolved cross-account matches using batch and journal IDs. In the upgrade fixture, one duplicate group was reported for batches 1 and 2, with posted journals 4 and 5. Both journals' IDs and GL lines and both historical evidence records matched before and after migration. The configured local `tradeeye-erp` database had no HR migration records or `hr_bankbatch` table. The initial duplicate query exited 3 on the missing table and the follow-up read-only schema check exited 0. There were no Phase 6B claims to assess in that database.

### Regression and reconciliation results

- Batch A settled. Batch B used a different ERP reference and GL account alias for the same configured debit account. Evidence reuse was rejected, no B settlement journal posted and B's payroll and GL payable each stayed PKR 110.00.
- Two batches staged the same key and attempted settlement concurrently. One posted. The other had no settlement journal and later settled after the controller verified a different payment ID. Identical retries on the same batch were idempotent. Wrong references and amounts were rejected. A forced error after creating a journal rolled back the claim and journal, and the subsequent retry succeeded.
- `TEST-CSV-v1` exported two synthetic rows for PKR 110.00 and PKR 52.31. The CSV parsed against the six sample columns and the response reported record count 2 and batch total PKR 162.31. Request it with `?layout=TEST-CSV-v1` on the bank export endpoint and use `HR_TEST_BANK_BENEFICIARIES`, a JSON map from employee IDs to synthetic `TEST-` account identifiers. This test layout uses row suffixes on the ERP batch reference and carries count and total in the `X-Record-Count` and `X-Batch-Total` response headers.
- The synthetic statutory threshold applies the capped basis at or above the qualifying amount. The threshold fixture returned PKR 0.00 just below PKR 100,000.00 and PKR 1,000.00 at the threshold. A half-paisa test rounded to PKR 1,000.01. A February rate change produced a new tax snapshot while January's posted snapshot remained intact.
- For PKR 100,000.00 gross, the employee shares were PKR 2,300.00 and the employer shares were PKR 3,500.00. The accrual debited PKR 103,500.00 and credited PKR 97,700.00 net pay plus PKR 5,800.00 withholding and employer liabilities. After settlement, the run and the payable control account each showed payroll outstanding PKR 0.00, GL outstanding PKR 0.00 and difference PKR 0.00.

### Final Docker Compose rerun

The final rerun used `tradeeye-phase6b-evidence-fix-20261130-e524` and PostgreSQL 17. Each Django command used `docker compose -p <project> run --rm --no-deps api`.

| Command | Exit | Result |
| --- | --- | --- |
| `docker compose -p <project> build api` and `docker compose -p <project> up --wait db` | 0 each | API image built and disposable database ready |
| `python manage.py check` | 0 | 0 system check issues |
| `python manage.py makemigrations --check --dry-run` | 0 | No changes detected |
| `python manage.py migrate --noinput` | 0 | Fresh schema applied through HR `0005` |
| `python manage.py migrate --check` and `python manage.py migrate --plan` | 0 each | All migrations applied and final plan empty |
| `python manage.py test hr --verbosity 2` | 0 | 18 passed in 11.964 s, 0 failed, 0 skipped |
| `python manage.py test --verbosity 2` | 0 | 113 passed in 29.643 s, 0 failed, 0 skipped |
| `docker compose -p <project> down --volumes` | 0 | Disposable database removed |

The initial focused and full runs each exited 1 on a threshold comparison between a string and a Decimal. Converting the base before comparison resolved the error. The final Increment 1 upgrade used `tradeeye-phase6b-evidence-upgrade-20261130-e524` and the tagged Increment 1 code at `13e7d3c66808cdfa9cb43169f4fc1d16a13a39f7`. Using the baseline, prior and final API images in sequence, the database startup, `migrate --noinput` at each schema version, fixture shell checks, `showmigrations hr`, `migrate --check`, `migrate --plan`, before-and-after comparisons and volume cleanup each exited 0. The final plan was empty with HR `0001` through `0005` applied. The Increment 1 sample kept its payroll, payslip, Finance links and leave approval. Its payroll and GL payable were both PKR 110.00 with a PKR 0.00 difference.

**Live acceptance remains deferred.** Bank-specific export and authoritative evidence rules and the Finance/HR-approved statutory rules and expected results still require acceptance testing.

## November 28 verification

The following Docker Compose command exited 0. Django system checks and migration drift checks passed. Focused HR ran 12 tests in 8.039 seconds. The full suite ran 107 tests in 24.294 seconds, including Phase 4B Finance and Phase 5 Warehouse.

~~~sh
docker compose run --rm --build -e POSTGRES_DB=hr6f_5807b8b5 api sh -c 'python manage.py check && python manage.py makemigrations --check --dry-run && python manage.py migrate --noinput && python manage.py migrate --check && python manage.py migrate --plan && python manage.py test hr --verbosity 2 && python manage.py test core identity masterdata sales finance inventory procurement fulfillment warehouse hr --verbosity 2'
~~~

On a separate disposable copy of the Increment 1 schema, migrations hr.0002 through hr.0004 applied, the migration plan became empty and the upgrade command exited 0. The live API script exited 0 and revoked 29 temporary tokens. Full logs are in C:\Users\DELL\AppData\Local\Temp under tradeeye-phase6b-closeout-hr6f_5807b8b5.
