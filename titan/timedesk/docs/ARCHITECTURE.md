# TimeDesk — Architecture

Standard library only, Python 3.11+. No build step, no dependencies.

```
src/timedesk/
  __init__.py    package metadata + error re-exports
  __main__.py    python -m timedesk
  errors.py      typed user-facing errors
  domain.py      pure logic: validation, Decimal math, rounding, alerts
  store.py       SQLite persistence (one file, thread-safe)
  services.py    business operations + timer state machine + demo seed
  reports.py     monthly report, text/HTML rendering, stdlib PDF writer
  io_csv.py      CSV export/import with duplicate-safe re-import
  cli.py         argparse CLI (thin adapter over services)
  web.py         Hebrew RTL web UI (thin adapter, token + CSRF + Host checks)
tests/           unittest suites mirroring the modules
```

## Layering rules

- `domain.py` does no I/O. Every number rule lives there and is unit
  tested without a database.
- `store.py` is the only module that speaks SQL. Money columns are
  stored as TEXT (exact `Decimal` strings) so floats never appear.
  A re-entrant lock guards the connection so the threaded web server
  and CLI logic can share one `Store`.
- `services.py` owns transactions of meaning: the timer state machine,
  entry creation (rounding + rate snapshot + amount), dashboard and
  alert fact-gathering, settings validation, and the demo seed. The
  clock is injectable, which makes time-dependent tests deterministic.
- `cli.py` and `web.py` are adapters: parse input, call services,
  format output. They contain no business rules, so CLI and web can
  never disagree about money.

## Data model

SQLite tables: `clients`, `projects` (FK → clients), `entries`
(FK → projects), `timer` (singleton row, `CHECK (id = 1)`),
`settings` (key/value). Unique indexes on `lower(name)` for clients
and `(client_id, lower(name))` for projects; indexes on entry date
and project. Foreign keys are enforced; deletes are `RESTRICT` so a
client/project with history cannot vanish. The database file is
created with mode `0600` and WAL journaling.

Timestamps are stored as ISO 8601 with UTC offset; `entry_date` is the
local start date, which makes month filtering a simple prefix match
and keeps the "belongs to its start date" rule explicit.

## PDF generation

`reports.render_report_pdf` writes a minimal valid PDF 1.4 document
by hand: a Courier font object, one content stream per page (45
lines), a pages tree, and a correct xref table. No third-party PDF
library. Built-in fonts are Latin-only, so non-Latin characters are
replaced with `?` in the PDF; the printable HTML view is the Hebrew
path (browser print → PDF).

## Web server

`http.server.ThreadingHTTPServer` with a custom handler. See
`SECURITY.md` for the auth/CSRF/Host/throttling design. The running
timer's elapsed clock ticks in the browser from the server-provided
start epoch; the server remains the source of truth on stop.

## Testing strategy

- `test_domain.py` — money/rounding/validation/alert rules (pure).
- `test_services.py` — state machine, entries, dashboard, settings,
  seed, persistence, file permissions.
- `test_reports_csv.py` — VAT math, HTML escaping/RTL, PDF structure,
  CSV round trips and error lines.
- `test_cli.py` — end-to-end CLI flows in a temp database.
- `test_web.py` — real HTTP against a loopback server: auth, CSRF,
  Host allowlist, headers, actions, escaping.

158 tests, all standard library, deterministic via injected clocks.
