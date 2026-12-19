# CleaningDesk Pro - User Guide

All commands take `--db PATH` before the subcommand. On Windows use
`run.bat` for the web dashboard, or `run.bat <command>` for the CLI.
Money amounts are typed as plain numbers: `250`, `250.5`, `250.50`.
Flags must be spelled in full (no abbreviations).

The examples below form one sequence: run them in order against a
fresh database and the ids shown (client 1, site 1, job 5, charge 1,
...) are the ids you get.

## First run

```sh
cleaningdesk --db cleaningdesk.db init
cleaningdesk --db cleaningdesk.db dashboard
cleaningdesk --db cleaningdesk.db serve       # web dashboard, Ctrl-C stops it
```

To explore fictional demo data without touching your real database,
use a separate file:

```sh
cleaningdesk --db demo.db demo
cleaningdesk --db demo.db dashboard
```

## Set up clients, sites, cleaners

```sh
cleaningdesk --db cleaningdesk.db client-add --name "Acme Offices Ltd" --email ops@acme.example --phone 050-1234567
cleaningdesk --db cleaningdesk.db site-add --client-id 1 --name "Head office" --address "12 Industrial Way" --area-sqm 420 --access-notes "Key at guard desk"
cleaningdesk --db cleaningdesk.db cleaner-add --name "Dana Levi" --hourly-rate 45 --max-daily-minutes 480
```

## Recurring plans and job generation

A plan repeats every N days from its start date. Generating jobs is
safe to repeat: existing occurrences are skipped. `--checklist`
accepts comma-separated labels and can be repeated; both forms below
create four checklist items.

```sh
cleaningdesk --db cleaningdesk.db plan-add --site-id 1 --name "Office clean" --frequency-days 2 --start-date 2026-12-21 --start-time 18:00 --duration-minutes 120 --price 350 --checklist "Empty bins,Kitchen,Bathrooms,Floors"
cleaningdesk --db cleaningdesk.db generate --plan-id 1 --from-date 2026-12-21 --to-date 2027-01-31
cleaningdesk --db cleaningdesk.db schedule --date-from 2026-12-21 --date-to 2026-12-28
```

Generation creates jobs 1-21 (every second day from 2026-12-21).

## Working a job

Job 5 is the 2026-12-29 occurrence. Its checklist items are 17-20
(each generated job gets four items, in order).

```sh
cleaningdesk --db cleaningdesk.db job-assign --job-id 5 --cleaner-id 1
cleaningdesk --db cleaningdesk.db job-start --job-id 5
cleaningdesk --db cleaningdesk.db job-show --job-id 5        # see checklist ids
cleaningdesk --db cleaningdesk.db checklist-done --item-id 17
cleaningdesk --db cleaningdesk.db checklist-done --item-id 18
cleaningdesk --db cleaningdesk.db checklist-done --item-id 19
cleaningdesk --db cleaningdesk.db checklist-done --item-id 20
cleaningdesk --db cleaningdesk.db job-complete --job-id 5    # --force overrides open items
cleaningdesk --db cleaningdesk.db inspect-add --job-id 5 --inspector "Ops manager" --score 92
```

Assigning a cleaner who already has an overlapping job, or who would
exceed their daily minutes cap, is rejected. The same applies to two
jobs overlapping at one site. Back-to-back jobs are fine.

One-off job without a plan (this becomes job 22):

```sh
cleaningdesk --db cleaningdesk.db job-add --site-id 1 --scheduled-date 2026-12-24 --start-time 09:00 --duration-minutes 180 --price 500 --cleaner-id 1
```

## Supplies

```sh
cleaningdesk --db cleaningdesk.db supply-add --name "Floor detergent 5L" --unit bottle --stock-qty 10 --reorder-level 3 --unit-cost 38
cleaningdesk --db cleaningdesk.db supply-consume --job-id 5 --supply-id 1 --qty 1
cleaningdesk --db cleaningdesk.db low-stock
```

## Billing and payments

Billing job 5 creates charge 1: 350.00 net + 18% VAT = 413.00 total.

```sh
cleaningdesk --db cleaningdesk.db bill-job --job-id 5
cleaningdesk --db cleaningdesk.db charge-list --status open
cleaningdesk --db cleaningdesk.db pay --charge-id 1 --amount 413 --method transfer --reference FT-991
cleaningdesk --db cleaningdesk.db arrears
cleaningdesk --db cleaningdesk.db statement --client-id 1
```

Charges include VAT (18% default) on the discounted net amount.
Payments can never exceed the outstanding total. A charge with
payments cannot be voided.

## Reports

```sh
cleaningdesk --db cleaningdesk.db dashboard
cleaningdesk --db cleaningdesk.db workload --date-from 2026-12-01 --date-to 2026-12-31
cleaningdesk --db cleaningdesk.db revenue --months 12
cleaningdesk --db cleaningdesk.db profitability --date-from 2026-12-01 --date-to 2026-12-31
cleaningdesk --db cleaningdesk.db quality --date-from 2026-12-01 --date-to 2026-12-31
```

Site profitability is revenue net of VAT (net amount minus discount,
over non-void charges for completed jobs; the VAT you collect is owed
to the tax authority, not earned) minus cleaner labor (job minutes
at the cleaner's hourly rate) minus consumed supplies at unit cost -
use it to renegotiate or drop losing sites. For the sequence above
it reports revenue 350.00, labor 90.00, supplies 38.00, profit 222.00.

## Backup and migration

```sh
cleaningdesk --db cleaningdesk.db export --all --dir backup-2026-12-19
cleaningdesk --db new.db import --all --dir backup-2026-12-19
```

`export --all` writes one CSV per table (13 files) into the directory;
`import --all` restores them. Snapshot import requires an empty
database and fails cleanly, writing nothing, if the target already
has data. Export refuses to overwrite existing files unless you add
`--force`.

Single tables can be exported/imported with either form:

```sh
cleaningdesk --db cleaningdesk.db export --table clients --out clients.csv
cleaningdesk --db other.db import --table clients --in clients.csv
cleaningdesk --db cleaningdesk.db export clients            # to stdout
cleaningdesk --db other.db import clients clients.csv
```

Imports are validated (real dates, charge totals, charge status
versus payments, checklist shape) and roll back completely on any
problem. When importing tables one by one, import `charges` with
their final status before their `payments`; a whole snapshot avoids
ordering questions entirely.

## Web dashboard

```sh
cleaningdesk --db cleaningdesk.db serve
```

Open the printed URL and log in with the printed access token. To
choose your own token, set `CLEANINGDESK_TOKEN` (at least 16
characters) or pass `--token`. Keep the server on localhost unless
you put it behind your own authenticated TLS reverse proxy; binding
another interface prints a warning.
