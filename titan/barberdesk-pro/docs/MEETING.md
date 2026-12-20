# BarberDesk Pro — Product Meeting

Attendees: Product Manager (PM), Lead Developer (Dev), QA Lead (QA),
Sales Lead (Sales). All names are roles; no customer data discussed.

## Why a barbershop product

**PM:** Our desk-product line works because it is local-first: one
SQLite file, no subscription, the shop owns its data. Barbershops are
the obvious next vertical — high appointment volume, walk-ins,
memberships and retail, and most small shops still run on a paper book
plus a card reader.

**Sales:** Competing SaaS booking tools charge monthly per barber and
lock the client list in their cloud. A one-time $49 license for a
single location undercuts a year of SaaS in the first month. Price
decision: **$49**, same as the rest of the line, single-business use.

## Scope decisions

**Dev:** The domain rules that must be enforced in the service layer,
not left to the UI:

- Booking is conflict-safe for barber *and* chair, including cleanup
  buffers. Add-ons extend the booking and re-check conflicts.
- A barber with an expired or missing license cannot be booked.
  Specialties gate services (a fade needs a fades barber).
- Chairs need a sanitation log. If disinfection is overdue (default
  24h) the chair takes no new bookings, and check-in re-checks
  freshness at appointment time — a booking made Monday for Friday
  still needs Friday's disinfection logged before the client sits.
- Chemical services (color, perms) require a valid signed consent
  *and* a passed patch test inside its validity window, and are never
  offered under 16. Minors need guardian contact details on file.
- Deposits for long/chemical services; late-cancel and no-show fees
  forfeit the deposit first, excess becomes client credit, unpaid fee
  remainder becomes an invoice. Repeat no-shows get flagged and must
  prepay in full.

**QA:** Money rules are where desk products lose trust. Integer cents
only, VAT with half-up rounding, refunds capped at what was actually
paid (per payment, tips separately), gift-card and client-credit
balances restored on refund, discounts capped by shop policy.

**PM:** Memberships?

**Dev:** Three shapes: monthly with a fair-use cap (resetting every 30
days), prepaid cut packs with a credit ledger, and family bundles
sharing one credit pool. Freeze pauses the clock — expiry extends by
the frozen days. Redemption covers the main service line; add-ons and
retail still charge normally, and the invoice shows the membership
credit line so the value delivered is visible.

**Sales:** Payroll is the feature owners ask about after booking.

**Dev:** Commission on collected money only — payments minus refunds,
allocated to invoice lines by share, net of VAT and discount. Tips are
never commissionable and pay out in full. Retail and no-show fees are
excluded from commission by default, switchable in settings. Hourly
base comes from scheduled hours minus days off, with a manual hours
override for clocked time. The rule is documented in the code and the
README so there is no argument at payout time.

**QA:** Reports must not flatter. No-show rate and retention carry
their denominators and report `null` when there is no denominator.
Chair utilization states its capacity assumption.

## Out of scope for v1

- Online booking / customer-facing pages (local-first is the point).
- Card processing integration (record card payments; use your reader).
- SMS reminders, multi-location sync, staff login roles.
- Inventory purchase orders (stock movements cover receiving).

## Pricing and packaging

**Sales:** $49 one-time, single location, proprietary license.
Windows `install.bat` / `run.bat` / `build-exe.bat`, demo data seed so
a buyer sees a working shop in one command, README with CLI examples.

**PM:** Agreed. Quality gate: 250+ tests, all green, covering
scheduling, blocking rules, money, memberships, payroll, reports,
CSV, backup/restore, CLI and web. No publish before independent
review.
