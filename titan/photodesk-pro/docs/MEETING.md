# PhotoDesk Pro — Product Meeting

Attendees: Product Manager (PM), Lead Developer (Dev), QA Lead (QA),
Sales Lead (Sales). All names are roles; no customer data discussed.

## Why a photography-studio product

**PM:** Our desk-product line works because it is local-first: one
SQLite file, no subscription, the business owns its data. Photography
studios are a strong next vertical — high value per shoot, a long
tail of post-production work after every session, expensive gear that
must never be double-promised, and most small studios still run on a
calendar plus spreadsheets plus a notes app.

**Sales:** Competing SaaS tools charge monthly per photographer and
hold the client list and galleries hostage in their cloud. A one-time
license undercuts a year of SaaS immediately. Price decision: **$49**,
same as the rest of the line, single-business use.

## Scope decisions

**Dev:** The rules that must be enforced in the service layer, not
left to the UI:

- Two guarded pipelines. Leads move lead → contacted → consultation →
  quoted → booked → client (or lost, revivable), with follow-up dates
  that surface when due. Shoots move inquiry → booked → shot →
  culling → editing → proofing → delivered → archived, with
  cancelled/no-show only before the shoot. No skipping stages, no
  creating a booking mid-pipeline.
- A shoot cannot be marked shot until the contract is signed, and a
  minor client additionally needs guardian consent. Model-release and
  print-release flags are tracked per booking and synced from
  contract records.
- Conflict detection covers the photographer, the studio space, every
  reserved gear item and every assigned second shooter/assistant, and
  the occupied window includes buffer time after the shoot and travel
  time both ways for on-location work. Working days/hours and time
  off are checked too. Inquiries neither block nor are blocked.
  Rescheduling, editing, reviving or converting a waitlist entry
  re-checks every conflict inside the same transaction.
- Gear has a lifecycle (available / maintenance / calibration /
  damaged / lost / retired); maintenance gear becomes bookable again
  after its return date, damage/loss on return charges a fee payment
  and marks the item.
- Delivery deadlines are stage SLAs: culling by 25%, editing by 60%,
  proofing by 85% and delivery by 100% of the package turnaround
  after the shoot date, with overdue pipeline alerts.

**QA:** Money rules are where desk products lose trust. Integer cents
only, half-up rounding, exact payment-schedule splits with the
remainder in the final payment, VAT per invoice line, sequential
invoice numbers that are never reused, refunds capped at money
actually held, and a fixed cancellation policy: deposit forfeiture
0/25/50/75/100% at 14/7/3/2/under-2 days of notice, refunding
everything collected except the forfeited deposit (earlier refunds
count toward it). No-show fee is a configurable percent of the price.
Travel fees are per kilometre beyond a free allowance and are part of
the booking total and schedule. One currency per booking; reports
group by currency and never sum across them.

**PM:** Proofing and print sales are where studios make margin.

**Dev:** Proofing records gallery total vs selected counts; selections
beyond the included digitals are charged per extra image at a
configurable rate and flow into the booking balance. Print/album/
wall-art orders track lab cost, margin and a fulfilment pipeline
(pending → ordered → in-production → shipped → delivered).

**Sales:** Owners ask about second shooters and gift cards.

**Dev:** Assignments carry role, flat fee and/or hourly rate with
minutes, conflict-checked against the person's own shoots and other
assignments; payroll reports commission on collected money (with
refund clawback and tips) separately from assignment pay owed.
Gift cards and session packs have ledgers with idempotency keys, so a
retried redemption never double-spends. Expenses by category with VAT
split feed a per-currency profit report.

**QA:** Reports must not flatter. Conversion, win rate, turnaround
SLA compliance and utilization carry denominators and report `null`
when there is nothing to divide by.

## Out of scope for v1

- Online galleries / client-facing proofing portals (local-first is
  the point; selection counts are recorded, not collected online).
- Card processing integration (record payments; use your reader).
- Email/SMS reminders, multi-location sync, staff login roles.
- Currency conversion and multi-currency bookings.
- Image editing, culling or file storage of the photos themselves.

## Pricing and packaging

**Sales:** $49 one-time, single studio, proprietary license. Windows
`install.bat` / `run.bat` / `build-exe.bat`, demo data seed so a
buyer sees a working studio in one command, README with CLI examples.
