# FEFO picking and dispatch

The API is under `/api/v1/dispatch/` and uses the tenant bearer token. A pick requires a confirmed sales order and a warehouse assigned to that order's legal entity. The warehouse can supply stock across its active locations. Set `location` to restrict the pick to one active location.

| Method and endpoint | Grant |
| --- | --- |
| POST `picks/` | `fulfillment.pick` |
| GET `picks/`, `picks/{id}/` | `fulfillment.read` |
| POST `picks/{id}/dispatch/` | `fulfillment.dispatch` and `inventory.post` |
| GET `dispatches/`, `dispatches/{id}/`, `orders/{id}/fulfillment/` | `fulfillment.read` |

## Draft pick

Send a tenant-unique UUID reference to `POST picks/`. Omit `lines` to request all outstanding quantities. When supplying lines, use the product IDs from the sales order and positive quantities in the product's base unit, with up to three decimal places. The draft records the planned batches and locations and any shortfall. Drafts do not reserve stock.

```json
{
  "reference": "401ea46c-e2bf-464d-bb8c-db330c029230",
  "order": 12,
  "warehouse": 5,
  "lines": [{"product": 8, "quantity": "6.000"}]
}
```

## Batch eligibility and order

- Use positive available balances at active locations for an active product under the sales order's tenant and legal entity. [Stock holds](stock-hold-increment-4.md) reduce available quantity for both preview and posting.
- Compare expiry to Django's local date (Asia/Karachi). A lot expiring today is eligible through today. Expired lots are excluded.
- Allocate dated lots by earliest expiry first, then by lot code and location ID. Allocate undated lots after all eligible dated lots, using the same code and location tie-break. There are currently no product-specific expiry rules.

## Dispatch

Send a separate tenant-unique UUID reference to `POST picks/{id}/dispatch/`. Omit `lines` to dispatch the quantities requested by the draft, or send a subset with quantities up to the corresponding draft amounts. Dispatch is atomic across the requested lines, including when one product spans several batches. If there is a shortfall, revise the quantities in the dispatch request. Use a new pick for any quantity remaining after posting.

```json
{
  "reference": "5aabd348-ebe8-4f04-bcbb-4468064a0626",
  "lines": [{"product": 8, "quantity": "4.000"}]
}
```

Posting locks the order and stock, verifies current eligibility and remaining quantities, and records inventory issues using the current FEFO allocation. The pick detail changes from `draft` to `dispatched`. Read the posted allocations and movement IDs from the dispatch response. The order fulfillment endpoint shows ordered, fulfilled and outstanding quantities per line.

Both draft creation and dispatch return HTTP 201 on first success. An identical retry returns the original response with HTTP 200. Reusing a reference with a changed request or trying to post a second dispatch for the same pick returns HTTP 409. The API exposes posted dispatches as read-only, and PostgreSQL guards reject updates and deletes on dispatch and allocation rows.
