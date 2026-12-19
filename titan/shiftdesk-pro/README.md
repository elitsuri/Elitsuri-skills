# ShiftDesk Pro

**Workforce shift scheduling for small businesses** — employees, roles and
skills, weekly availability, time off, recurring shift templates, generated
shifts, fair auto-assignment, shift swaps, labor-cost and overtime
forecasting, CSV import/export, Markdown reports, a local token-protected
web UI, and a full command-line interface. Everything runs on the
**Python 3.11+ standard library only** and stores its data in a single
**SQLite** file. No third-party packages, no external services, no accounts.

ShiftDesk Pro is built for the owner-manager of a cafe, shop, clinic,
delivery operation, or similar small team who currently builds the weekly
roster in a spreadsheet and discovers conflicts — double bookings, missing
skills, approved vacations, blown weekly caps, surprise overtime — only
after publishing it. ShiftDesk checks every assignment against those rules
*before* it is saved, fills a week automatically with a fair, deterministic
algorithm, explains every slot it could not fill, and prices the week
(including 1.5x overtime past 40 hours) before you commit to it.

## Features

- **People**: employees with a role, a skill set, an hourly rate (integer
  cents), a weekly minutes cap, and an active flag.
- **Availability**: recurring weekly windows per employee (split days
  supported). A shift is coverable only when one window covers it fully.
- **Time off**: request / approve / reject lifecycle. Approved time off
  blocks assignment; approving a request that collides with existing
  assignments reports the conflicting assignment ids.
- **Shift templates**: recurring weekly patterns (weekday, start/end,
  role, one required skill, headcount) that generate dated shifts.
  Generation is idempotent — re-running a range creates nothing twice.
- **Auto-assignment**: greedy, scarcity-first, fairness-scored
  (fewest minutes this week, then lower rate, then id). Deterministic:
  the same inputs always produce the same roster. Unfilled slots come
  back with per-reason counts so you know *why* nobody could take them.
- **Manual control**: assign (with an explicit `--force` override for
  eligibility checks), unassign, confirm, decline, publish.
- **Swaps**: request a swap for an assignment, optionally targeted at a
  colleague or left open for anyone eligible; approval revalidates the
  target's eligibility at approval time and moves the assignment
  atomically.
- **Labor cost & overtime**: per-employee and total cost for any range,
  overtime at 1.5x beyond 40 hours per Monday-start week, computed in
  integer cents with round-half-up per employee-week.
- **Coverage & hours reports**: Markdown schedule, coverage, cost, and
  per-employee hours reports, plus a dashboard summary.
- **CSV import/export**: employees and templates, with strict headers,
  row-level error reporting, size caps, and spreadsheet formula-injection
  guarding on export.
