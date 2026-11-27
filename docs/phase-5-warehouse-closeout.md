# Phase 5 warehouse closeout

**Sign-off pending.** The local checkpoint covers Warehouse and the supplier settlement needed for matched warehouse invoices. The enterprise blueprint is available in the project files. No separate approved Phase 4B acceptance specification was available for comparison.

## Coverage checklist

| Requirement | Status | Implementation and verification |
| --- | --- | --- |
| Verified Increment 4 and warehouse checkpoint | Verified | The Increment 4 tag established the original 74-test baseline. Recorded checkpoint 8213fbc36a7a982ba182334ca05cbbec29c467ce reran with 84 passing tests and was the starting HEAD. |
| PO, partial GRN, inspection and remainder closure | Verified | Scenario A and procurement tests cover 10 ordered, 6 received and 4 outstanding, independent approvals at enrolled sites, concurrent receipts and remainder closure. |
| Physical quarantine, putaway, lot, bin and expiry | Verified | Scenario A retained 1 supplier-owned unit, put away 5 accepted units and preserved the lot. Automated tests verify FEFO exclusion, release permissions and rejection of ordinary issues from quarantine. |
| Supplier return and quarantine write-off | Verified | The final API reduced two retention cases to zero. Supplier-owned return had zero cost. Company write-off reduced inventory and GL by PKR 20.00. Duplicate retries preserved quantities and valuation. |
| Carton and UOM conversion | Verified | Procurement accepts base or whole cartons. PO snapshots the product conversion and GRN reuses it. Tests cover 2 cartons of 6 ordered and 1 carton of 6 received, invalid fractional cartons, preserved snapshots after a master change and PKR 60.00 valuation. Legacy transactions remain in base units. |
| Inter-warehouse transit and cycle counts | Verified | Tests cover partial receipt, discrepancy approval, quantity limits, counted versus expected variance, stale counts and concurrent count posting versus a direct issue. |
| Standalone adjustments | Verified | Maker/checker, reason, classification and valued movement are enforced by warehouse operations. Final API damage adjustment reduced inventory and GL by PKR 20.00 and left 3 units at PKR 60.00. |
| FEFO, packing, shipment and POD | Verified | Scenario B confirms partial delivery and accepted return. Final API also confirms full POD, zero-delivery failed POD, correct retries, permission-gated rejected-return disposal and no second stock issue. |
| Driver and vehicle masters | Verified | Tenant/entity-scoped masters link to packing with immutable codes copied into the original reference fields. Historical strings remain readable. Final API verified master references and printed snapshots. |
| Supplier invoice matching and price exceptions | Verified | Scenario A verified three-way matching and identical retry. Tests cover duplicate invoice numbers, concurrent overbilling, atomic journal rollback and above-tolerance denial without a separate grant and reason. |
| Warehouse AP open items and settlement | Verified | Posted bills generate open items. Maker, Treasury reviewer and Finance signatory are distinct. Final API settled PKR 500.00 in two payments, reconciled at each step and verified approval and retry behavior. Tests cover overpayment, partial/final settlement and atomic rollback after journal creation. |
| Broader Phase 4B acceptance | Pending | The warehouse AP workflow is verified. The enterprise blueprint also describes payment proposals, supplier statement reconciliation and amount-based signatory routing. The approved Phase 4B requirements and operational approval limits are needed to determine which of those controls are part of warehouse sign-off. |
| Inventory costing and GL reconciliation | Verified | Tests cover evidence-backed opening and weighted average. Final API scenarios reconcile inventory and GL at PKR 500.00 and PKR 100.00. Unvalued movements are listed separately. |
| Warehouse scope and audit | Partial | Scoped users passed allowed and denied list, detail, workflow, report, print and two-endpoint transfer tests. New operations record warehouse attribution. Pre-upgrade generic operations without attribution remain restricted to users with tenant-wide access. Historical warehouse matching needs a source of approved warehouse assignments for ambiguous operations. |
| Reports and printable documents | Verified | API checks cover 5 print types, PO and GRN quantities, trace date filtering, near-expiry, threshold, count, transit, carrier and POD results. Stock and reports share warehouse scope. |
| Enterprise blueprint acceptance | Partial | Blueprint §§3 and 7 and the approval matrix were compared. Warehouse physical return handling is verified. Finance credit-note integration and production approval limits need an approved policy or decision confirming whether those controls are part of this closeout. |
| PostgreSQL migrations and final verification | Verified | Final clean PostgreSQL suite and disposable upgrade from the checkpoint schema passed. Pending migration plan was empty. |

