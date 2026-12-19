# TimeDesk — User Guide

## First run

```bash
timedesk init
timedesk seed-demo     # optional fictional data to explore with
timedesk dashboard
```

Your data lives in `timedesk.db` in the current folder (override with
`--db path` or the `TIMEDESK_DB` environment variable). Back up that
one file and you have backed up everything.

## Set up clients and projects

```bash
timedesk add-client "Northwind Studio" --email hello@example.com
timedesk add-project 1 "Brand website" --rate 280 --rounding 6
timedesk clients
timedesk projects
```

`--rounding` is the billing increment in minutes: with `6`, a 95-minute
session bills as 96 minutes (1.60 h). Use `0` to bill exact seconds.
Change a rate any time with `timedesk set-rate 1 --rate 300` — past
entries keep the rate they were created with.

## Track time

Timer (CLI):

```bash
timedesk start 1 --description "Homepage layout"
timedesk status        # who is running, elapsed time
timedesk stop          # saves the entry and prints hours + amount
timedesk start 2 --switch   # stop current, start another, one command
timedesk discard       # cancel the timer, save nothing
```

Manual entry (work you forgot to time):

```bash
timedesk add-entry 1 --date 2026-12-19 --minutes 95 --description "Review"
timedesk add-entry 1 --date 2026-12-19 --start 09:00 --end 10:30
timedesk add-entry 1 --minutes 30 --non-billable --description "Internal sync"
timedesk entries --month 2026-12
timedesk delete-entry 7
```

## Alerts

```bash
timedesk alerts
timedesk config                          # show settings
timedesk config long_timer_hours 3       # warn after 3h straight
timedesk config workday_alert_time 09:30 # warn if no timer by 09:30
timedesk config workdays 6,0,1,2,3       # Sun-Thu (Mon=0 .. Sun=6)
```

Alerts also appear on the dashboard and the web home page: a timer
running too long, a timer left overnight, and a workday that started
with no timer.

## Dashboard

```bash
timedesk dashboard
```

Today / week (Sunday–Saturday) / month billable hours and amounts,
the unbilled backlog still waiting to be invoiced, the running timer,
and any alerts.

## Monthly report and billing

```bash
timedesk report --client 1 --month 2026-12
timedesk report --client 1 --month 2026-12 --format html --out report.html
timedesk report --client 1 --month 2026-12 --format pdf --out report.pdf
timedesk report --client 1 --month 2026-12 --mark-billed
```

The report lists every entry, total billable hours, the subtotal
before VAT, 18% VAT, and the final total. The HTML version is a
printable Hebrew page (open it and press Ctrl+P to save as PDF — best
for Hebrew names). `--mark-billed` flags the month as invoiced so the
dashboard's unbilled total drops.

## Web UI

```bash
TIMEDESK_TOKEN='a-long-random-token-you-choose' timedesk serve --port 8000
```

Open `http://127.0.0.1:8000/`, log in with the token, and use the
Hebrew interface: start/stop the timer with a live clock, manage
clients/projects/entries, and open the monthly report with a print
view. The server will not start without a token of 16+ characters.

## Export, import, backup

```bash
timedesk export entries --out entries.csv
timedesk export clients --out clients.csv
timedesk export projects --out projects.csv
timedesk import entries entries.csv   # safe to re-run; duplicates skip
```

CSV files open in Excel/Google Sheets. Importing entries into a fresh
database recreates clients and projects by name and preserves each
entry's original rate.

## Troubleshooting

- **"timer already running"** — `timedesk status` to see it, then
  `stop`, `discard`, or `start <id> --switch`.
- **Forgot to stop yesterday** — the overnight/long-timer alert flags
  it; `stop` still works up to 7 days, or `discard` and add manual
  entries for the real hours.
- **Web UI will not start** — set `TIMEDESK_TOKEN` (16+ characters).
- **Numbers look rounded** — check the project's billing increment
  and the rounding contract in `docs/SPEC.md`.