- **Local web UI**: dashboard, employees, weekly schedule, shifts, swaps,
  time off, and reports in the browser. Token authentication is
  mandatory; see [Web UI](#web-ui) and [docs/SECURITY.md](docs/SECURITY.md).
- **CLI**: every workflow is scriptable; expected errors print
  `Error: ...` to stderr and exit 1, never a traceback.

## Quickstart

Requires Python 3.11 or newer. There are no dependencies to install.

Option A — install the package (editable) and use the `shiftdesk` command:

```bash
pip install -e .
shiftdesk --db demo.db init
shiftdesk --db demo.db seed-demo
shiftdesk --db demo.db dashboard
```

Option B — run straight from the source tree, no install:

```bash
PYTHONPATH=src python3 -m shiftdesk --db demo.db init
PYTHONPATH=src python3 -m shiftdesk --db demo.db seed-demo
PYTHONPATH=src python3 -m shiftdesk --db demo.db dashboard
```

`seed-demo` loads a **fictional, clearly labelled** demo dataset (8 "Demo"
employees, 6 templates, two weeks of generated and auto-assigned shifts
starting next Monday, one pending swap, one pending time-off request) so a
fresh install is explorable immediately. It is idempotent: if employees
already exist it creates nothing. See
[examples/demo-data.json](examples/demo-data.json) for the dataset shape.
Never mix demo data into a real roster database — use a separate `--db`
file for experiments.

> The global `--db` flag comes **before** the subcommand:
> `shiftdesk --db shop.db employee list`. The default database is
> `shiftdesk.db` in the current directory.

## CLI tour

Set up a small team (money is cents: `2000` = $20.00/hour; times are
strict 24-hour `HH:MM`; weekdays are `mon`..`sun` or `0`..`6`, Monday=0):

```bash
shiftdesk --db shop.db init
shiftdesk --db shop.db employee add --name "Alex Rivera" --role barista \
    --skills "till;coffee" --rate-cents 2000 --max-weekly-minutes 2400
shiftdesk --db shop.db employee list

# Availability: --weekday is repeatable and/or comma-separated, and the
# command is additive - re-running adds another window (e.g. a split day).
shiftdesk --db shop.db availability set --employee 1 \
    --weekday mon --weekday wed,fri --start 08:00 --end 17:00
shiftdesk --db shop.db availability list --employee 1

# Recurring shift templates (one required skill per template):
shiftdesk --db shop.db template add --name "Morning bar" \
    --weekday mon,wed,fri --start 09:00 --end 13:00 \
    --role barista --skill till --headcount 1
shiftdesk --db shop.db template list
```

Build and fill a week, then publish it:

```bash
shiftdesk --db shop.db generate    --from 2027-01-04 --to 2027-01-10
shiftdesk --db shop.db auto-assign --from 2027-01-04 --to 2027-01-10
shiftdesk --db shop.db shifts list --from 2027-01-04 --to 2027-01-10
shiftdesk --db shop.db publish     --from 2027-01-04 --to 2027-01-10
```

Adjust by hand and handle requests:

```bash
shiftdesk --db shop.db assign   --shift 12 --employee 3        # eligibility-checked
shiftdesk --db shop.db assign   --shift 12 --employee 3 --force # manager override
shiftdesk --db shop.db unassign --assignment 7
shiftdesk --db shop.db confirm  --assignment 7
shiftdesk --db shop.db decline  --assignment 7

shiftdesk --db shop.db swap request --assignment 7 --to-employee 4
shiftdesk --db shop.db swap list
shiftdesk --db shop.db swap approve --swap 1     # also: reject, cancel

shiftdesk --db shop.db time-off request --employee 3 \
    --from 2027-02-01 --to 2027-02-05 --reason "Family trip"
shiftdesk --db shop.db time-off approve --time-off 1
shiftdesk --db shop.db time-off list
```

Reports are Markdown, ready to paste into a wiki, chat, or email:

```bash
shiftdesk --db shop.db dashboard
shiftdesk --db shop.db report schedule --week 2027-01-04
shiftdesk --db shop.db report coverage --week 2027-01-04
shiftdesk --db shop.db report cost     --from 2027-01-04 --to 2027-01-31
shiftdesk --db shop.db report hours    --week 2027-01-04 --employee 3
shiftdesk --db shop.db report hours    --week 2027-01-04   # every employee
```

CSV round trip (formats are specified in [docs/SPEC.md](docs/SPEC.md)):

```bash
shiftdesk --db shop.db export employees --out employees.csv
shiftdesk --db shop.db export templates --out templates.csv
shiftdesk --db new.db  import employees --in employees.csv
shiftdesk --db new.db  import templates --in templates.csv
```

Import reports each bad row with its line number and exits 1 if any row
failed (valid rows are still imported). Importing the same file twice
creates duplicates — ids are never reused.

## Web UI

The web UI is a local, single-operator interface. Authentication is
mandatory and the token is read **only** from the `SHIFT_DESK_TOKEN`
environment variable — never from a command-line argument, where it would
leak into shell history and process listings. Without it (or with one
shorter than 32 characters), `serve` refuses to start.

```bash
SHIFT_DESK_TOKEN="<a-long-random-secret-of-at-least-32-characters>" \
    shiftdesk --db shop.db serve --host 127.0.0.1 --port 8000
# then open http://127.0.0.1:8000 and log in with the token
```

Security defaults (details in [docs/SECURITY.md](docs/SECURITY.md)):

- Bearer-token or login-session-cookie authentication, constant-time
  token comparison; the token never travels in a URL.
- A `Host` header allowlist (loopback names by default). Binding to
  `0.0.0.0` does **not** widen it — when the UI is reached under another
  hostname (reverse proxy, Docker, custom DNS), allow it explicitly:
  `--allowed-host shifts.example.com` (repeatable).
- CSRF tokens on every cookie-session POST form (Bearer requests are
  exempt and mint no session), a 256 KiB request-body cap, HTML
  escaping of all user data, and restrictive security headers.
- Plain HTTP: keep it on loopback or a trusted network, or put it behind
  a TLS-terminating reverse proxy. It is not a multi-user system — there
  is one shared operator token and no per-employee accounts.

Docker:

```bash
docker build -t shiftdesk-pro .
docker run --rm -p 8000:8000 \
    -e SHIFT_DESK_TOKEN="<a-long-random-secret-of-at-least-32-characters>" \
    -v shiftdesk-data:/data shiftdesk-pro
```

The image runs as a non-root user, stores the database on the `/data`
volume, and exposes port 8000. To serve under a custom hostname, override
the command and add `--allowed-host <hostname>` (remember `--db` comes
before `serve`).

## Architecture map

```
src/shiftdesk/
  errors.py    ShiftDeskError hierarchy (validation / not-found / conflict / auth)
  domain.py    Validated dataclasses + integer conventions (cents, minutes,
               ISO dates, Monday=0) and formatting helpers
  store.py     SQLite persistence: schema, parameterized SQL, transactions,
               thread-safe access; the only module that speaks SQL
  services.py  Scheduler business logic: generation, eligibility,
               auto-assignment, swaps, time off, labor cost, coverage;
               plus the fictional seed_demo dataset
  io_csv.py    CSV import/export with strict headers and injection guarding
  reports.py   Markdown reports (schedule, coverage, cost, hours, dashboard)
  web.py       Local web UI (stdlib http.server, token auth, CSRF, Host allowlist)
  cli.py       argparse CLI; strict input parsing, clean error handling
  __main__.py  `python -m shiftdesk` entry point
tests/         unittest suite (domain/store, services, io/reports/web, CLI)
docs/          PRD, SPEC, ARCHITECTURE, SECURITY, USER_GUIDE, MEETING, REPORT
examples/      fictional demo dataset description
```

Data flows one way: CLI/web -> services/reports/io -> store -> SQLite.
The domain layer validates itself on construction, so invalid objects
cannot exist anywhere in the system. See
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for transactions, concurrency,
and extension points, and [docs/SPEC.md](docs/SPEC.md) for the exact rules.

## Testing

```bash
PYTHONPATH=src:tests python3 -m unittest discover -s tests -v
# or: make test
```

The suite uses only `unittest` and temporary databases; it needs no
network and no installed packages. CI runs it on Python 3.11 and 3.12.

## Conventions worth knowing

- Money is **integer cents** everywhere (`hourly_rate_cents`, cost totals).
  Floats never touch pay calculations.
- Times of day are **minutes since midnight** (`0`..`1440`; `1440` is
  `24:00`). Shifts never cross midnight: an overnight shift is modeled as
  an evening shift plus an early-morning shift.
- Dates are ISO `YYYY-MM-DD` strings; weeks start on **Monday**.
- Overtime is 1.5x beyond 40 hours (2400 minutes) in a Monday-start week,
  regardless of the employee's personal weekly cap.
- A weekly cap of `0` minutes means "no cap" for eligibility purposes.

## Limitations

- **Single operator, single business.** One shared web token, no
  per-employee logins, no multi-tenancy, no audit log of who changed what.
- **No payroll.** Labor cost is a forecast for planning; it does not
  compute taxes, deductions, or jurisdiction-specific labor law (rest
  periods, minor-work rules, holiday pay). Verify your local rules.
- **No notifications.** Publishing a week does not email or message
  employees; share the Markdown schedule report through your own channel.
- **Greedy assignment, not an optimizer.** Auto-assignment is fair and
  deterministic but does not search for a globally optimal roster; manual
  assign/swap is the escape hatch.
- **Database file is not encrypted.** Anyone with the `.db` file can read
  it. Protect it with filesystem permissions and encrypted backups (see
  [docs/SECURITY.md](docs/SECURITY.md)).
- **No overnight shifts, no time zones, no multi-location.** One business,
  one local clock, shifts within a single day.

## Documentation

- [docs/PRD.md](docs/PRD.md) — product requirements: problem, users, scope.
- [docs/SPEC.md](docs/SPEC.md) — data model, rules, CSV formats, CLI reference.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — modules, data flow, concurrency.
- [docs/SECURITY.md](docs/SECURITY.md) — threat model and operational guidance.
- [docs/USER_GUIDE.md](docs/USER_GUIDE.md) — step-by-step workflows.
- [docs/MEETING.md](docs/MEETING.md) — team decision log.
- [docs/REPORT.md](docs/REPORT.md) — release report.

## License

MIT. The demo dataset in `seed-demo` and `examples/` is fictional; any
resemblance to real people is coincidental.
