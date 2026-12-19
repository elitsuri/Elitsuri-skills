# StockDesk Pro — Architecture

## Principles
- **Local first:** a single SQLite file, no external server, no dependencies (stdlib only).
- **Inventory = the sum of movements:** there is no `on_hand` field that can be overwritten; every change is
  a movement with a kind, quantity, unit cost, reference, and note. A full audit for free.
- **Money in agorot (int):** no float in money, no rounding errors.
- **Transactions:** purchase order receipt (movements + item updates + status) is
  a single unit — a failure in the middle rolls everything back.

## Layers
| Module | Role |
|---|---|
| `errors` | Domain exceptions: Validation / NotFound / Conflict / InsufficientStock |
| `domain` | Pure validation, PO status transitions, reorder and margin calculations |
| `store` | SQLite: schema, CRUD, movements with non-negative inventory enforcement |
| `services` | Business logic: PO receipt, sale, count, low stock, reorder plan, valuation, dead stock, demo |
| `io_csv` | CSV import/export with formula injection protection |
| `reports` | Markdown reports in Hebrew (with escaping of user data) |
| `cli` | Command-line interface, JSON output, clear exit codes |
| `web` | Local RTL web interface (http.server), CSRF + token + Host check |

## Data Model
`suppliers` ← `products` (optional supplier_id) ← `stock_movements`;
`purchase_orders` (supplier_id) ← `purchase_order_items` (product_id,
qty_ordered, qty_received, unit_cost_agorot). Foreign keys are enabled
(`PRAGMA foreign_keys=ON`), UNIQUE on `products.sku` and `suppliers.name`.

## Main Flows
1. **Order:** `create-po` (draft) → `send-po` → `receive-po` (partial/full)
   → purchase movements + status updated automatically.
2. **Sale:** `sale` → a negative sale movement; if there is not enough stock — rejected without writing.
3. **Stock count:** `adjust --to N` → a count movement for the difference only.
4. **Planning:** `low-stock` / `reorder-plan` groups by supplier with a cost estimate.

## Decisions
- No ORM and no framework: a smaller attack surface, installation = Python only.
- The web is a thin presentation layer over the same services as the CLI — no duplicate logic.
- Final PO statuses (received/cancelled) are not reopened; a correction = a new PO.
