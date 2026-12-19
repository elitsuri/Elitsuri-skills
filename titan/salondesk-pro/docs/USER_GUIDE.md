# SalonDesk Pro - User Guide

A day-to-day walkthrough with copy-paste commands. Every name below
is fictional; replace them with your own salon's details. Commands
assume SalonDesk Pro is installed (see the README) and use a
database file called `salon.db`. The global `--db` option always
comes before the subcommand.

## The two rules that explain everything

1. **Money flags are integer cents, net of VAT.** `--price-cents 8500`
   means 85.00 before VAT. With the default 18% VAT, the client pays
   100.30. Payments and gift-card redemptions are the exception: they
   are the gross cents actually handed over.
2. **The software refuses impossible things instead of guessing.**
   Double-booking a stylist or a chair, selling stock you do not
   have, overpaying a charge, spending a package session that does
   not exist, or redeeming more than a gift card holds are all
   refused with a message explaining why, and nothing is written.

### Worked VAT example

A haircut priced at `--price-cents 8500` with default VAT:

- Net: 8500 cents (85.00)
- VAT: 8500 x 18 / 100 = 1530 cents (15.30)
- Gross the client pays: 8500 + 1530 = 10030 cents (100.30)

Rounding is round-half-up to the nearest cent, computed with
integers: a net of 999 cents at 18% gives VAT of 180 cents
(999 x 18 / 100 = 179.82, rounded to 180), gross 1179 cents.
Percentages are basis points: 1800 bp is 18%, 3000 bp is 30%.
A manual charge can set its own rate, for example `--vat-bp 0`
for a zero-rated item; service, product, and package charges use
the 18% default. The VAT amount is frozen onto each charge when
it is created, so changing a price later never rewrites old
charges.

## First run: explore the demo

```bash
salondesk --db salon.db demo
salondesk --db salon.db dashboard
salondesk --db salon.db clients
salondesk --db salon.db arrears
salondesk --db salon.db low-stock
```

The demo seeds a fictional salon with appointments today and
tomorrow. It is idempotent: running it again, or against a
database that already has clients, inserts nothing. Use a
different `--db` file for real work, or delete the demo file when
you are done exploring.

## Set up your salon

```bash
salondesk --db mysalon.db add-stylist --name "Fictional Stylist" --role "senior stylist" --commission-bp 3000
salondesk --db mysalon.db add-stylist --name "Second Stylist" --commission-bp 2500
salondesk --db mysalon.db add-service --name "Haircut" --duration-min 45 --price-cents 8500
salondesk --db mysalon.db add-service --name "Beard Trim" --duration-min 30 --price-cents 5000
salondesk --db mysalon.db add-service --name "Colour Treatment" --duration-min 120 --price-cents 30000
salondesk --db mysalon.db add-station --name "Chair 1"
salondesk --db mysalon.db add-station --name "Chair 2"
salondesk --db mysalon.db add-client --name "Fictional Client" --phone "050-0000001" --email "client@example.invalid" --notes "Prefers mornings"
salondesk --db mysalon.db add-client --name "Second Client" --phone "050-0000002"
```

IDs are assigned in order starting at 1, so above: stylists 1 and 2,
services 1 (Haircut), 2 (Beard Trim), 3 (Colour Treatment),
stations 1 and 2, clients 1 and 2. List commands confirm them:

```bash
salondesk --db mysalon.db stylists
salondesk --db mysalon.db services
salondesk --db mysalon.db stations
salondesk --db mysalon.db clients
```

The rest of this guide uses `mysalon.db` and the IDs above. In a
shell you can shorten your typing with an alias or by working in
the folder that holds the database, but the full form always works.

## Booking and the daily schedule

Book client 1 with stylist 1 for a haircut at chair 1. The end time
is derived from the service duration (45 minutes, so 10:00-10:45):

```bash
salondesk --db mysalon.db book --client 1 --stylist 1 --service 1 --station 1 --start 2027-01-05T10:00
salondesk --db mysalon.db book --client 2 --stylist 2 --service 2 --station 2 --start 2027-01-05T10:00
salondesk --db mysalon.db schedule --from 2027-01-05 --to 2027-01-05
salondesk --db mysalon.db appointments --from 2027-01-05 --to 2027-01-05
```

Try to double-book and the software refuses, naming the clash -
both the stylist and the chair are exclusive resources:

```bash
# Refused: stylist 1 is busy 10:00-10:45
salondesk --db mysalon.db book --client 2 --stylist 1 --service 2 --station 2 --start 2027-01-05T10:15
# Allowed: back-to-back at 10:45 is not an overlap
salondesk --db mysalon.db book --client 2 --stylist 1 --service 1 --station 1 --start 2027-01-05T10:45
```

Move or cancel a scheduled appointment (rescheduling re-checks
conflicts, ignoring the appointment itself):

```bash
salondesk --db mysalon.db reschedule 3 --start 2027-01-05T11:30
salondesk --db mysalon.db cancel 3
```

A cancelled slot is immediately free to book again.

## Completing, charging, and taking payment