## API and approvals

All URLs are under `/api/v1/warehouse/`. Use bearer authentication. Send each command to `POST operations/{command}/` with a UUID `reference`, legal `entity` ID and the fields below. Quantity fields accept decimal strings. Identical retries return the stored response with HTTP 200 and changed requests return HTTP 409. Movement calls also require `inventory.post`. Shipment posting also requires `fulfillment.dispatch`. Journal posting also requires `finance.post`.

| Command | Fields besides entity and reference | Warehouse grant |
| --- | --- | --- |
| `receiving-policy` | warehouse | configure |
| `control-bin` | warehouse, code, name, kind (`quarantine` or `transit`) | configure |
| `close-order` | order, reason | close |
| `retain-rejected` | grn_line, location, quantity, ownership (`supplier` or `company`), reason | retain |
| `quarantine-disposition` | case, quantity, disposition (`release`, `supplier-return`, `write-off`), reason; release also requires destination and supplier title acceptance when applicable | disposition |
| `putaway` | batch, quantity, source, destination | move |
| `transit-dispatch` | batch, quantity, source, destination, transit | move |
| `transit-receive` | shipment, quantity | receive |
| `transit-discrepancy` | shipment, quantity, reason | disposition |
| `count-open` | batch, location | count |
| `count-record` | count, counted, reason | count |
| `count-approve`, `count-post` | count | approve_count, post_count |
| `adjust-draft` | batch, location, quantity, direction (`receipt` or `issue`), classification (`damage`, `expiry`, `correction`), reason | adjust |
| `adjust-post` | draft operation ID | approve_adjustment |
| `pack` | pick, lines of product/quantity, optional route, trip, driver, vehicle, driver_reference, vehicle_reference and promised_date | pack |
| `ship` | packing | ship |
| `delivery` | shipment, proof reference, lines of allocation/delivered/refused | delivery |
| `inspect-return` | delivery_line, accepted, rejected, location, reason | inspect_return, plus disposition for rejected units |
| `valuation-config` | accounts object, price_tolerance | configure_finance |
| `value-movement` | movement; unit_cost and evidence for receipts without a matched source cost | value |
| `opening-draft` | product, quantity, value, evidence | value_draft |
| `opening-post` | draft operation ID | value |
| `bill-draft` | supplier, number, invoice_date, lines of grn_line/quantity/unit_price | bill_draft |
| `bill-match` | bill, optional exception_reason | bill_match, plus price_exception outside tolerance |
| `carrier-resource` | kind (driver or vehicle), code, name | configure_carriers |
| `payment-draft` | supplier, external_reference, payment_date, bank_account, proof, allocations of bill/amount | payment_draft |
| `payment-approve` | payment, reason | treasury_approve |
| `payment-post` | payment | payment_post and finance.post |

Example for `POST operations/retain-rejected/`:

```json
{"reference":"529904b5-e36c-42cb-9880-1cb47e62882d","entity":1,"grn_line":16,"location":25,"quantity":"1.000","ownership":"supplier","reason":"Retained after failed inspection"}
```

Example for `POST operations/delivery/`:

```json
{"reference":"96dd11d5-e488-4222-91c4-e7f142b756e0","entity":1,"shipment":6,"proof":"POD-0006","lines":[{"allocation":31,"delivered":"5.000","refused":"1.000"}]}
```

PO moves draft → approved → optionally closed. GRN moves received → inspected → posted. A retained quarantine case starts with the retained quantity and disposition reduces its remaining quantity. A transit shipment starts with the dispatch quantity and partial receipt or discrepancy reduces remaining stock. Counts move open → counted → approved → posted. For a shipment, packing precedes dispatch, then POD finalizes each allocation and bounds returns. Recording POD makes no stock movement.

Enable `receiving-policy` before using closeout approval controls at a warehouse. It requires a different user for approval of a PO and inspection of a GRN. Separate users are also required for quarantine disposition, transit discrepancy, variance approval, adjustments and Finance author/checker.

