# ClientBack

**Bring back the clients who quietly disappeared.**

ClientBack is a small, fully local win-back tool for hair salons,
cosmeticians, and nail studios. It learns each client's own visit
rhythm — one client comes every three weeks for gel nails, another
every three months for highlights — and every morning it answers one
question: **who should I invite back today?**

For each overdue client it prepares a warm, personal WhatsApp message
in Hebrew, ready to copy and send. ClientBack never sends anything
itself: you send the message from your own WhatsApp, tap "mark as
sent", and the client disappears from the list so nobody gets invited
twice. It also tracks birthdays this week, shows how many clients
actually returned after a message, who your most loyal clients are,
and revenue by treatment this month.

- Python 3.11+ **standard library only** — nothing to install.
- Fully local: one SQLite file, no network, no account, no cloud.
- Two interfaces: a CLI and a Hebrew right-to-left local web UI.
- CSV export/import for backup and migration.
- 182 automated tests.

## Quick start

```bash
cd clientback
export PYTHONPATH=src

python3 -m clientback --db salon.db init
python3 -m clientback --db salon.db seed-demo   # fictional demo data
python3 -m clientback --db salon.db dashboard
python3 -m clientback --db salon.db due         # who to invite back today
python3 -m clientback --db salon.db birthdays
```

The demo seed uses clearly fictional clients (`050-0000001`, …) with
dates relative to today, so the due list, birthdays, and return stats
always demonstrate correctly. It refuses to run on a non-empty
database, so demo rows can never mix with real clients.

## Daily workflow

```bash
# Add a client and log visits as they happen
python3 -m clientback --db salon.db add-client "Dana Levi" \
    --phone 050-1234567 --birthday 1990-05-01
python3 -m clientback --db salon.db add-visit 1 "Gel nails" 180

# Morning: who is overdue against her own rhythm?
python3 -m clientback --db salon.db due

# Print the ready-to-send message for one client (never auto-sent)
python3 -m clientback --db salon.db message 1

# After you sent it yourself on WhatsApp, record it
python3 -m clientback --db salon.db mark-sent 1

# Results: returns, loyalty, revenue by treatment
python3 -m clientback --db salon.db report
```

A client appears on the due list when she is at least 3 days past her
expected visit date (last visit + her typical interval, the median gap
between her visits). Clients messaged in the last 30 days are hidden
automatically. Both numbers are adjustable (`--grace-days`,
`--cooldown-days`).

## Web UI (Hebrew, RTL)

```bash
export CLIENTBACK_TOKEN="choose-a-long-random-token"
python3 -m clientback --db salon.db serve --host 127.0.0.1 --port 8000
# open http://127.0.0.1:8000 and log in with the token
```

The token (16+ characters) is mandatory — the server refuses to run
unauthenticated. Sessions use an HttpOnly, SameSite=Strict cookie,
every form carries a CSRF token, and the Host header is allowlisted.
See `docs/SECURITY.md`.

## Commands

| Command | What it does |
|---|---|
| `init` | Create the database schema |
| `seed-demo` | Insert fictional demo data (empty DB only) |
| `clients [--search X] [--json]` | List/search clients |
| `add-client NAME [--phone] [--birthday]` | Add a client |
| `show-client ID` | Client rhythm, status, visit history |
| `delete-client ID` | Delete a client and her history |
| `visits [--client ID] [--json]` | List visits |
| `add-visit CLIENT TREATMENT AMOUNT [--day]` | Log a visit |
| `delete-visit ID` | Delete a visit |
| `due` / `winback [--json]` | Who to invite back today, with message text |
| `birthdays [--days 7] [--json]` | Upcoming birthdays with greeting text |
| `message ID [--kind winback\|birthday]` | Print ready-to-send text |
| `mark-sent ID [--kind] [--force]` | Record that you sent it (dedup guard) |
| `dashboard [--json]` | Headline numbers |
| `report [--json]` | Loyalty, revenue by treatment, win-back results |
| `export DIR` / `import DIR` | CSV backup / restore |
| `serve [--host] [--port]` | Local Hebrew web UI (token from env) |

Global options: `--db PATH` (or `CLIENTBACK_DB`). Most read commands
accept `--today YYYY-MM-DD` for testing and back-dating.

## How the rhythm works

- Typical interval = median gap between a client's visits (robust to
  one long holiday or one extra visit).
- Expected next visit = last visit + typical interval.
- Status: `active`, `due_soon` (within ±3 days), `overdue` (≥3 days
  late), `lapsed` (absent at least twice her interval), `new`
  (fewer than two visits — never flagged).
- A "return" is a visit within 30 days after a marked-sent message.
- Birthdays use the next occurrence; 29 February is celebrated on
  28 February in non-leap years.

## Tests

```bash
make test        # or: PYTHONPATH=src:tests python3 -m unittest discover -s tests -v
```

182 tests cover interval computation, overdue logic, birthday
windows, sent-message dedup, return statistics, the store, the CLI,
CSV round-trips, and web authentication/CSRF/host checks.

## Documentation

- `docs/PRD.md` — product requirements
- `docs/SPEC.md` — functional specification
- `docs/ARCHITECTURE.md` — design and module map
- `docs/SECURITY.md` — security model and data handling
- `docs/USER_GUIDE.md` — owner-facing guide
- `docs/MEETING.md` — design decisions log
- `docs/REPORT.md` — build and verification report

## License

MIT. Built by TITAN Software Labs.
