# Procurement and quality inspection

The procurement API is under `/api/v1/procurement/` and uses the existing tenant bearer token. Create the supplier and product in Master Data, assign the warehouse to the legal entity in Inventory, and use an active location in that warehouse.

| Method and endpoint | Required grant |
| --- | --- |
| GET `orders/`, `orders/{id}/`, `receipts/`, `receipts/{id}/` | `procurement.read` |
| POST `orders/` | `procurement.draft` |
| PUT `orders/{id}/lines/` | `procurement.draft` |
| POST `orders/{id}/approve/` | `procurement.approve` |
| POST `orders/{id}/cancel/` | `procurement.cancel` |
| POST `receipts/` | `procurement.receive` |
| POST `receipts/{id}/inspect/` | `procurement.inspect` |
| POST `receipts/{id}/post/` | `procurement.post` and `inventory.post` |

## Purchase order

Send a tenant-unique UUID reference to `POST orders/`. Quantities use the product's base unit and support three decimal places. Each product may appear once per order.

```json
{
  "reference": "92f7871f-3b38-495f-b310-0c2fee47a141",
  "entity": 1,
  "supplier": 2,
  "warehouse": 3,
  "lines": [{"product": 7, "quantity": "10.000"}]
}
```

The order starts in `draft`. Replace draft lines through `PUT orders/{id}/lines/` using a body with the `lines` array. Send an empty JSON object to `approve/` to move from `draft` to `approved`. Approved lines are locked. The `cancel/` action takes an empty JSON object and can cancel a draft or an approved order with no GRNs.

## Goods receipt and inspection

Get the PO line IDs from `GET orders/{id}/`, then submit the receipt to `POST receipts/`. Different lots for the same PO line can be listed separately. Use `expiry_date` in ISO date format when known. The destination location must belong to the receiving warehouse.

```json
{
  "reference": "741b948a-1d9b-4ad1-af4a-c684cae9590b",
  "order": 10,
  "location": 23,
  "lines": [
    {"order_line": 11, "lot_code": "LOT-001", "expiry_date": "2027-06-01", "received_quantity": "6.000"}
  ]
}
```

The GRN moves from `received` to `inspected` to `posted`. Creation reserves the physical quantity against the order and leaves stock unchanged. Get the GRN line IDs from `GET receipts/{id}/` and send the inspection to `POST receipts/{id}/inspect/`. Provide a split for every GRN line. Accepted plus rejected must equal the received quantity on that line.

```json
{
  "lines": [{"line": 15, "accepted_quantity": "4.000", "rejected_quantity": "2.000"}]
}
```

Send an empty JSON object to `POST receipts/{id}/post/`. Posting adds the accepted quantity to Inventory and returns the GRN with its stock movement IDs. Rejected quantities remain on the GRN for audit. The full physical quantity is moved from reserved to received on the PO, including rejected units. For the example, the PO then shows 6 received, 0 reserved and 4 outstanding, with 4 units added to available stock. While a GRN awaits posting, `available_to_receive` subtracts its reservation from the outstanding quantity.

An accepted lot uses the existing batch when its product, entity and lot code match. The expiry supplied by the receipt must match that batch, including when no expiry is set.

Creation returns HTTP 201 with `id` and `reference`. An identical retry returns the same identifiers with HTTP 200. Reusing an order or GRN reference with a different payload returns HTTP 409. A repeated inspection returns the original identifiers and a changed split returns HTTP 409. A posting retry returns the posted GRN and existing movement IDs.

## Subsequent increments

[FEFO picking and dispatch](fefo-dispatch-increment-3.md) covers the stock issue workflow. Supplier invoices and finance inventory valuation are pending.