## Cost and reconciliation

Configure distinct Finance accounts `inventory` (asset), `grni` and `ap` (liabilities), `cogs` and `variance` (expenses), and `opening` (equity). Enter optional `unit_cost` on PO lines in PKR per selected input unit before approval. An accepted GRN receipt uses that agreed price. Direct receipts and title transfers need evidence and an explicit unit cost. Guarded PO accrual journals debit inventory and credit GRNI. Approved supplier bills debit GRNI and any debit price variance, credit AP and use the configured expense account for the opposite variance direction. Price tolerance is an absolute amount per unit.

Cost pools are per legal entity and SKU. Receipt value is quantity times unit cost, rounded half up to cents. The issue cost is quantity times the current pool value divided by pool quantity, rounded half up. Transfers within an entity preserve the pool and post no GL journal. Supplier-owned quarantine is excluded. Restocked returns use the original issue allocation's unit cost. COGS applies to dispatch issues and their restocked returns. Other approved quantity changes use inventory variance. Costing does not influence FEFO selection.

The physical movement and the independently approved valuation are separate steps. The valuation operation, pool update and guarded Finance journal are atomic. Value movements in ascending ledger movement ID per SKU. Approval can instead open an unvalued SKU at verified company-owned on-hand quantity. The journal posts at the current open period using independently approved evidence and records a movement watermark. No historical journals are silently backfilled. GRNs prior to an opening still require a separate, evidence-backed GRNI reconciliation for invoice matching.

## Reports and printed documents

`GET reports/{report}/?entity=1` requires `warehouse.read`. Reports include stock, expiry, low-stock, transit, quarantine, counts, operations, open-pos, grn-exceptions, losses, trace, pending-pod, delivery, valuation and kpis.

- Stock and operational queues use current state. Expiry reports include expired and near-expiry stock through the chosen cut-off plus `days` (default 30). Low stock compares available stock to `threshold` (default zero).
- Trace, losses and KPIs accept inclusive local-date `from` and `through`. The valuation report reconciles accumulated inventory value and GL through its optional cut-off. Unvalued movements are listed separately.
- Inventory accuracy is exact posted count sessions divided by posted sessions with opening dates in the filter. Fill rate is dispatched units by the end date divided by ordered units for confirmed orders created in range. OTIF is eligible shipments delivered in full by their promised date divided by shipments with a recorded promise and POD in range. Excluded shipments can be reviewed in the delivery and pending-POD reports. Ratios return null for zero denominators.
- `GET print/{document}/{id}/` returns print-ready HTML with the same bearer authentication. Use GRN ID for receiving, pick ID for picking, dispatch ID for dispatch, and operation ID for packing or delivery.

## Migration and rollback

Review the migration plan and take a verified PostgreSQL dump before dev migration. The migrations add receiving policy, operational and financial tables, PO price/closure fields and warehouse audit guards. They do not calculate historical costs. Use the pre-migration dump to restore a disposable dev copy if needed. For a database with posted activity, use corrective operations and Finance reversals. Reversing schema migrations that drop tables or price fields removes their history.

## Warehouse access, carrier references and settlement

Provision a warehouse scope with the audited management command. A scope with an empty warehouse list denies warehouse access. Existing memberships without a scope retain the role's tenant-wide access. Transfers require access to both warehouses. Entity-wide inventory valuation, AP, carrier and KPI reports require every assigned warehouse. Scoped generic operations require warehouse attribution.

~~~text
python manage.py set_warehouse_scope MEMBERSHIP_ID WAREHOUSE_ID [WAREHOUSE_ID ...] --actor USER_ID
~~~

Assign separate payment maker, Treasury reviewer and Finance signatory permissions. The maker provides a payment proof reference and an eligible entity bank asset account. Treasury records an approval reason. The Finance signatory posts the approved allocation. The journal debits AP and credits the bank asset. An allocation above the invoice's remaining balance is rejected. The commands record settlement in the ERP. Actual payment execution is handled externally.

~~~json
{"entity":1,"reference":"68719fde-fffd-4c99-b5d9-7d2d61954f81","supplier":3,"external_reference":"BANK-2026-001","payment_date":"2026-11-28","bank_account":9,"proof":"Payment confirmation reference","allocations":[{"bill":8,"amount":"200.00"}]}
~~~

