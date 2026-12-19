# TimeDesk

A billable-hours time clock for freelancers and small offices — designers,
accountants, lawyers, programmers, and consultants who bill by the hour and
want a monthly per-client report they can trust to the cent.

TimeDesk runs **fully locally**: Python 3.11+ standard library only, one
SQLite file, no network calls, no accounts, no tracking. It offers a CLI
and a Hebrew RTL web UI protected by an access token.

## Features

- **Clients and projects** with an hourly rate per project and an optional
  billing increment (round each entry up to 1/5/6/10/15/30 minutes).
- **One-click timer** (CLI and web) showing the running project and a live
  elapsed clock; switch projects without losing the previous entry.
- **Manual entries** with date, start/end or duration, and a description;
  billable or non-billable.
- **Alerts**: a timer running over N hours straight, a timer left running
  overnight, and a workday alert time passed with no timer started today.
  Threshold, alert time, and workdays are configurable.
- **Monthly per-client report**: every entry, total billable hours, amount
  before VAT, 18% VAT, and the final total — as text, a printable Hebrew
  RTL HTML page (print to PDF), or a generated PDF file.
- **Dashboard**: today / week / month hours and amounts, plus the total
  unbilled amount still waiting to be invoiced.
- **CSV export/import** for clients, projects, and entries (re-importing
  the same file is safe; duplicates are skipped).
- **Exact money math**: `Decimal` end to end, documented rounding rules
  (see `docs/SPEC.md`). Rate changes never rewrite past entries — each
  entry snapshots its rate.
- **Demo seed** with fictional data so the dashboard and reports are
  meaningful immediately.

## Quick start

```bash
# No installation needed from a source checkout:
export PYTHONPATH=src
python3 -m timedesk init
python3 -m timedesk seed-demo
python3 -m timedesk dashboard
python3 -m timedesk report --client 1 --month "$(date +%Y-%m)"
```

Or install it:

```bash
pip install .
timedesk --db timedesk.db seed-demo
```

### Timer workflow

```bash
timedesk add-client "Northwind Studio" --email hello@example.com
timedesk add-project 1 "Brand website" --rate 280 --rounding 6
timedesk start 1 --description "Homepage layout"
timedesk status          # running project + elapsed
timedesk stop            # saves the entry, prints hours and amount
timedesk add-entry 1 --date 2026-12-19 --minutes 95 --description "Review"
timedesk alerts
timedesk report --client 1 --month 2026-12 --format pdf --out report.pdf
timedesk report --client 1 --month 2026-12 --mark-billed
timedesk export entries --out entries.csv
```

### Web UI (Hebrew RTL)

```bash
TIMEDESK_TOKEN='choose-a-long-random-token' timedesk serve --port 8000
# open http://127.0.0.1:8000/ and log in with the token
```

The token (16+ characters) is read from the environment only — never from
a command-line argument. The server refuses to start without one.

## Rounding and VAT rules (summary)

- Durations are stored as whole seconds; sub-second time is truncated.
- A project's billing increment rounds an entry's billable seconds **up**
  to the next whole increment; raw seconds are always kept.
- Entry amount = billable seconds × hourly rate / 3600, quantized to cents
  with `ROUND_HALF_UP`, computed from exact seconds (never display hours).
- Monthly subtotal = sum of per-entry cent amounts; VAT = 18% of the
  subtotal, quantized to cents `ROUND_HALF_UP`; total = subtotal + VAT.
- An entry belongs to the date/month it **started**.

Full contract: `docs/SPEC.md`.

## Development

```bash
make test    # 158 unittest tests, standard library only
make demo    # throwaway demo database + dashboard
make serve   # web UI on 127.0.0.1:8000 (needs TIMEDESK_TOKEN)
```

## Documentation

- `docs/PRD.md` — product requirements
- `docs/SPEC.md` — functional specification and math contract
- `docs/ARCHITECTURE.md` — module layout and data model
- `docs/SECURITY.md` — threat model and web security controls
- `docs/USER_GUIDE.md` — day-to-day usage
- `docs/MEETING.md` — design review notes
- `docs/REPORT.md` — build and verification report

## License

MIT. Suggested list price: $29 (one-time).
