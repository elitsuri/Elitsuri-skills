# ShiftDesk Pro — User Guide

This guide walks through the everyday workflows: setting up your team,
building a week, auto-assigning it, handling swaps and time off, and
reading the cost report. Commands use the CLI because it shows every step
explicitly; the web UI (`serve`, see the README) offers the same
operations in the browser.

Conventions used below:

- `--db shop.db` selects your database file and always comes **before**
  the subcommand. Use one file per business; experiment in a separate
  file (e.g. `--db demo.db` with `seed-demo`).
- Times are 24-hour `HH:MM` (`09:30`, `17:00`; `24:00` = midnight, end
  times only). Weekdays are `mon`..`sun` or `0`..`6` (Monday=0).
- Money is in **cents**: `--rate-cents 2000` means $20.00/hour.
- Weekly caps are in **minutes**: `2400` = 40 hours, `1800` = 30 hours.
- Roles and skills are lower-cased by the CLI and must match exactly
  between employees and templates (`barista` ≠ `Barista` in CSV files —
  keep CSV casing consistent).
- IDs in examples (`--employee 1`, `--shift 12`) are the ids printed by
  the `list` commands on your database; yours will differ.

## 1. First run: explore the demo

```bash
shiftdesk --db demo.db init
shiftdesk --db demo.db seed-demo
shiftdesk --db demo.db dashboard
shiftdesk --db demo.db employee list
shiftdesk --db demo.db template list
```

The demo is fictional (every name starts with "Demo"): 8 employees, 6
templates, two weeks of shifts starting next Monday, already
auto-assigned, with one pending swap and one pending time-off request to
play with. Try `report schedule --week <next Monday>`, approve the swap,
reject the time off — nothing real can break. When you are ready, start
your real database with a fresh `--db` file; do not add real people to
the demo file.

## 2. Set up your team

### Add employees

```bash
shiftdesk --db shop.db init
shiftdesk --db shop.db employee add --name "Alex Rivera" --role barista \
    --skills "till;coffee" --rate-cents 2000 --max-weekly-minutes 2400
shiftdesk --db shop.db employee add --name "Sam Ortiz" --role barista \
    --skills "coffee" --rate-cents 1850 --max-weekly-minutes 1800
shiftdesk --db shop.db employee add --name "Jo Kim" --role cook \
    --skills "grill;prep" --rate-cents 2400 --max-weekly-minutes 2400
shiftdesk --db shop.db employee list
```

- `role` is the job the person fills on a shift; a shift can only be
  taken by someone with exactly that role.
- `skills` is a `;`-separated list. Templates can require one skill.
- `max-weekly-minutes` caps assigned minutes per Monday-start week.
  Use `0` for "no cap" (overtime pricing still applies past 40 h).
- Defaults if omitted: role `general`, no skills, rate 0, cap 2400.
  Set a real rate if you want meaningful cost reports.

### Record availability

Availability is the recurring weekly pattern of when someone *can* work.
A shift fits only if **one** window fully covers it.

```bash
# Alex: Mon/Wed/Fri daytimes
shiftdesk --db shop.db availability set --employee 1 \
    --weekday mon --weekday wed,fri --start 08:00 --end 17:00
# Sam: weekday evenings (split availability is fine)
shiftdesk --db shop.db availability set --employee 2 \
    --weekday mon,tue,wed,thu,fri --start 16:00 --end 22:00
shiftdesk --db shop.db availability list --employee 1
```

`--weekday` can be repeated and/or comma-separated, and running the
command again **adds** windows (for split days, add a second window the
same weekday). There is no "remove window" command in v1: to rebuild
someone's pattern from scratch, note the current windows, and if you need
a clean slate use CSV export of employees plus a fresh database, or ask
for the feature — do not edit the SQLite file by hand while the server
is running.

Tip: make windows a little wider than the shifts they should cover
(e.g. available 08:00–17:00 for a 09:00–13:00 shift). A window that ends
exactly when the shift ends is fine; one minute short is not.

### Define shift templates

Templates describe the standard week once; dated shifts are generated
from them.

```bash
shiftdesk --db shop.db template add --name "Morning bar" \
    --weekday mon,tue,wed,thu,fri --start 09:00 --end 13:00 \
    --role barista --skill till --headcount 1
shiftdesk --db shop.db template add --name "Evening bar" \
    --weekday mon,tue,wed,thu,fri --start 17:00 --end 21:00 \
    --role barista --headcount 1
shiftdesk --db shop.db template add --name "Lunch kitchen" \
    --weekday mon,wed,fri --start 10:00 --end 15:00 \
    --role cook --skill prep --headcount 2
shiftdesk --db shop.db template list
```