Use this payload with POST operations/payment-draft/. Use GET reports/ap/?entity=1 to see invoice value, amount paid, remaining balance and status. The through filter applies an inclusive journal-date cutoff. The ap_read grant is required in addition to warehouse.read. The carrier-resources report lists the entity's driver and vehicle masters. Use their IDs when packing or supply the historical free-text reference fields.

## Verification on 2026-11-28

Baseline command, exit 0, 84 tests OK in 24.825 s.

~~~sh
docker compose run --rm --build api python manage.py test core identity masterdata sales finance inventory procurement fulfillment warehouse --verbosity 2
~~~

Final clean PostgreSQL command, exit 0. Django reported no system-check issues, migration drift reported No changes detected, and 89 tests passed in 28.424 s.

~~~sh
docker compose run --rm --build api sh -c "python manage.py check && python manage.py makemigrations --check --dry-run && python manage.py test core identity masterdata sales finance inventory procurement fulfillment warehouse --verbosity 2"
~~~

Focused command, exit 0, 55 tests OK in 20.019 s.

~~~sh
docker compose run --rm --build api python manage.py test warehouse inventory procurement fulfillment --verbosity 2
~~~

The isolated PostgreSQL database whverify_0a86cdcdc was initialized at the checkpoint's procurement.0003 and warehouse.0006 schema. The upgrade applied procurement.0004_goodsreceiptline_input_quantity_and_more, warehouse.0007_operation_warehouses_carrierresource_packing_driver_and_more and warehouse.0008_treasury_approval. Finance ledger guards were installed. The final migrate --check exited 0 and migrate --plan returned No planned migration operations. The development database received no migration during this verification.

The rebuilt API matched 77 workspace source hashes. Warehouse commands and report endpoints were exercised over HTTP using synthetic data. Fixture setup and some source transactions used the same Django services as the API.

| Scenario | Actual result |
| --- | --- |
| A, purchasing and receiving | 10 ordered, 6 received, 5 accepted and stored, 1 supplier-owned unit retained, 4 outstanding. Inventory and GL each PKR 500.00. |
| A, invoice and payments | AP and GL both PKR 500.00 after matching, PKR 300.00 after a PKR 200.00 payment and PKR 0.00 after a PKR 300.00 payment. Posting before Treasury approval failed. The Treasury reviewer could not post. Identical retries returned the original result. |
| B, delivery and accepted return | 6 dispatched, 5 delivered, 1 refused and 1 restocked. Ending available stock 1 unit. Inventory and GL each PKR 100.00. AP and GL each PKR 0.00. Identical POD and return retries returned the original result. |
| Exceptions | Supplier return PKR 0.00, company write-off PKR -20.00 and approved damage issue PKR -20.00. Final quantity 3. Inventory and GL each PKR 60.00. |
| Access and printing | Authorized and denied list, detail, workflow, report and print paths and a two-warehouse transfer were verified. Final API runs revoked all 26 of their temporary tokens. |

All stated AP and inventory reconciliation differences were PKR 0.00. The fulfillment endpoint measures posted dispatch quantities. Warehouse delivery records delivered, refused and received-back quantities. A refusal leaves the original order's fulfillment unchanged.

Verification logs, under C:\Users\DELL\AppData\Local\Temp, include tradeeye-closeout-baseline-64dca667.log, tradeeye-closeout-final-focused.log, tradeeye-closeout-final-treasury-e08faa90.log, tradeeye-closeout-upgrade-whverify_0a86cdcdc.log, tradeeye-closeout-final-upgrade-whverify_0a86cdcdc.log, tradeeye-closeout-live-reports-whverify_0a86cdcdc.log, tradeeye-closeout-final-live-retry-whverify_0a86cdcdc.log and tradeeye-closeout-final-live-b-whverify_0a86cdcdc.log.

The existing PostgreSQL backup passed pg_restore --list with 631 archive entries. The previous Git bundle passed git bundle verify and git bundle list-heads. It preserved complete history, the branch tip at the recorded checkpoint and six prior verified tags. The new bundle records the follow-up branch tip and those verified tags. The Phase 5 sign-off tag remains pending for the partial and pending coverage rows above.
