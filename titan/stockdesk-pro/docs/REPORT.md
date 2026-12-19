# StockDesk Pro — Release Report (2026-12-19)

## What was built
A local system with a Hebrew RTL interface for managing inventory, suppliers, and purchase orders for a small business:
a product catalog (SKU, cost/price in agorot, reorder point), inventory derived
from movements only (purchase/sale/adjustment/return/damage/count, never dropping below
zero), purchase orders with a lifecycle and partial/full receiving in a single transaction,
low-stock alerts and a reorder plan grouped by supplier, inventory valuation, dead stock,
CSV import/export, Markdown reports, a printable order document, a full CLI, and a local
web interface. Python stdlib only, SQLite, no external network and no sending of
messages. Demo data is marked only with the Hebrew prefix meaning "Demo —".

## Team (real)
Product manager + 4 builders in parallel (domain/store, services/CSV,
reports/web, CLI/packaging) + QA + an independent reviewer + a fix agent.
Transcript of the decisions: `docs/MEETING.md`.

## Numbers
- 28 files; about 5,800 lines of code+tests (src+tests), of which 5 are test files.
- **135/135 tests passed** (102 from the build + 33 security regressions), verified
  in an independent run after the fixes.
- E2E via CLI and web was checked by QA (including partial/full PO, overselling
  rejected in Hebrew with no traceback, export/import into a new database).

## Review and fixes
The independent reviewer first gave a **NO-GO**: concurrent double receiving doubles inventory,
a Hebrew token crashes the server, the Host check is disabled in Docker mode, token in links
and in argv, Markdown injection, and more. All 17 findings that were passed on were fixed with
regression tests (locked transaction, token on bytes + HttpOnly cookie,
allowed_hosts, full escaping, numeric bound, PRG). Remaining limitations are documented
in `docs/SECURITY.md`.

## How to run
```bash
python3 -m pip install -e .
stockdesk init && stockdesk seed-demo
stockdesk low-stock
stockdesk serve            # http://127.0.0.1:8000
```
Without installation: `PYTHONPATH=src python3 -m stockdesk --db stockdesk.db low-stock`

## Not tested / limitations
- The Docker image was not actually built in the build environment (the Dockerfile was checked by reading it).
- Single user, no encryption of the DB at rest, no invoices/VAT.
- Backup = copying the DB file while the server is off, the user's responsibility.
