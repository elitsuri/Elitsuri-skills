# CleaningDesk Pro - Architecture

## Principles

- **Local-first**: one SQLite file, no network calls, no accounts.
- **Standard library only**: Python 3.11+; nothing to vendor, nothing
  to break when a dependency is abandoned.
- **Integer cents everywhere**: money is never a float inside the
  system; parsing is strict and VAT uses round-half-up integer math.
- **One contract**: `docs/SPEC.md` defines module boundaries so the
  build team could work in parallel on disjoint files.

## Layers

```
cli.py / web.py        interfaces (argparse, http.server)
reports.py  io_csv.py  read models, CSV snapshot
services.py            business rules, transactions, conflicts
store.py               SQLite schema, transactions, whitelisted CRUD
domain.py / errors.py  validators, money/date/time, exceptions
```

Interfaces never touch SQL. Services own every write and run inside
`Store.transaction()` (BEGIN IMMEDIATE, nested savepoints), so
conflict checks and the writes they guard are atomic - two concurrent
assignments cannot both pass the overlap check.

## Data model

13 tables: settings, clients, sites, cleaners, plans, jobs,
job_checklist, supplies, supply_movements, inspections, charges,
payments, issues. Foreign keys are enforced; CHECK constraints mirror
the domain enums and non-negativity rules as a second line of defense.
Partial unique indexes guarantee one generated job per
(plan, date, start time) and one non-void charge per job.

## Key decisions

- **Half-open time intervals**: a job ending at 10:00 and another
  starting at 10:00 for the same cleaner is allowed; overlap is
  `start_a < end_b and start_b < end_a`.
- **Idempotent generation**: regenerating a plan's jobs over an
  overlapping range creates only the missing occurrences.
- **Checklist snapshot**: each job copies the plan checklist at
  generation time, so editing a plan never rewrites history.
- **Charge totals are stored**, not recomputed, so a later tax-rate
  change does not alter issued charges. Charge status
  (open/partial/paid) is maintained transactionally with payments.
- **CSV formula guard is reversible**: export quotes dangerous leading
  characters, import strips exactly one quote, values round-trip
  byte-for-byte.
- **Profitability** charges labor per completed job
  (minutes x cleaner hourly rate, round-half-up per job) and supplies
  at recorded unit cost.

## Interfaces

CLI: global `--db` before the subcommand; every service/report has a
subcommand; errors exit 1 with `error: ...` on stderr.

Web: ThreadingHTTPServer on 127.0.0.1:8765 by default, token auth
(cookie or Bearer), CSRF token on POST forms, Host allowlist,
security headers, 1 MiB body cap, all output HTML-escaped.
