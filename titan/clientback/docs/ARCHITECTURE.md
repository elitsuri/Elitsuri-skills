# ClientBack — Architecture

## Principles

1. **Standard library only.** No pip installs, no supply-chain risk,
   runs anywhere Python 3.11+ runs.
2. **Fully local.** One SQLite file; the only socket ever opened is
   the optional local web UI listener. No telemetry, no network
   calls, no accounts.
3. **Pure domain core.** Rhythm, birthday, message, and return logic
   are pure functions of dates and records — trivially testable,
   shared unchanged by CLI and web UI.
4. **Never send.** Message generation is text-only; sending is the
   owner's act in her own WhatsApp. This is a product decision with
   architectural consequences: no messaging integrations, no
   credentials, no spam risk.

## Module map (`src/clientback/`)

| Module | Responsibility |
|---|---|
| `errors.py` | Typed errors (`ValidationError`, `NotFoundError`, `ConflictError`) with user-safe messages |
| `domain.py` | Validation, interval/median computation, rhythm status, cooldown, birthday math, Hebrew message templates, return statistics. No I/O |
| `store.py` | SQLite persistence: schema, CRUD, cascade deletes, search. Dates as ISO text, money as integer cents |
| `services.py` | Application workflow: due list, birthdays, mark-sent dedup, loyalty/revenue/dashboard/report, demo seed |
| `reports.py` | Plain-text dashboard/report formatting for the CLI |
| `io_csv.py` | CSV export/import with row-level validation |
| `cli.py` | argparse CLI; `--db`, `--today`, `--json`; exit codes |
| `web.py` | Hebrew RTL web UI on `http.server`: token auth, sessions, CSRF, host allowlist, security headers |
| `__main__.py` | `python -m clientback` entry point |

## Data flow

```
CLI / Web UI ──> services.ClientBackService ──> domain (pure logic)
                              │
                              └──> store.Store ──> SQLite file
CSV import/export ────────────> store + domain validation
```

Both interfaces construct one `Store` and one `ClientBackService`;
neither contains business rules. The web handler serializes access
with a lock around a shared SQLite connection
(`check_same_thread=False`), which is ample for a single-operator
local UI.

## Key decisions

- **Median interval, not mean:** one holiday or extra visit must not
  distort a client's rhythm. Verified by dedicated tests.
- **Integer cents:** money never touches floats.
- **Cooldown shared by due list and mark-sent:** one rule
  (`domain.recently_messaged`) drives both hiding and the duplicate
  guard, so they cannot disagree.
- **Relative-date demo seed:** the demo always shows 4 due clients
  and 3 birthdays regardless of when it is run.
- **Token from environment only:** never a CLI argument (visible in
  process lists) and never in a URL or log.

## Testing

182 `unittest` tests in `tests/`: domain (validation, interval,
rhythm, cooldown, birthdays incl. leap years, messages, returns),
store/services (CRUD, cascade, persistence, due ordering, dedup,
stats, seed), CLI/CSV (every command, JSON, round-trip, bad rows),
web (auth, CSRF, host allowlist, headers, escaping, form flows).
Run: `make test`.
