# ConstructionDesk Pro - Architecture

## 1. Shape of the system

ConstructionDesk Pro is a single Python package (`constructiondesk`, src
layout) using only the standard library. One SQLite file is the entire state.
Two thin interfaces, the CLI and a local web dashboard, sit on top of one
service layer that owns every business rule, so a guard cannot be bypassed by
choosing a different front end.

```text
  CLI (argparse)          Web dashboard (http.server)
        \                        /
         \                      /
          Service layer (rules, transactions)
                      |
          Store layer (SQLite, schema, queries)
                      |
          constructiondesk.db  (one file, user-owned)
```

CSV export/import is a third, file-based interface into the same store, with
validation on the way in.

## 2. Modules

- `domain.py` - pure rules with no I/O: money parsing/formatting in integer
  cents, status workflows and allowed transitions, derived values (revised
  contract, invoice state, material on-hand and shortage, task state).
- `errors.py` - the single domain error type; interfaces render it as a
  plain-language refusal and a non-zero exit.
- `store.py` - SQLite connection handling, schema creation/migration,
  row access. Foreign keys are enabled on every connection.
- `services.py` - use cases: create/void/transition operations, each in one
  transaction, checking the guards from SPEC.md before writing.
- `reports.py` - read models: dashboard, budget vs actual, arrears, schedule,
  shortages, cashflow, balances. Pure aggregation over store queries.
- `io_csv.py` - CSV export with formula escaping, and transactional import
  with foreign-key and domain validation.
- `cli.py` - argument parsing and text/JSON rendering. No business rules.
- `web.py` - the local dashboard: token auth, session cookie, CSRF token,
  Host allowlist, security headers, HTML-escaped rendering, entry forms
  backed by the service layer.

## 3. Data model

All tables have integer primary keys. Money columns are `INTEGER` cents with
`_cents` names. Dates are ISO text (`YYYY-MM-DD`), which sorts correctly and
stays human-readable in CSV exports.

| Table | Key fields | Notes |
| --- | --- | --- |
| clients | name, contact, email, phone, address | |
| projects | client_id FK, name, site_address, contract_cents, status, start_date, end_date, manager | revised contract is derived, not stored |
| budget_lines | project_id FK, category, planned_cents, notes | |
| tasks | project_id FK, title, due_date, depends_on_id FK (nullable), milestone, assignee, status, progress_percent | dependency within same project |
| subcontractors | name, trade, contact, phone, email | |
| subcontracts | project_id FK, subcontractor_id FK, trade, agreed_cents, status, start_date, end_date | |
| materials | project_id FK, name, unit, planned_qty_milli, received_qty_milli, used_qty_milli, unit_cost_cents, supplier | quantities are integer milli-units; on-hand and shortage derived |
| expenses | project_id FK, budget_line_id FK (nullable), category, vendor, amount_cents, expense_date, notes, voided, void_reason | void, never delete |
| change_orders | project_id FK, title, description, amount_cents (signed), status | only approved rows affect the contract |
| invoices | project_id FK, number (unique), description, amount_cents, issue_date, due_date, status, void_reason | numbers sequential, never reused |
| payments | invoice_id FK, amount_cents, payment_date, method | overpayment refused in services |
| safety_checks | project_id FK, check_date, inspector, item, result, corrective_due, notes, resolved, resolved_date | only failed checks can be resolved |
| daily_logs | project_id FK, log_date, crew_count, weather, work_done, delays | |

Derived values are computed in `domain.py`/`reports.py` from stored rows
rather than cached in columns. With one local user and project-scale data,
recomputing is cheap, and there is no cached total that can drift from the
rows it summarises.

## 4. Money handling

- Input parsing accepts decimal strings with at most two decimal places and
  converts to integer cents exactly (string arithmetic, no float).
- All storage, comparison and summation is integer cents.
- Formatting divides by 100 only at display time.
- JSON output includes both `*_cents` integers and formatted strings.
- CSV money columns are integer cents, so export/import round-trips exactly.

## 5. Transactions and integrity

- Each CLI command runs as one SQLite transaction: either the whole operation
  (including guard checks that read current totals) commits, or nothing does.
  This is what makes the invoice cap and no-overpayment rules race-free for a
  single local writer.
- Foreign keys are enforced (`PRAGMA foreign_keys = ON`), and CHECK
  constraints backstop the service rules (non-negative quantities, progress
  0-100, positive amounts where required).
- The database uses WAL journaling so the dashboard can read while a CLI
  command writes.
- Schema creation is idempotent (`init` is safe to re-run); a schema version
  marker leaves room for future migrations.

## 6. Interfaces

### CLI

`argparse` with global `--db` and `--json`. Text output is aligned columns for
humans; `--json` emits the same data structurally for scripts. Exit code 0 on
success, non-zero with a one-line reason on a refused operation.

### Web dashboard

`http.server`-based, localhost by default. It renders the same report read
models as the CLI and offers forms for everyday data entry. Forms call the
same service layer as the CLI, so there is still exactly one place where the
guard rules live. Authentication, CSRF, Host checking and header policy are
specified in SECURITY.md.

### CSV

One file per table. Export escapes spreadsheet-formula prefixes; import
validates headers, foreign keys and domain rules and applies in a single
transaction, with `--replace` required to overwrite existing data.

## 7. Packaging

- `pyproject.toml`: setuptools, src layout, `constructiondesk` console script,
  no runtime dependencies, pytest configured with `pythonpath = ["src"]`.
- Sale zip adds `install.bat`, `run.bat` and `build-exe.bat` for Windows. No
  prebuilt EXE is shipped: the build machine is Linux without Wine, so the
  executable is built on the buyer's Windows machine instead.
- `Dockerfile`: `python:3.11-slim`, non-root user, database on a `/data`
  volume, port 8765, token via `CONSTRUCTIONDESK_TOKEN`, health check.
- `Makefile`: `test`, `run`, `demo` and `clean` targets.

## 8. Testing strategy

- Domain tests: money parsing, transitions, derived values, cycle detection.
- Service/store tests: every guard in SPEC.md (invoice cap, overpayment,
  dependency gating, material on-hand, void rules, change-order approval
  limits) including that a refused operation changes nothing.
- CLI tests: end-to-end command sequences against a temporary database,
  including JSON output.
- CSV tests: round trip, formula escaping, failed import leaves data intact.
- Web tests: auth required, CSRF, Host rejection, security headers, escaping
  of user text in HTML.

## 9. Deliberate trade-offs

- **Single writer.** SQLite plus one operator is the target; concurrent
  multi-user editing would need a server product, which this is not.
- **No ORM.** Hand-written SQL in the store layer keeps the schema visible and
  the dependency count at zero.
- **Derived, not cached, totals.** Simpler and always consistent at this
  scale.
- **One service layer, two interfaces.** The CLI suits scripting and bulk
  entry; the dashboard suits quick visual checks and form entry. Both enforce
  identical guards because both call the same services.
