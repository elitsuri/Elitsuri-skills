# StockDesk Pro — TITAN Team Meeting Transcript (2026-12-19)

A real team: a product manager (the spec writer), 4 build agents in parallel, a QA agent,
an independent reviewer, and a fix agent. Each reported in writing; below are the decisions and disagreements
as they were actually reported, with no additions.

## Opening — Product Manager
- A new product, not a duplication: inventory/supplier/purchase order management for a small business.
- One binding spec (`SPEC.md`) before code; each builder receives separate modules
  so they do not overwrite each other. Hebrew RTL, stdlib only, SQLite, agorot as int.
- Inventory derived from movements only; no sending messages to suppliers; no personal details.

## Builders' Reports
- **domain/store builder (38 tests):** added a public `Store.transaction()`
  so that PO receipt can be a single transaction; unknown
  fields are rejected; an SKU must start with a letter/digit.
- **services/CSV builder (23 tests):** `receive_po` writes direct SQL inside
  a SAVEPOINT because Store has no method for updating qty_received; importing an unknown
  supplier creates a supplier (roundtrip); formula protection in export only.
- **reports/web builder (15 tests):** full escaping; one CSRF per server;
  the token is kept in links so navigation does not break; logs are silenced so the token
  does not leak. *(The reviewer disagreed about keeping the token in links — see below.)*
- **CLI/packaging builder (26 tests):** `serve --token` with a fallback to env;
  all the README examples were run end to end; the Dockerfile was not actually built.

## QA
102/102 tests, a full E2E through the CLI (demo, low stock, partial/full PO,
sale, count, dashboard, export/import), web 200 RTL, privacy clean.
A single note: MEETING.md and REPORT.md were missing (written at the end).

## Independent Reviewer — NO-GO
"There is one severe finding that breaks the core promise": two parallel PO receipts
double the inventory (verified: an order of 10 → inventory of 20). In addition: a Hebrew token crashes
every request (`compare_digest` on str), the Host check is disabled exactly in
Docker mode, the token is embedded in every link and in argv, Markdown injection in reports,
unbounded numbers crash import and the CLI with a traceback, and 16 more findings.
The minimum conditions for GO were detailed in writing.

## Fix Agent
Fixed all 17 findings passed to it + 33 regression tests: a
BEGIN IMMEDIATE transaction from the first read, token comparison on bytes, an
HttpOnly cookie instead of a token in links, allowed_hosts for the Host check, escaping
for `[]()!`, a numeric bound of 10^12, PRG (303) after POST, movement signs
enforced, closing a PO without receipt rejected, and more.
An honestly reported exception: an existing test that closed a PO without receipt was updated minimally,
because it and the fix cannot both be satisfied.

## Final Decisions
- GO after fixes: 135/135 tests (102 + 33 regression), independently re-verified
  by the product manager before pushing.
- Documented limitations, not hidden: the cookie contains the token (HttpOnly +
  SameSite=Strict, without Secure because it is local http); without allowed_hosts
  when binding to all interfaces there is no Host check — only token+CSRF.
- No Docker image was actually built in this environment; the Dockerfile was written and checked
  by reading only.