Completing an appointment creates exactly one charge for the
service price, attributed to the stylist for commission:

```bash
salondesk --db mysalon.db complete 1
salondesk --db mysalon.db charges --client 1
# Charge 1: net 8500, VAT 1530, gross 10030, status open
salondesk --db mysalon.db pay 1 --amount-cents 10030 --method card
salondesk --db mysalon.db statement 1
```

Partial payments are fine; overpaying is refused:

```bash
salondesk --db mysalon.db complete 2
salondesk --db mysalon.db charges --client 2
# Charge 2: Beard Trim net 5000, VAT 900, gross 5900
salondesk --db mysalon.db pay 2 --amount-cents 3000 --method cash
salondesk --db mysalon.db arrears
# Client 2 owes 2900 until the rest is paid
salondesk --db mysalon.db pay 2 --amount-cents 2900 --method cash
```

Manual charges cover anything else (a treatment add-on, a fee).
The amount is net, like prices:

```bash
salondesk --db mysalon.db charge --client 1 --description "Deep-conditioning add-on" --subtotal-cents 4000
salondesk --db mysalon.db pay 3 --amount-cents 4720 --method transfer
```

Made a mistake? Void an unpaid charge. A charge
with any payment on it cannot be voided - that protects the money
trail. Voiding a package charge also deactivates the package (it
is refused once a session has been used), and voiding a product
sale puts the stock back, so a void never gives anything away:

```bash
salondesk --db mysalon.db charge --client 1 --description "Entered twice by mistake" --subtotal-cents 4000
salondesk --db mysalon.db void-charge 4
```

## No-shows and fees

Mark a no-show, optionally charging a fee (net cents). The fee
becomes a normal charge the client owes; without `--fee-cents`
(or with 0) no charge is created. The slot is freed either way.

```bash
salondesk --db mysalon.db book --client 2 --stylist 1 --service 1 --station 1 --start 2027-01-06T09:00
salondesk --db mysalon.db no-show 4 --fee-cents 2500
salondesk --db mysalon.db arrears
# Client 2 now owes the no-show fee: 2500 net + 450 VAT = 2950
```

Whether to charge a fee, and how much, is your policy decision;
the software only records and tracks it consistently.

## Packages: prepaid sessions

Sell ten haircuts as a package. Buying creates the purchase charge;
each completed appointment against the package consumes one session
and creates no service charge:

```bash
salondesk --db mysalon.db buy-package --client 1 --name "Ten Haircuts" --sessions 10 --price-cents 70000 --expires 2027-12-31
salondesk --db mysalon.db charges --client 1
salondesk --db mysalon.db pay 6 --amount-cents 82600 --method card
salondesk --db mysalon.db packages --client 1
# Package 1: 10 sessions, 0 used, 10 remaining

salondesk --db mysalon.db book --client 1 --stylist 1 --service 1 --station 1 --start 2027-01-07T10:00
salondesk --db mysalon.db complete 5 --package 1
salondesk --db mysalon.db packages --client 1
# Package 1: 1 used, 9 remaining; no new charge was created
```

Rules the software enforces: a package belongs to one client,
sessions cannot go below zero or above the total, and an expired
package cannot be consumed. The package name records what it was
sold for; the software lets any completed appointment for that
client consume a session, so use `--package` only for the service
the package was meant for.

## Retail products and stock

```bash
salondesk --db mysalon.db add-product --name "Demo Shampoo 250ml" --sku "DEMO-SHA-250" --price-cents 6000 --cost-cents 3000 --stock 12 --reorder-level 4
salondesk --db mysalon.db add-product --name "Demo Hair Wax" --sku "DEMO-WAX-100" --price-cents 4500 --cost-cents 2000 --stock 3 --reorder-level 4
salondesk --db mysalon.db products
salondesk --db mysalon.db low-stock
# Hair Wax is already at/below its reorder level

salondesk --db mysalon.db sell --client 1 --product 1 --qty 2
salondesk --db mysalon.db charges --client 1
# New charge: 2 x 6000 net = 12000, VAT 2160, gross 14160; stock now 10
```

Selling more than you have is refused in full - stock never goes
negative. Deliveries, breakage, and stock-take corrections use
`adjust-stock` with a reason, so every change is auditable:

```bash
salondesk --db mysalon.db adjust-stock 2 --delta 12 --reason "Delivery received"
salondesk --db mysalon.db adjust-stock 1 --delta -1 --reason "Bottle damaged"
salondesk --db mysalon.db products
```

## Waitlist

When the diary is full, park the request instead of losing it:

```bash
salondesk --db mysalon.db waitlist-add --client 2 --service 3 --date 2027-01-09 --notes "Any morning slot"
salondesk --db mysalon.db waitlist
```

When a cancellation frees a slot, check the waitlist, contact the
client yourself (the software sends no messages), and book them
with the normal `book` command.

## Gift cards

Issue a card with a code you choose. Amounts are gross - a card
sold for 200.00 redeems 200.00 of charges. Issuing alone creates
no charge; record the sale as a zero-VAT manual charge so the
money is in the books, and name the buyer on the card with
`--client`:

```bash
salondesk --db mysalon.db gift-card-issue --code "GIFT-2027-001" --amount-cents 20000 --client 2
salondesk --db mysalon.db charge --client 2 --description "Gift card GIFT-2027-001" --subtotal-cents 20000 --vat-bp 0
salondesk --db mysalon.db pay 8 --amount-cents 20000 --method cash
```

Redeem against a specific charge. Redemption cannot exceed the
card balance or the amount still owed; omit `--amount-cents` to
redeem the smaller of the two. The cash was counted when the card
was sold above, so redemption is not counted as revenue again -
dashboard, monthly revenue and profit figures exclude gift-card
redemptions, and `pay --method gift_card` is refused (only a real
redemption can settle a charge with a card):

```bash
salondesk --db mysalon.db book --client 1 --stylist 2 --service 3 --station 2 --start 2027-01-08T13:00
salondesk --db mysalon.db complete 6
salondesk --db mysalon.db charges --client 1
# Colour Treatment: net 30000, VAT 5400, gross 35400
salondesk --db mysalon.db gift-card-redeem --code "GIFT-2027-001" --charge 9 --amount-cents 20000
salondesk --db mysalon.db pay 9 --amount-cents 15400 --method card
salondesk --db mysalon.db statement 1
```

## Expenses

```bash
salondesk --db mysalon.db add-expense --description "Laundry service" --category operations --amount-cents 15000 --date 2027-01-05
salondesk --db mysalon.db add-expense --description "Cleaning supplies" --category operations --amount-cents 8000 --date 2027-01-06
salondesk --db mysalon.db expenses
```

## Month-end: commissions and revenue

Commissions are based on completed appointments in the date
range: the booked net price of each completed appointment, summed
per stylist, times that stylist's rate in basis points, rounded
half-up. Package-session completions count at the booked price,
like any other completion:

```bash
salondesk --db mysalon.db commissions --from 2027-01-01 --to 2027-01-31
salondesk --db mysalon.db revenue
salondesk --db mysalon.db dashboard
```

`revenue` reports one row per month: charged totals, cash
payments received (gift-card redemptions excluded - that cash was
counted at card sale), expenses, and net cash (paid minus
expenses). Charged and paid differ whenever clients owe money or
pay late - that difference is exactly your arrears movement.

## Backup, CSV, and snapshots

Back up early and often. A snapshot is the whole salon in one JSON
file; CSV export is one table at a time for spreadsheets and
accountants:

```bash
salondesk --db mysalon.db snapshot-export --out mysalon-2027-01-31.json
salondesk --db mysalon.db export products --out products.csv
```

Snapshot import replaces all data in the target database, so
restore into a fresh file unless you mean to overwrite. It is
all-or-nothing - a bad file changes nothing. CSV import appends
rows to one table, also all-or-nothing:

```bash
salondesk --db restored.db snapshot-import mysalon-2027-01-31.json
salondesk --db restored.db dashboard
salondesk --db other.db import products products.csv
```

Keep at least one backup copy off the salon machine, somewhere only
you can read. Exports contain client contact details and balances.

## Web dashboard

```bash
# This computer only (default 127.0.0.1:8765):
salondesk --db mysalon.db serve
```

Open `http://127.0.0.1:8765/` and paste the token the command
prints into the sign-in form (it is sent by POST, never in the
URL, so it stays out of browser history). A token you set
yourself must be at least 16 characters. To use it from another machine on the salon
network, set your own long random token first:

```bash
export SALONDESK_TOKEN="replace-with-a-long-random-token"
salondesk --db mysalon.db serve --host 0.0.0.0 --port 8765
```

On Windows PowerShell: `$env:SALONDESK_TOKEN = "your-long-random-token"`,
then run the same `serve` command and sign in with that token.
Never forward the port to the public internet - see
`docs/SECURITY.md`.

## Troubleshooting

- **"Conflict" when booking.** The message names the existing
  appointment. Pick another time, stylist, or station, or check
  `schedule --from ... --to ...` for gaps. Remember the end time comes from
  the service duration.
- **Payment refused as too much.** Check `charges --client ...`
  for the exact outstanding gross amount; payments are gross cents,
  prices are net cents. This mix-up is the most common one.
- **Demo adds nothing.** The database already has clients, so the
  idempotent demo inserted nothing. Point `--db` at a new file
  name for a fresh demo.
- **Token sign-in keeps failing.** Use the token printed at
  startup, or the exact `SALONDESK_TOKEN` value from the terminal
  session that launched `serve`. Restarting without the variable
  set generates a new random token.
- **Import refused.** The error names the table, row and field
  that broke a rule (for example a discount larger than the
  subtotal, or negative stock). Fix the data and re-run; the
  database was left unchanged.
  Remember snapshot import replaces everything, while CSV import
  appends to one table.
- **Wrong database.** Every command takes `--db` before the
  subcommand. If figures look empty, you are probably pointing at
  a fresh file - check the path, and run `dashboard` to confirm
  which salon you are looking at.
- **Forgot what a command accepts.** `salondesk <command> --help`
  prints its exact flags.
