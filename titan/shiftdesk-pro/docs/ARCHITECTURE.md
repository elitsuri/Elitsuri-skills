# ShiftDesk Pro — Architecture

Version 1.0.0. Python 3.11+ standard library only; SQLite via `sqlite3`;
web UI via `http.server`. No third-party dependencies at runtime or in tests.

## 1. Design principles

1. **Invalid state is unrepresentable.** Domain dataclasses validate on
   construction; the database schema repeats the bounds as CHECK
   constraints. Bad input fails at the boundary with a typed error.
2. **Integers for money and time.** Cents and minutes-since-midnight
   eliminate float rounding from pay and scheduling math. Dates are ISO
   strings, which sort and compare lexicographically — range queries and
   week bucketing need no date arithmetic in SQL.
3. **One writer of SQL.** Only `store.py` contains SQL. Services, reports,
   CSV, CLI, and web code work with domain objects and the store's public
   API, so persistence can evolve without touching business rules.
4. **Business rules live in one place.** Eligibility, auto-assignment,
   lifecycles, and cost math are in `services.Scheduler`. CLI and web are
   thin adapters that parse input, call the service, and render results —
   they cannot accidentally implement a divergent rule.
5. **Determinism.** Auto-assignment tie-breaks end at employee id; list
   queries have explicit `ORDER BY`. Same database + same command = same
   result, which makes behavior testable and supportable.
6. **Fail clean, never partial.** Multi-statement writes run in explicit
   transactions; expected failures are `ShiftDeskError` subclasses mapped
   to clean CLI/web errors without tracebacks.

## 2. Module map

| Module | Responsibility | Depends on |
| --- | --- | --- |
| `errors.py` | `ShiftDeskError` hierarchy: `ValidationError`, `NotFoundError`, `ConflictError`, `AuthError`. | — |
| `domain.py` | Frozen validated dataclasses (`Employee`, `Availability`, `TimeOff`, `ShiftTemplate`, `Shift`, `Assignment`, `SwapRequest`), status vocabularies, bounds, `parse_date`, `week_start_of`, `fmt_minutes`, `fmt_money`, `overlaps`. | `errors` |
| `store.py` | `Store`: schema creation, parameterized CRUD, availability set replacement, status setters, weekly-minutes and employee-shifts queries, transactions, thread lock. | `domain`, `errors` |
| `services.py` | `Scheduler`: generation, eligibility, assign/force/unassign, confirm/decline, swaps, time off, labor cost/overtime, coverage, employee hours; `seed_demo`. | `domain`, `errors`, store API |
| `io_csv.py` | Employee/template CSV export/import: strict headers, bounded parsing, row-level errors, formula-injection guard. | `domain`, `errors`, store API |
| `reports.py` | Read-only Markdown reports + dashboard summary; Markdown escaping. Never mutates state. | `domain`, `errors`, store/scheduler API |
| `web.py` | `make_server` / `serve`: token auth, session cookie, CSRF, Host allowlist, HTML pages and form actions. | `domain`, `reports`, `errors`, store/scheduler API |
| `cli.py` | `argparse` CLI (`main(argv) -> int`): strict date/time/weekday parsing, output formatting, error mapping, `serve` token-from-env rule. | all of the above |
| `__init__.py` / `__main__.py` | `__version__`; `python -m shiftdesk` entry. | `cli` |

Dependency direction is strictly downward in that table: adapters (CLI,
web) depend on services/reports/io, which depend on the store API and
domain; the domain depends on nothing but errors. There are no import
cycles; the few cross-references that could cycle (reports needing a
scheduler for cost, web needing reports) are resolved by constructing the
collaborator from the store at call time.

## 3. Data flow

```
            ┌─────────────┐   ┌─────────────┐
  operator→ │   cli.py    │   │   web.py    │ ← browser (token auth)
            └──────┬──────┘   └──────┬──────┘
                   │  parsed, validated input
            ┌──────▼─────────────────▼──────┐
            │ services.Scheduler            │  rules, lifecycles, cost
            │ reports.*_md   io_csv.*       │  read models, interchange
            └──────┬────────────────────────┘
                   │  domain objects only
            ┌──────▼──────┐
            │  store.py   │  parameterized SQL, transactions
            └──────┬──────┘
            ┌──────▼──────┐
            │   SQLite    │  one file (+ WAL sidecars while running)
            └─────────────┘
```

Typical write path (auto-assign): CLI parses `--from/--to` strictly →
`Scheduler.auto_assign` opens one store transaction → reads templates,
shifts, employees, availability, time off, assignments as domain objects →
applies eligibility + scoring in memory → inserts assignments → commits.
If anything raises, the transaction rolls back and the CLI prints
`Error: ...` with exit 1; the database is untouched.

Typical read path (cost report): CLI → `reports.labor_cost_md` →
`Scheduler.labor_cost` (integer-cent math) → Markdown rendering with
escaped names → stdout.

## 4. Persistence and transactions

- `Store(db_path)` opens SQLite with `foreign_keys = ON`,
  `busy_timeout = 5000`, and for file databases WAL journaling +
  `synchronous = NORMAL`. Schema creation is `CREATE TABLE IF NOT EXISTS`,
  so opening an existing database is a no-op and `init` is idempotent.
  There is no migration framework in v1; the schema is version 1.
- `Store.transaction()` issues `BEGIN IMMEDIATE` (acquiring the write lock
  up front, so read-then-write sequences cannot interleave with another
  writer), commits on success, rolls back on any exception. Nested
  transaction blocks join the outermost one — service methods can compose
  store calls that themselves use transactions without savepoint logic.
