# RealtyDesk — User Guide

## Install
Requires Python 3.11+. From the product folder: `python -m pip install .`
then use the `realtydesk` command. On Windows, the packaged folder provides
`install.bat` and `run.bat`. No internet is needed after Python is installed.

## First run
```bash
realtydesk --db office.db init
realtydesk --db office.db seed-demo   # fictional demo data to explore
realtydesk --db office.db dashboard
realtydesk --db office.db serve       # open the printed local address
```
The `serve` command prints an access token once; enter it on the login page.
The web interface is in Hebrew, right-to-left: dashboard, clients,
properties, matches, and "who to call today".

## Adding a client (buyer or renter)
CLI:
```bash
realtydesk --db office.db add-client --name "Dana Levi" --phone 050-1234567   --kind buyer --budget-max 2400000 --areas "Ramat Gan,Givatayim"   --rooms-min 4 --requirements parking,elevator --follow-up 2026-12-25
```
Matching properties are printed immediately, ranked by score with reasons.
Add `--whatsapp` to also print a ready-to-send message per match.
For renters use `--kind renter` and a monthly budget. In the web UI, use the
form on the Clients page; matches appear right after saving.

Feature/requirement keys: `parking, elevator, balcony, renovated, quiet,
near_school, storage, aircon, accessible, mamad, garden, furnished`.

## Adding a property
```bash
realtydesk --db office.db add-property --address "Herzl 10"   --area "Old North" --city "Ramat Gan" --price 2290000 --rooms 4   --floor 3 --total-floors 8 --owner-name "Owner Name"   --owner-phone 050-7654321 --features parking,elevator,balcony
```
Matching clients are printed immediately. For rentals add
`--listing-type rent` and the monthly price.

## Daily routine
1. `realtydesk due` — who to call back today (overdue first).
2. After each call: `realtydesk set-follow-up <id> <YYYY-MM-DD>` and
   `realtydesk set-client-status <id> viewed|negotiating|closed`.
3. When a listing sells/rents: `realtydesk set-property-status <id> sold`.
4. `realtydesk dashboard` — pipeline, listings, matches, overdue count.

## WhatsApp messages
`realtydesk whatsapp --client <id> --property <id>` prints a prepared Hebrew
message. Review it, copy it, and send it from your own WhatsApp. RealtyDesk
never sends messages by itself and never includes the owner's phone.

## Backup and moving data
Your data is the single `.db` file — copy it to back up. For spreadsheets or
migration: `realtydesk export --clients clients.csv --properties
properties.csv`, and `realtydesk import --clients clients.csv` on the other
side. Import reports any invalid rows by line number.

## Troubleshooting
- "token must be at least 16 characters": pass a longer `--token` to `serve`,
  or omit it and use the generated one.
- No matches: check kind vs listing type (buyer/sale, renter/rent), budget
  (matches allow at most 5% over), rooms range, and required features.
- Client missing from `due`: closed clients and clients without a follow-up
  date are excluded by design.
