# Stock hold and release

Holds apply to a quantity of one batch at one location. They preserve physical on-hand stock. Available stock equals on-hand minus active held quantity. FEFO previews, dispatches, direct issues and transfer sources use available stock. Dispatch recalculates the allocation even if a hold was placed after the draft.

All endpoints use the existing tenant bearer token and the `inventory` role resource. The warehouse must belong to the batch's legal entity and the location must belong to the warehouse. The batch identifies the SKU.

| Method and endpoint under `/api/v1/inventory/` | Grant |
| --- | --- |
| POST `holds/` | `inventory.hold` |
| POST `holds/{id}/release/` | `inventory.release` |
| GET `holds/`, `holds/{id}/` | `inventory.read` |
| GET `availability/`, `location-availability/` | `inventory.read` |

Post a full or partial hold by specifying its exact quantity. Sending a quantity above available stock returns HTTP 400.

```json
{
  "reference": "3b9432ae-4f13-4721-960b-a612aeaa1cc8",
  "entity": 1,
  "warehouse": 5,
  "location": 12,
  "batch": 21,
  "quantity": "3.000",
  "reason": "Quality inspection pending"
}
```

An identical hold retry returns the original record with HTTP 200. A changed payload for the same reference returns HTTP 409. Release returns the full quantity for that one hold to availability. Send a nonblank reason.

```json
{"reason": "Quality inspection passed"}
```

Repeating a release with the original reason returns the same release record. Using a different reason after release returns HTTP 409. Hold detail preserves the hold and release reasons, actors and timestamps. Hold and release audit events are separate from the physical stock ledger.

`availability/` reports quantities by warehouse, product and batch. `location-availability/` reports them by location and batch. Both return `on_hand_quantity`, `held_quantity` and `available_quantity`. Existing balance endpoints continue to report physical on-hand as `quantity`.

## Pending

- Supplier invoices
- Inventory valuation
- Physical receipt of rejected GRN stock into a quarantine location
