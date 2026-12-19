# VetDesk Pro — User Guide

This guide walks through one day at the clinic. Commands use the installed
`vetdesk` entry point; from a source checkout, replace `vetdesk` with
`PYTHONPATH=src python3 -m vetdesk`. Every command takes `--db PATH` before
the command name to choose the database file (default `vetdesk.db`), and
`vetdesk <command> --help` shows exact options.

## First run: explore with demo data

```bash
vetdesk --db demo.db demo
vetdesk --db demo.db dashboard
vetdesk --db demo.db serve        # open the printed link in your browser
```

The demo clinic is entirely fictional. Delete `demo.db` when you are done
exploring; your real database is a separate file.

## Morning: see the day

```bash
vetdesk dashboard                 # counts, arrears, overdue, low stock
vetdesk schedule                  # today's appointments (or --date YYYY-MM-DD)
vetdesk vaccination due          # boosters due in the next 30 days
vetdesk low-stock                 # what to reorder
```

Or open the web UI dashboard, which shows the same information on one page.

## Register a new client and patient

```bash
vetdesk owner add --name "Jane Example" --phone "555-0101" \
  --email "jane@example.invalid"
vetdesk pet add --owner 1 --name "Biscuit" --species dog \
  --breed "Mixed" --sex male --birth-date 2021-04-12 --weight-kg 14.5
vetdesk pet list
vetdesk pet show 1                # full detail: owner, vaccines, balance
```

## Book an appointment

```bash
vetdesk staff list                # find the vet's id
vetdesk appointment book --pet 1 --vet 1 \
  --starts-at 2026-12-20T09:00 --ends-at 2026-12-20T09:30 \
  --reason "Annual checkup"
```

If that vet already has an active appointment overlapping the slot, the
booking is refused with a conflict message and nothing is written. A slot
that starts exactly when another ends is fine.

## During the visit

Move the appointment through its lifecycle as the patient progresses:

```bash
vetdesk appointment status --id 1 --status checked_in
vetdesk appointment status --id 1 --status in_progress
vetdesk vaccination add --pet 1 --type rabies --date 2026-12-20
vetdesk charge add --pet 1 --description "Annual checkup" --unit-price 65.00
vetdesk appointment status --id 1 --status completed
```

The vaccination due date is computed from the standard booster interval
(rabies: 36 months) unless you pass `--validity-months` explicitly. Illegal jumps
(for example `scheduled -> completed`) are rejected.

## Take payment

```bash
vetdesk balance --pet 1
vetdesk payment add --pet 1 --amount 65.00 --method card
vetdesk balance --pet 1        # now 0.00
vetdesk arrears                   # every pet still owing money
```

Amounts are entered as decimal currency and stored exactly as integer cents.
Overpaying leaves a credit (negative balance) on the pet's account.

## Supplies

```bash
vetdesk supply add --name "Syringes 3ml" --stock-qty 200 \
  --reorder-level 50 --unit pcs
vetdesk supply list
vetdesk low-stock
```

## End of day / week

- `vetdesk arrears` — follow up outstanding balances.
- `vetdesk vaccination due` — call owners whose boosters are coming due.
- Back up by stopping the app and copying the database file, e.g.
  `cp vetdesk.db backups/vetdesk-2026-12-20.db`. The database runs in
  WAL mode, so if the app is running, copy `vetdesk.db-wal` and
  `vetdesk.db-shm` along with it (or use `export-all` instead).
- `vetdesk export <entity> <path>` / `vetdesk import <entity> <path>` move records to and from
  spreadsheets; exported files are protected against formula injection.

## Web UI

`vetdesk serve` prints a private link containing the access token; open it
once and the browser remembers the session cookie. Pages: Dashboard, Pets,
pet detail, Schedule, Vaccinations due, Arrears, Supplies. Keep the link
private — see [SECURITY.md](SECURITY.md).
