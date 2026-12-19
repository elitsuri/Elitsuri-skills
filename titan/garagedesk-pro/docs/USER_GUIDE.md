# GarageDesk Pro - User Guide

All commands take a global `--db PATH` before the subcommand
(default `garagedesk.db`). Run `garagedesk <command> --help` for the
exact flags of any command.

## First run

```bash
garagedesk --db workshop.db init
garagedesk --db workshop.db demo        # fictional workshop to explore
garagedesk --db workshop.db dashboard
garagedesk --db workshop.db serve       # web UI on 127.0.0.1:8765
```

Use a separate database file (or delete the demo file) before
entering real customers. The demo loader refuses to run on a
database that already has customers.

## Settings

```bash
garagedesk --db workshop.db settings
garagedesk --db workshop.db set-setting business_name "My Workshop"
garagedesk --db workshop.db set-setting tax_rate_bps 1800
```

`tax_rate_bps` is VAT in basis points (1800 = 18%). `labor_rate_cents`
is the default labor rate per hour in cents. `warranty_days` and
`warranty_km` set the automatic repair warranty on delivery.

## Daily flow

1. **Customer and vehicle** - `add-customer`, then `add-vehicle`
   with the license plate (plates are normalized and unique).
2. **Appointment** - `add-appointment` with vehicle, start/end,
   mechanic, and bay. Overlapping bookings for the same mechanic,
   bay, or vehicle are rejected.
3. **Work order** - `add-work-order` when the car arrives; move it
   with `wo-status` (open -> diagnosing -> awaiting_approval ->
   approved -> in_progress -> quality_check -> ready -> delivered).
4. **Estimate** - `add-estimate`, `estimate-line` for each labor/part
   line, `estimate-status` to send, `approve-estimate` to convert
   it into work-order lines (parts stock is consumed atomically).
5. **Lines** - `add-line` adds labor (fractional hours allowed) or
   parts (stock consumed, audited); `remove-line` restores stock.
6. **Bill and pay** - `bill` once the work order is ready or
   delivered (discount and VAT applied, one charge per work order),
   then `pay` for each payment; partial payments are tracked and
   overpayment is rejected.
7. **Deliver** - advancing to `delivered` records the outgoing
   odometer and creates the repair warranty automatically.

## Watching the money and the shelf

```bash
garagedesk --db workshop.db reports arrears
garagedesk --db workshop.db reports revenue --help
# Revenue basis: billed charges count in their billing month
# (charges.period), not their due month; collected money counts by
# payment date. The report prints this basis.
garagedesk --db workshop.db parts
garagedesk --db workshop.db service-due
garagedesk --db workshop.db warranties
```

## Backup and moving data

Back up by copying the database file while the program is closed.
For spreadsheets or migration, `export-csv` / `import-csv` handle
every table; a full export restores into a fresh database.