Each `--weekday` creates one template row. `--skill` is the **one**
required skill (omit it for "anyone with the role"); `--headcount` is how
many people each generated shift needs. Shifts never cross midnight —
model an overnight as a late shift plus an early shift.

## 3. Build a week

Pick the Monday–Sunday range (any inclusive range works):

```bash
shiftdesk --db shop.db generate    --from 2027-01-04 --to 2027-01-10
shiftdesk --db shop.db auto-assign --from 2027-01-04 --to 2027-01-10
shiftdesk --db shop.db shifts list --from 2027-01-04 --to 2027-01-10
```

- `generate` is idempotent: run it again after adding a template and only
  the new shifts appear (`created` vs `skipped_existing` tells you).
- `auto-assign` fills open/published shifts fairly: hard-to-fill shifts
  (few eligible people) pick first; among candidates, whoever has the
  fewest minutes that week wins, then the lower rate. It never breaks
  role, skill, availability, approved time off, overlap, cap, or
  headcount rules, and it is deterministic — same data, same roster.
- Read the `unfilled` section carefully. Each unfilled shift lists
  `missing` slots and `reasons` counts, e.g.
  `reasons={'not available on Monday for 09:00-13:00': 2, 'missing required skill: till': 1}`.
  That tells you the fix: widen availability, train/grant the skill,
  raise a cap, add staff, or change the template.

Then review and publish:

```bash
shiftdesk --db shop.db report schedule --week 2027-01-04
shiftdesk --db shop.db report coverage --week 2027-01-04
shiftdesk --db shop.db publish --from 2027-01-04 --to 2027-01-10
```

Share the Markdown schedule with the team through your usual channel
(chat, email, printed copy). Publishing marks shifts `published`; you can
still adjust assignments afterwards, and auto-assign can top up published
shifts that gain headcount needs.

## 4. Adjust by hand

```bash
shiftdesk --db shop.db assign   --shift 12 --employee 3
shiftdesk --db shop.db unassign --assignment 7
shiftdesk --db shop.db confirm  --assignment 7
shiftdesk --db shop.db decline  --assignment 8
```

`assign` checks all eligibility rules and explains refusals, e.g.
`Error: employee 3 cannot take shift 12: weekly cap exceeded: ...`.
When you consciously want to override eligibility (the employee agreed
to come in on a day off), add `--force`. Force skips role/skill/
availability/time-off/overlap/cap checks, but still cannot overfill a
shift, double-assign the same person, or use a cancelled shift. Use it
sparingly and tell the employee — the system will not.

`confirm`/`decline` track the employee's response. Declining frees the
slot for someone else (re-run `auto-assign` or assign manually); a
declined assignment cannot be re-confirmed — create a fresh assignment.

## 5. Swaps

When someone cannot work an assigned shift:

```bash
# Open swap: anyone eligible may take it (system picks the fairest)
shiftdesk --db shop.db swap request --assignment 7
# Targeted swap: ask a specific colleague
shiftdesk --db shop.db swap request --assignment 7 --to-employee 4

shiftdesk --db shop.db swap list
shiftdesk --db shop.db swap approve --swap 1
# or: swap reject --swap 1   /   swap cancel --swap 1
```

Rules to know:

- Only `assigned`/`confirmed` assignments can be swapped, one pending
  swap per assignment.
- Approval **re-checks eligibility at approval time**. If the target has
  since taken an overlapping shift or approved time off, approval fails
  with the reason and nothing changes.
- For an open swap with nobody eligible, approval fails and the swap
  stays pending — widen the pool or assign manually with `--force` if
  truly necessary.
- Approval moves the assignment atomically: headcount never flickers.

## 6. Time off

```bash
shiftdesk --db shop.db time-off request --employee 3 \
    --from 2027-02-01 --to 2027-02-05 --reason "Family trip"
shiftdesk --db shop.db time-off list
shiftdesk --db shop.db time-off approve --time-off 1
shiftdesk --db shop.db time-off reject  --time-off 2
```

- Only **approved** time off blocks assignment. Record requests as soon
  as they arrive; approve promptly so auto-assign respects them.
- Approving a request that overlaps shifts the employee already holds
  prints a warning listing the conflicting assignment ids. The
  assignments are **not** removed automatically — swap or unassign them,
  then re-run `auto-assign` for that range to refill.
- Approved/rejected are final. If plans change, record a new request
  rather than trying to flip a decided one.

## 7. Cost, coverage, and hours reports

