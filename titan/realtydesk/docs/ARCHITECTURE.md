# RealtyDesk — Architecture

## Principles
- Python 3.11+ standard library only; zero third-party dependencies.
- Local-first: one SQLite file is the entire state; no network calls in the
  core; the only server is the optional token-protected local web UI.
- Explainable matching: deterministic scoring with human-readable reasons.
- Layered, testable modules; domain logic has no I/O.

## Modules (`src/realtydesk/`)
| Module | Responsibility |
|---|---|
| `errors.py` | Typed errors (validation, not-found, auth, state) |
| `domain.py` | Client/Property/Match dataclasses + validation, matching scorer, follow-up logic, WhatsApp text, Hebrew labels |
| `store.py` | SQLite persistence (clients/properties tables, JSON list columns), fictional demo seed |
| `services.py` | Two-way add-with-matches workflow, dashboard aggregation, call-back list |
| `reports.py` | Plain-text Hebrew dashboard / call-back / matches / full report |
| `io_csv.py` | CSV export/import with per-row validation |
| `cli.py` | argparse CLI; exit codes 0/1/2 |
| `web.py` | Hebrew RTL web UI on `http.server`, token auth + CSRF (see SECURITY.md) |

## Data flow
CLI/web -> services -> domain validation -> store (SQLite). Matching is
computed on read from current clients/properties, so status or price changes
are reflected immediately and there is no stale match table to maintain.
At solo-agent scale (hundreds to a few thousand records) full recomputation
is effectively instant and always correct.

## Storage
SQLite with `clients` and `properties` tables; list fields (areas,
requirements, features) stored as JSON text; indexes on status and
follow-up date. The connection is usable from web handler threads
(`check_same_thread=False`); writes are short single-statement transactions.

## Testing
`tests/` mirrors the layers: domain/matching/follow-up, store/services,
CLI/CSV, and web auth/pages/actions over real HTTP on an ephemeral port.
Run: `PYTHONPATH=src python -m unittest discover -s tests`.
