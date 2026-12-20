# ShoeDesk Pro — Product Meeting

Attendees: Product lead, Lead engineer, QA lead, Sales (TITAN
Software Labs). Subject: scope and rules for a local-first shoe
repair / cobbler shop management application, in the same house
style as the existing Desk Pro line.

## What shop owners actually lose money on

- **Pairs split up and tickets argued from memory.** A claim ticket
  with no per-item tag means the counter cannot prove which brown
  boots are whose. Decision: every job gets a claim/ticket number
  and every item (pair, single shoe, bag, key) its own tag at
  intake, never reused — not after disposal, not after restoring an
  old backup — and searchable in one command.
- **"It wasn't scratched when I brought it in."** Suede, patent,
  exotic leather and already-damaged shoes come back as disputes.
  Decision: fragile/damaged items and delicate materials need the
  customer's recorded acknowledgment plus condition notes (and a
  photo-note field saying where the intake photo lives) before the
  ticket exists.
- **Per-pair prices charged on single shoes, key prices on boots.**
  Decision: the catalog prices per pair / single / item / key, and
  the unit is enforced against the item kind at intake. Prices are
  snapshotted onto the ticket; catalog edits never rewrite open
  work.
- **Deposits taken twice, or never.** Decision: a configurable
  deposit percentage due at intake, collectable in parts, with a
  hard stop once covered; payments capped at the balance due and
  idempotency-keyed so a retried click never double-charges.
- **QC skipped, rework charged.** Decision: an explicit
  quality-check stage. Fail sends the job back to the bench as free
  rework with a counter; ready is unreachable without a QC pass.
- **Unclaimed shoes filling the shelves.** Decision: free storage
  window (14 days), then a per-day fee that accrues idempotently
  and never into the future, recorded warnings, and disposal only
  after the policy period (90 days) *and* the minimum warnings.
- **Soles and heels run out mid-job; retail polish walks away.**
  Decision: one inventory for materials and retail stock, every
  change a logged move (receive / consume on a job / adjust / sale /
  return / damage / count), stock never negative, low-stock alerts
  against reorder levels.
- **Gift cards as informal IOUs.** Decision: cards with an
  exactly-once ledger (balance always equals the ledger sum),
  expiry, cancel-with-payout, and refunds that return by the route
  the money arrived — gift-card money comes back as store credit,
  never as cash out of the till.
- **Claims settled by shouting.** Decision: compensation capped at
  a configurable multiple (default 10×) of the repair charge or
  declared value, aggregate per job so splitting a loss cannot
  multiply the cap, with an open/investigating/approved/paid
  workflow and partial payments recorded as payouts.
- **Bench pay by guesswork.** Decision: assignments per job stage
  with start/finish minutes, hourly shifts without overlaps, piece
  rate on finished work, commission on collections net of refunds —
  all rates snapshotted so raises never rewrite history.
- **Cash drawer that never reconciles.** Decision: every payment,
  refund, account charge, gift-card movement and payout is a
  record; end-of-day report shows expected totals by method.
  Sequential VAT invoices whose numbers are never reused, and a
  supplementary invoice for charges (storage fees) that appear
  after the first invoice instead of double-invoicing.

## Architecture decisions

- Python 3 standard library only; runs offline on the shop PC.
- Single SQLite database file (WAL, foreign keys on). Corrupt,
  empty or foreign files are refused, never silently replaced.
  Every mutation is one transaction; a rejected operation rolls
  back completely.
- Integer cents for money (whole units for zero-decimal
  currencies), basis points for percentages. No floats anywhere in
  stored data — the backup validator rejects them. Currencies are
  grouped, never mixed or converted.
- Guarded state machines everywhere (job pipeline, claims, gift
  cards, invoices, assignments): illegal transitions are conflicts
  with clear messages, not silent no-ops.
- Sequence numbers (ticket, tag, invoice, gift card) come from
  high-water counters that only move forward; restore merges the
  marks and remembers retired identifiers.
- Full CLI (121 commands, JSON output) plus a read-only localhost
  dashboard with strict Host validation. Mutations only through
  the CLI/service layer.
- CSV import/export for customers, catalog, inventory and expenses
  with formula-injection escaping; JSON backup/restore validated
  semantically (totals, caps, ledgers, stock sums, VAT splits)
  before replacing anything, and never without explicit wipe
  confirmation.
- Demo shop seeded idempotently; refuses to merge into a database
  that already holds real records.

## Pricing and packaging

Single-business license, one shop location. Price band $19–$49 per
the TITAN listings plan, final price set at publish time. Ships as
a zip with `install.bat`, `run.bat`, `build-exe.bat` and this
documentation; documentation in English only.

## Explicit non-goals for v1

- No cloud sync, multi-branch, or customer-facing app.
- No card-terminal integration; payments are recorded, not
  processed.
- No SMS/email sending; warnings and reminders are recorded, the
  shop sends them through its own channels.
- No photo storage; the intake photo-note field records where the
  shop keeps its own photos.

## Quality bar

300+ automated tests minimum, all passing, covering the pipeline
transition matrix, money invariants, deposit/refund routes,
gift-card ledger, claims cap, storage accrual, backup validation
and the CLI/dashboard. Independent review before packaging and
publishing.
