# Phase 5 warehouse closeout

Baseline is `phase-5-stock-quarantine-increment-4-verified`. The workspace has no warehouse blueprint or executable Phase 4B AP/payment module. Supplier bills use the existing Finance intent/journal service as the boundary for a future AP and payments integration. The local ledger uses PKR.

## Coverage checklist

| Requirement | Status | Evidence and remaining scope |
| --- | --- | --- |
| Verified Increment 4 baseline | Verified | The tagged baseline reran with 74 passing tests. |
| Warehouse blueprint coverage | Pending | No blueprint was found in the workspace. The supplied closeout request and existing increment docs drove the implementation. A blueprint comparison needs the source document. |
| PO, partial GRN, inspection and remainder closure | Verified | Scenario A verified 10 ordered, 6 received and 4 outstanding. Tests verify concurrent receipts, independent approvals at enrolled warehouses and closure with zero available to receive. |
| Physical quarantine and release | Verified | Scenario A and receiving tests verified GRN-linked retention, supplier ownership, FEFO exclusion, rejected ordinary issue, quantity limits and authorized release. |
| Quarantine supplier return and write-off | Partial | Both disposition commands post bounded issues, but neither disposition has direct end-to-end evidence. |
| Putaway, lot, bin and expiry | Verified | Scenario A transferred 5 units to storage and preserved the lot. Stock tests cover batch, location and expiry. Inputs use base units to three decimal places. |
| Carton and UOM conversion | Pending | The product carton-size field exists. No transaction conversion service is wired into these workflows. |
| Inter-warehouse transit | Verified | Tests verify sender transit, partial receiving, quantity limits, separate discrepancy approval and compatibility with immediate transfers. |
| Cycle counts and ledger variances | Verified | Tests verify expected versus counted stock, different-user approval, stale count rejection, posted ledger variance and concurrency with a direct issue. One session covers one batch/bin. |
| Damage, expiry and general adjustments | Partial | Independent draft/post commands exist. These standalone adjustment variants lack direct posting tests. |
| FEFO, packing, shipment and partial POD | Verified | Scenario B verifies pick through pack, dispatch and partial POD, including split quantities, retained proof reference and no second deduction. |
| Failed/full POD and rejected-return disposal | Partial | Outcome and disposal paths are implemented. Scenario B verifies partial delivery and acceptance of the returned unit. Full/failed POD and rejected-return disposal still need direct verification. |
| Driver and vehicle master integration | Pending | Driver and vehicle are optional reference strings. Dedicated masters were absent. |
| Supplier invoice matching | Verified | Scenario A and tests verify posted-GRN/PO matching, duplicate numbers, concurrent overbilling prevention, retry and rollback of the bill and journal. In-tolerance variance has test evidence. |
| Price-tolerance override | Partial | Above-tolerance matching requires a separate grant and reason. The override path still needs direct verification. |
| Phase 4B AP integration | Pending | No executable AP/payment module was found. The minimum supplier bill credits the configured AP ledger account. Payment, settlement and AP subledger integration remain separate. |
| Inventory costing and GL reconciliation | Verified | Tests verify evidence-backed opening and weighted average. Live scenarios reconcile inventory/GL at PKR 500.00 and PKR 100.00. Unvalued stock is reported explicitly. |
| Access scope and audit | Partial | Cross-tenant denial, entity/warehouse assignment checks, approval roles, retry and rollback are tested. Role grants remain tenant-wide. Per-user warehouse authorization and direct mutation tests for the new audit guards remain open. |
| Reports and printable documents | Partial | Live verification covered inventory/GL reconciliation, OTIF and receiving print. Other report filters, KPI variants and print document types still need direct verification. |
| Local migration and verification | Verified | Two procurement and six warehouse migrations applied to local PostgreSQL. Migration plan is empty. The final Docker Compose run passed 84 tests, including the concurrent count/issue test. |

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
| `pack` | pick, lines of product/quantity, optional route, trip, driver_reference, vehicle_reference and promised_date | pack |
| `ship` | packing | ship |
| `delivery` | shipment, proof reference, lines of allocation/delivered/refused | delivery |
| `inspect-return` | delivery_line, accepted, rejected, location, reason | inspect_return, plus disposition for rejected units |
| `valuation-config` | accounts object, price_tolerance | configure_finance |
| `value-movement` | movement; unit_cost and evidence for receipts without a matched source cost | value |
| `opening-draft` | product, quantity, value, evidence | value_draft |
| `opening-post` | draft operation ID | value |
| `bill-draft` | supplier, number, invoice_date, lines of grn_line/quantity/unit_price | bill_draft |
| `bill-match` | bill, optional exception_reason | bill_match, plus price_exception outside tolerance |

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

Configure distinct Finance accounts `inventory` (asset), `grni` and `ap` (liabilities), `cogs` and `variance` (expenses), and `opening` (equity). Enter optional `unit_cost` on PO lines in PKR per base unit before approval. An accepted GRN receipt uses that agreed price. Direct receipts and title transfers need evidence and an explicit unit cost. Guarded PO accrual journals debit inventory and credit GRNI. Approved supplier bills debit GRNI and any debit price variance, credit AP and use the configured expense account for the opposite variance direction. Price tolerance is an absolute amount per unit.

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

## Local acceptance evidence

- Scenario A used synthetic PO 2 with 10 ordered, 6 received, 5 accepted and 1 supplier-owned unit retained in quarantine. Putaway left 5 in storage. FEFO planned 5 and showed a one-unit shortfall. Matching the eligible supplier bill left 4 outstanding on the PO. The inventory subledger and GL each showed PKR 500.00, with a zero difference.
- Scenario B verified a denied self-release and an authorized release before shipping all 6 units. Dispatch 2 recorded 5 delivered and 1 refused. Inspection restocked that unit. Available inventory ended at 1 and the inventory subledger and GL each showed PKR 100.00, with a zero difference. Billing, shipment, POD, return and return valuation retries preserved the original results.
- The fulfillment endpoint measures posted dispatch quantities. The warehouse delivery report reconciles delivered, refused and received-back quantities. A refusal does not reopen the original sales order.
