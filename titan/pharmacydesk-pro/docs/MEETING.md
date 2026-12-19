# PharmacyDesk Pro - Team Meeting Transcript

Design and build kickoff meeting for PharmacyDesk Pro, a local-first
management application for independent pharmacies. All participants
are role names for the build team; no personal details are recorded.

**Attendees:** Lead, Core, Services, Reports-CSV, CLI-Web, Docs.

---

**Lead:** Goal for this session: lock the contract before anyone
writes code. One product, serious scope: catalogue, batches with
expiry, customers, prescriptions, sales and dispensing, payments,
purchase orders, recalls, stock counts, reports, CSV, CLI, and a
local web UI. Python 3.11+, standard library only, SQLite. Price is
$49 one-time. Documentation and code comments in English only. Demo
data fictional. This is an operations tool, not medical advice and
not a substitute for regulated pharmacy systems. Agreed?

**Core:** Agreed. My first non-negotiable: money is integer cents
everywhere. No floats for money, ever. Decimal strings come in at the
boundary, `parse_money_to_cents` converts them, and everything inside
- prices, costs, tax, totals, balances - is integer cents. Parsing
rejects booleans, floats, thousands separators, and exponent
notation, caps at `MAX_CENTS`, and allows at most two decimals.
`percent_of_cents` handles tax in basis points with round-half-up, so
an 8.75% rate is `875` and rounding is deterministic and testable.

**Services:** That makes my life easier. Sale total is subtotal plus
tax on the taxable subtotal, all integer arithmetic. Payments are
capped at the total. Balances are exact to the cent, so arrears
reports never drift.

**Lead:** Locked: integer cents. Next, stock allocation.

**Services:** FEFO - first-expiry, first-out. Sellable batches are
status `active` with expiry on or after the sale date, ordered by
expiry ascending, then batch id. Expired, quarantined, and recalled
batches are never allocated. One sale line per batch so the audit
trail shows exactly which lots left the shelf, and a stock movement
per deduction.

**Core:** Edge case: a batch that expires today. Is it sellable
today? Pharmacies will ask. My `expiry_state` says expired only when
expiry is strictly before the reference date. Expiring **on** the day
means sellable that day, expired the next morning. That matches how
expiry dates are read on packaging.

**Services:** Confirmed, and `stock_on_hand` uses the same rule:
expiry greater than or equal to the reference date. Voiding a sale
restores stock only if the batch is still active and not expired on
the void date; otherwise the quantity is written off with an
adjustment movement and a reason, because putting expired units back
on the shelf count would be worse than losing them on paper.

**Lead:** Locked: FEFO, expiry-on-day sellable. Prescription guards.

**Services:** If any item requires a prescription or is controlled,
the sale needs a prescription id and a customer. The prescription
must belong to that customer, be active or partially dispensed, be
valid on the sale date, contain the product, and have enough
remaining quantity - prescribed minus dispensed. Controlled products
always require a customer, and controlled implies
prescription-required at product creation. Dispensing increments the
prescription item, recomputes status, and writes movements of type
`dispense` instead of `sale` when a prescription is attached.

**Docs:** And the allergy guard - how strict?

**Services:** If the customer's allergy text contains the product
name or the manufacturer as a whole word, case-insensitive, the sale
is blocked with a `ConflictError` naming the product. Whole word
matters: "penicillin" in the allergy field blocks a product named
Penicillin, but a substring inside an unrelated word does not cause
false alarms. It is a guard rail, not interaction checking, and the
docs will say so plainly.

**Lead:** Locked: prescription and allergy guards are hard blocks,
whole sale rolls back. Deletion policy?

**Reports-CSV:** Void, never delete. If sales could be deleted, my
reports would silently rewrite history. A voided sale stays visible
with status `voided`, payments stay recorded, and the balance of a
voided sale is the negative of its non-voided payments - that is the
refund owed, visible in the open. Same for payments: void, do not
delete. Recalls close; the batch never returns to active.

**Core:** The schema backs that up: status columns everywhere,
movement rows for receive, sale, dispense, adjustment, return,
recall, quarantine, and count. Foreign keys on, WAL for file
databases, transactions with `BEGIN IMMEDIATE` outermost and
savepoints nested, so a failed sale leaves zero partial writes.

**Lead:** Locked: void-not-delete. Security posture?

**CLI-Web:** Local-first. The web UI binds localhost on port 8771 by
default and refuses a non-localhost bind without a token - that is a
hard `ValueError`, not a warning. Token via `?token=` sets an
HttpOnly, SameSite=Strict cookie; Bearer header also works;
constant-time comparison. CSRF token on every form POST, Bearer
exempt. Host allowlist for localhost, loopback, and the configured
host. CSP `default-src 'self'`, `nosniff`, `X-Frame-Options: DENY`.
Escape everything, 1 MB body cap, no stack traces. CLI mirrors the
same discipline: `Error: ...` on stderr, exit 1, no tracebacks for
domain errors.

**Docs:** I will write SECURITY.md around exactly that, including
"do not expose the port to the internet; use a TLS proxy on a LAN."
The database file is the crown jewels - OS permissions, disk
encryption, encrypted backups.

**Lead:** Locked: local-first security. Reports and CSV scope?

**Reports-CSV:** Dashboard, low stock with suggested order quantity,
expiry report with value at risk, sales by category and top products,
arrears with age, prescriptions by status plus expiring and
refillable, suppliers, movements. Inventory value uses batch cost,
falling back to product cost when batch cost is zero. CSV covers all
sixteen tables: export neutralizes formula injection, import is
atomic with row errors collected, validates types, enums, dates, and
foreign keys, and rejects duplicate unique keys. Importing sales
does not deduct stock - documented, because that is a migration path,
not a sale.

**Lead:** Pricing and packaging, final item.

**Docs:** $49 one-time, MIT license under TITAN Software Labs.
README carries features, Windows install/run/build-exe, a quickstart
whose commands match the CLI contract exactly, security summary,
pricing, and license. USER_GUIDE covers every command. Demo data is
fictional, dates relative to today so the expiry demo always works:
one batch expiring soon, one already expired.

**CLI-Web:** Packaging: `pyproject.toml` with console script
`pharmacydesk`, package under `src`, Makefile, Dockerfile, CI
workflow, Windows batch scripts in the sale package. Global `--db`
before the subcommand; item syntax `--item PRODUCT_ID:QTY`, with
`:REFILLS` for prescriptions and `:COST` for purchase orders. Docs
will not invent commands the CLI does not have.

**Lead:** Then we are aligned. Decisions recorded:

1. **Integer cents** for all money; decimal strings at the boundary;
   tax in basis points, round half up.
2. **FEFO** allocation; expired, quarantined, and recalled batches
   are never sold.
3. **Expiry-on-day is sellable** that day; expired starts the next
   day.
4. **Prescription and allergy guards** are hard blocks with full
   rollback.
5. **Void-not-delete** for sales and payments; refunds owed stay
   visible; every stock change writes a movement.
6. **Local-first security**: localhost by default, token required
   beyond loopback, CSRF, strict headers, no telemetry.
7. **$49 pricing**, MIT license, English-only documentation, fictional
   demo data.

Build against `docs/SPEC.md`. Tests per module: core 60+, services
80+, reports/CSV 50+, CLI/web 50+. Meeting adjourned.
