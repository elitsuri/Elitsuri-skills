# TimeDesk — Functional Specification

## Entities

- **Client**: name (unique, case-insensitive), optional email, notes,
  archived flag.
- **Project**: belongs to a client; name unique per client; hourly
  rate (Decimal, cents); billing increment in minutes — one of
  0, 1, 5, 6, 10, 15, 30; archived flag.
- **Time entry**: project, description, started/ended timestamps,
  entry date, raw seconds, billable seconds, hourly-rate snapshot,
  amount, billable flag, billed flag, source (`timer` or `manual`).
- **Timer**: at most one running timer (singleton), with project,
  description, and start timestamp. Persisted, so it survives
  restarts.
- **Settings**: `long_timer_hours` (default 4), `workday_alert_time`
  (default `10:00`), `workdays` (default Sunday–Thursday, Python
  weekday numbers `6,0,1,2,3`).

## Timer state machine

```
idle --start--> running --stop--> idle    (stop writes an entry)
                    |
                    +--discard--> idle    (nothing is written)
```

- `start` while running is an error unless `switch` is requested,
  which stops the current timer (writing its entry) and starts the
  new one at the same instant.
- `stop`/`discard` while idle is an error.
- `stop` with zero accumulated seconds is an error (wait or discard);
  the timer keeps running.
- `stop` after more than 7 days is refused; discard and add manual
  entries instead.
- Status reports the running client/project, description, start time,
  and elapsed `H:MM:SS`.

## Manual entries

Accepted forms: start/end datetimes; or date + duration minutes
(decimal allowed) with optional start clock (default 09:00); or date +
start clock + end clock (an end earlier than the start means past
midnight). A manual entry spans at most 24 hours and must be positive.
Entries may be non-billable (amount 0, listed in reports separately)
and may be created already billed.

## Rounding and money contract

1. Durations are whole seconds; sub-second precision is truncated.
2. Billable seconds = raw seconds rounded **up** to the project's
   billing increment (0 = exact). Raw seconds are always retained.
3. Money is `Decimal` end to end; floats are rejected as input.
   Rates are quantized to cents on entry.
4. Entry amount = `billable_seconds × rate / 3600`, quantized to cents
   `ROUND_HALF_UP`, from exact seconds — never from display hours.
5. Display hours = `seconds / 3600` at 2 dp `ROUND_HALF_UP`;
   presentation only.
6. Monthly subtotal = exact sum of per-entry cent amounts (billable
   entries only). VAT = 18% of subtotal, quantized to cents
   `ROUND_HALF_UP`. Total = subtotal + VAT. The printed lines always
   add up exactly.
7. Each entry snapshots the project rate at creation; later rate
   changes affect only future entries.
8. An entry belongs to the calendar date/month it **started** (in its
   recorded local offset), even if it crosses midnight.

## Alerts

Evaluated on demand (dashboard, `alerts` command, web home page):

- `LONG_TIMER` — running strictly longer than `long_timer_hours`.
- `RUNNING_OVERNIGHT` — the running timer started on an earlier date.
- `NO_TIMER_TODAY` — today is a configured workday, the configured
  alert time has been reached, no timer is running, and no timer was
  started and no entry recorded today.

Alert messages are provided in English and Hebrew.

## Dashboard

For the current day, week (Sunday–Saturday), and month: entry count,
billable hours, and amount; plus the global unbilled backlog (count,
hours, amount), the running timer, and active alerts.

## Monthly report

Per client and `YYYY-MM` month: all entries (date/time, project,
description, hours, amount, billed status), per-project breakdown,
total billable hours, subtotal before VAT, 18% VAT, final total, and
the still-unbilled amount. Output formats: text, printable Hebrew RTL
HTML (browser print → PDF), and a generated PDF (standard-library
writer; Latin text — use the HTML view for Hebrew names). The report
can optionally mark the month's billable entries as billed.

## CSV import/export

Kinds: `clients`, `projects`, `entries`. UTF-8 with header row.
Export includes ids and all fields needed for a faithful round trip,
including each entry's rate snapshot and project rounding. Import
validates headers, reports the offending line number on error,
creates missing clients/projects by name, and skips exact duplicate
entries (same project, start, end, description), so re-importing a
file is safe.

## Interfaces

- CLI: `init`, `seed-demo`, `add-client`, `clients`,
  `archive-client`, `add-project`, `projects`, `set-rate`, `start`,
  `stop`, `discard`, `status`, `add-entry`, `entries`,
  `delete-entry`, `dashboard`, `alerts`, `report`, `mark-billed`,
  `export`, `import`, `config`, `serve`. `--json` for machine
  output. Domain errors exit 1 with `error: ...` on stderr.
- Web: Hebrew RTL UI at `/` (dashboard + timer), `/clients`,
  `/projects`, `/entries`, `/report` (+ `print=1` printable view),
  token login at `/login`. See `SECURITY.md`.

## Demo data

`seed-demo` inserts fictional clients/projects/entries relative to
today (idempotent). No real personal data anywhere in the product.
