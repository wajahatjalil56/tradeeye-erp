# Warehouse & Inventory

Create warehouses through Master Data. Assign each warehouse to one legal entity through Inventory before posting. Existing locations are reused. Create any missing locations under the assigned warehouse. Register a batch for each entity and product combination. The batch code identifies the lot and the expiry date is optional.

All Inventory endpoints use the existing tenant bearer token and the `inventory` role resource. Use `configure` for warehouse assignments, locations and batches, `post` for posting movements, and `read` for listing and retrieving inventory records.

| Endpoint under `/api/v1/inventory/` | Methods | Purpose |
| --- | --- | --- |
| `warehouses/` | GET, POST | List or configure warehouse assignments using `warehouse` and `entity` IDs. |
| `locations/` | GET, POST | List or create locations using warehouse ID, code and name. |
| `batches/` | GET, POST | List or create lots using entity ID, product ID, code and optional `expiry_date`. |
| `movements/` | GET, POST | List posted movements with ledger entries or post a movement. |
| `balances/` | GET | Sum stock by entity, warehouse, product and batch. |
| `location-balances/` | GET | Show stock by location and batch, including its warehouse, product and entity. |

The warehouse assignment ID identifies the configuration record. Movement source and destination always use location IDs. Each movement handles one batch and one quantity in the product's base unit, with up to three decimal places.

Send `reference` (UUID), `kind`, `entity`, `batch`, `quantity` and the relevant locations. A receipt requires `destination`, an issue requires `source`, and a transfer requires both with different IDs. A transfer may cross warehouses or move stock between locations in the same warehouse, within one legal entity.

New postings return HTTP 201. An identical retry under the same tenant returns the original movement and its ledger entries with HTTP 200. A reference reused with a different payload returns HTTP 409. Insufficient stock returns HTTP 400.

## Subsequent increments

Purchase orders, goods receipt note (GRN) inspection and stock posting are covered in [Procurement and quality inspection](procurement-increment-2.md). That document also tracks the remaining FEFO, supplier invoice and finance valuation work.