```bash
shiftdesk --db shop.db report cost     --week 2027-01-04
shiftdesk --db shop.db report cost     --from 2027-01-01 --to 2027-01-31
shiftdesk --db shop.db report coverage --week 2027-01-04
shiftdesk --db shop.db report hours    --week 2027-01-04 --employee 3
shiftdesk --db shop.db report hours    --week 2027-01-04
shiftdesk --db shop.db dashboard
```

- **Cost**: per-employee hours and pay for the range, with **1.5x
  overtime beyond 40 hours in each Monday-start week**, exact to the
  cent. Query whole weeks for payroll-style numbers: a range that clips
  a week counts only the minutes inside the range, so overtime can look
  lower than the full week's reality. This is a planning forecast, not
  payroll — taxes and local labor rules are on you.
- **Coverage**: filled vs missing slots per day; your early-warning for
  understaffed days.
- **Hours**: one employee's shifts and total (or every employee when
  `--employee` is omitted), with a straight-time pay estimate. Use the
  cost report when overtime matters.
- **Dashboard**: active headcount, next-7-days shifts and unfilled slots,
  pending swaps/time-off, and projected cost of the current week. Check
  it each morning; pending requests and unfilled slots are your to-do list.

## 8. CSV import and export

```bash
shiftdesk --db shop.db export employees --out employees.csv
shiftdesk --db shop.db export templates --out templates.csv
shiftdesk --db shop.db import employees --in employees.csv
shiftdesk --db shop.db import templates --in templates.csv
```

Formats (header row required; see SPEC §6 for the exact columns):

```csv
id,name,role,skills,hourly_rate_cents,max_weekly_minutes,active
,Alex Rivera,barista,till;coffee,2000,2400,true
```

```csv
id,name,role,weekday,start_min,end_min,headcount,required_skill
,Morning bar,barista,0,540,780,1,till
```

- The `id` column is informational; imports always assign new ids, and
  importing the same file twice duplicates rows. Import into a fresh
  database when migrating.
- Bad rows are reported with line numbers and the command exits 1, while
  valid rows still import. Fix the reported rows and re-import only
  those, or start fresh to avoid duplicates.
- Availability is not in CSV v1 — after importing employees, re-enter
  availability with `availability set`.
- Exports are safe to open in a spreadsheet: cells that could be read as
  formulas are neutralized automatically.

## 9. Web UI in daily use

```bash
SHIFT_DESK_TOKEN="<a long random value>" \
    shiftdesk --db shop.db serve --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`, log in with the token, and use the
Dashboard, Employees, Schedule (generate / auto-assign / publish for a
week), Shifts (assign/unassign), Swaps, Time off, and Reports pages.
The token comes only from the environment — if `serve` refuses to start,
that variable is missing. Keep the default loopback bind unless you have
read [SECURITY.md](SECURITY.md) §7; log out when you finish, especially
on a shared computer.

## 10. Backups and housekeeping

- Back up by copying the `.db` file with the server stopped (or copy
  `.db`, `.db-wal`, `.db-shm` together). Keep encrypted, off-machine
  copies; the file contains rates and time-off reasons.
- One database per business. Keep demo data in its own file.
- Weekly rhythm that works well: Monday — check dashboard, approve
  pending requests; midweek — generate + auto-assign next week, fix
  unfilled reasons, check cost; then publish and share the schedule
  report; daily — glance at dashboard for unfilled slots and pending
  swaps.

## 11. Troubleshooting

| Symptom | Likely cause and fix |
| --- | --- |
| `Error: SHIFT_DESK_TOKEN ... not set` | Set the env var before `serve`; there is no `--token` flag by design. |
| `Error: invalid time '9:00'` | Times must be zero-padded `HH:MM` (`09:00`). |
| Auto-assign leaves slots unfilled | Read `reasons`: availability window must fully cover the shift; check role/skill spelling, approved time off, and weekly caps. |
| `already assigned to shift` / `shift is full` | Integrity rules; even `--force` cannot break them. Unassign first or raise template headcount and regenerate. |
| Swap approval fails | Target became ineligible (overlap/time off/cap) or open swap has no eligible taker; swap stays pending. |
| Cost looks too low | Range clips a week (overtime counted only inside range), rates are 0, or assignments are still `declined`/missing. Query whole weeks. |
| Import exits 1 | Some rows failed; the output lists line numbers and reasons. Valid rows were imported — avoid re-importing the whole file. |
| Web UI says host not allowed | You browsed via a hostname/IP not on the allowlist; add `--allowed-host <name>` deliberately (see SECURITY.md). |
| Employee never auto-assigned | Inactive flag, role mismatch, missing skill, no covering availability window, or cap already reached that week. |