- Every query is parameterized. Dynamic SQL is limited to fixed WHERE
  fragments chosen by which optional filters are present, and placeholder
  counts derived from list lengths — never from user text.
- Uniqueness that matters is enforced in the schema, not just in code:
  `UNIQUE(shift_id, employee_id)` on assignments, composite primary key on
  availability windows, foreign keys with deliberate `ON DELETE` behavior
  (cascade for owned rows, `SET NULL` for template/swap-target references).
- Skills are stored as JSON text on the employee row. At small-business
  scale (tens of employees) this avoids a join table and keeps employee
  reads single-row; eligibility checks happen in memory anyway.

## 5. Concurrency model

- **Within one process:** a `Store` is safe to share between threads (the
  web UI's `ThreadingHTTPServer` does exactly this). A re-entrant lock
  serializes all store access, and the transaction depth counter is
  guarded by that lock. The result is effectively serial execution of
  operations — simple, and more than fast enough for a single-operator
  roster tool.
- **Across processes:** SQLite file locking + `busy_timeout` let a CLI
  command and the web server coexist against the same database file;
  writers serialize at the database level. Running two web servers or
  heavy parallel writers against one file is not a supported topology.
- **No background threads, no caches.** Every operation reads current
  state from SQLite. There is nothing to invalidate and no stale roster.

## 6. Key algorithms

- **Eligibility** (services): ordered checks with human-readable reasons;
  see SPEC §3. Reasons are part of the product surface — auto-assign
  aggregates them per unfilled slot.
- **Auto-assignment**: scarcity-first ordering (fewest role/skill-eligible
  employees first among simultaneous shifts), then per-slot candidate
  scoring by (minutes already assigned that week, hourly rate, id).
  Complexity is trivially small at target scale: shifts × headcount ×
  employees eligibility checks, each check scanning that employee's
  windows/time-off/day assignments.
- **Labor cost**: bucket active minutes by employee and Monday-start week,
  split regular/overtime at 2400 minutes, apply the integer formula in
  SPEC §4 with one round-half-up per employee-week.
- **Swap approval**: revalidate-then-move inside one transaction; open
  swaps reuse the auto-assign scoring to pick a replacement.

## 7. Error handling

`ShiftDeskError` subclasses distinguish validation, not-found, conflict,
and auth failures. Adapters map them at the boundary:

- CLI: `Error: <message>` on stderr, exit 1; usage errors exit 2 via
  argparse; success exits 0. Partial CSV import (some rows rejected) also
  exits 1 after printing row errors, so scripts notice.
- Web: domain errors become clean HTML error pages / form messages with
  appropriate status codes; tracebacks are never rendered.
- Store integrity violations that race past a pre-check (e.g. duplicate
  assignment) are translated to `ConflictError`, not leaked as
  `sqlite3.IntegrityError`.

## 8. Security architecture (summary)

Full treatment in [SECURITY.md](SECURITY.md). In brief: mandatory
environment-supplied token for the web UI (constant-time comparison,
Bearer or login-session cookie, token never in URLs), Host-header
allowlist against DNS rebinding, HMAC-derived CSRF tokens on every POST,
256 KiB body cap, GET/POST only, HTML escaping of all user data,
restrictive response headers, CSV formula-injection guarding, Markdown
escaping in reports, parameterized SQL throughout, non-root Docker image.
The database file itself is unencrypted and the operator is trusted.

## 9. Testing strategy

- `unittest` only; every test uses a temporary database (file or
  `:memory:`) and fictional data. No network, no fixtures on disk.
- Layers are tested at their own level: domain validation and store CRUD/
  transactions; scheduler rules (eligibility matrix, auto-assign fairness
  and determinism, swap/time-off lifecycles, overtime math boundaries);
  CSV round trips and hostile inputs; report content and escaping; web
  auth/CSRF/Host/body-cap behavior against a real loopback server; CLI
  end-to-end flows, exit codes, and clean-error guarantees.
- CI runs byte-compilation plus the full suite on Python 3.11 and 3.12.
  The package has zero dependencies, so CI installs nothing.

## 10. Extension points

Deliberate seams for future work, in the order they are likely to be used:

1. **New report**: add a `*_md(store, ...)` function in `reports.py` and a
   `report` kind in the CLI; read-only, no schema change.
2. **New eligibility rule** (e.g. minimum rest between shifts): one ordered
   check in `Scheduler.eligibility` with a reason string; auto-assign,
   manual assign, and swap approval inherit it automatically.
3. **Notifications**: hook the publish path (CLI `publish`, web publish
   action) — the single place a week becomes official.
4. **Per-employee accounts**: replace the shared-token check in `web.py`
   with a user table; services already take explicit employee ids.
5. **Overnight shifts**: the deepest change — domain time-range validation,
   availability coverage, and overlap logic all assume same-day shifts.
   Model as start datetime + duration if this is ever required.
6. **Solver-based assignment**: swap the greedy loop in `auto_assign` for
   an optimizer behind the same return contract (assigned + unfilled with
   reasons); eligibility stays the constraint definition.
7. **Schema evolution**: add a `PRAGMA user_version` migration step in
   `Store.init_schema` when the first schema change is needed; v1
   databases must keep opening.

## 11. Operational notes

- Back up by copying the `.db` file while the server is stopped, or use
  SQLite's online backup; with WAL, copy `*.db`, `*.db-wal`, and
  `*.db-shm` together if copying a live database (see SECURITY.md).
- One database file per business. Demo/experiment data belongs in its own
  file (`--db demo.db`), never mixed into the real roster.
- Logs: the web server is intentionally quiet; the CLI reports results and
  errors on stdout/stderr for scripting. There is no telemetry.
