# WatchDesk Pro — Product Meeting

Attendees: Product lead, Lead engineer, QA lead, Sales (TITAN
Software Labs). Subject: scope and rules for a local-first watch /
clock repair shop management application, in the same house style
as the existing Desk Pro line.

## What shop owners actually lose money on

- **"It was running when I brought it in."** A watch arrives dead,
  scratched, or water-damaged and the counter has no record. QA:
  every piece gets a registry record — brand, model, caliber,
  serial, condition, condition notes, photo-note location,
  insurance value — and fragile/damaged/water-damaged or high-value
  pieces need the customer's recorded acknowledgment before the
  ticket exists. Decision: acknowledgment is a hard intake gate,
  threshold configurable (default insurance value 5,000.00).
- **Estimates approved verbally, argued at pickup.** An overhaul
  estimate doubles after opening the case; the customer swears
  they approved the first number. Decision: bench work
  (`in_progress`) is impossible without a recorded estimate
  approval, and any later line/discount/rush change resets the
  approval so the new estimate is re-approved. This is the one
  pipeline rule that differs from a plain repair queue, and it is
  enforced in the service layer, not the UI.
- **Per-clock prices on wristwatches.** Catalog units are watch /
  clock / movement / item, enforced against the piece kind at
  intake. Prices snapshot onto the ticket; catalog edits never
  rewrite open work, and a coded line cannot be silently repriced
  inline.
- **QC by eyeball.** A watch leaves running +40 s/day and returns
  angry. Decision: QC records rate, amplitude, beat error and
  water-resistance result; a failed water test cannot pass QC;
  fail sends the job back as free rework with a counter, and
  `ready` is unreachable without a pass.
- **Warranty handled from memory.** Each service carries warranty
  days; the job warranty runs from pickup. Inside the period a
  free rework ticket opens linked to the original, same pieces,
  zero-priced lines. Service history by serial shows every visit,
  which is also what a buyer asks for when the watch is sold.
- **Deposits taken twice, or never.** Configurable deposit
  percentage due at intake, collectable in parts, hard stop once
  covered; payments capped at the balance and idempotency-keyed.
  Discounts are capped (default 30%): an over-large discount is
  rejected, never silently trimmed, because a silent trim at the
  counter becomes an argument.
- **Unclaimed watches in the safe.** Free storage window (30 days),
  then a per-day fee accruing idempotently, never into the future,
  never retroactive when the policy changes. Disposal only after
  the policy period (180 days) and recorded warnings on distinct
  days spanning a week, latest at least a week before disposal —
  the shop can prove it tried. README states plainly this is a
  configurable policy, not legal advice.
- **Parts walking away.** Movements, crystals, crowns, straps and
  batteries in one inventory; every change a logged move; stock
  never negative; retail straps sell from the same stock with
  returns refunding exactly the discounted share paid, sequential
  partial returns truing up to the cent.
- **Gift cards as informal IOUs.** Exactly-once ledger, balance
  always equals the ledger sum, expiry that blocks redemption but
  keeps the liability visible and payable on cancel-with-refund.
  Refunds return by the route the money arrived — gift-card money
  comes back as store credit, settled account money by the
  settlement tender.
- **A lost heirloom.** Claims capped at a configurable multiple
  (default 10×) of the repair charge or the insurance value,
  whichever is higher, aggregate per job so splitting a loss
  cannot multiply the cap. Lost/damaged pieces block job closure
  until the claim resolves, while the customer's other pieces can
  still be picked up.
- **Bench pay by guesswork.** Assignments per stage, hourly shifts
  without overlaps, piece rate on finished work, commission on
  collections net of refunds — all rates snapshotted.
- **Cash drawer that never reconciles.** Every payment, refund,
  account charge, gift movement and payout is a record; end-of-day
  shows expected totals by method. Sequential VAT invoices never
  reused; supplementary invoices for later storage fees.
- **Backup that restores corruption.** JSON backup with checksum;
  restore validates types, enums, foreign keys and money
  invariants semantically before touching the live database, and
  merges sequence high-water marks so claim/tag/invoice/gift
  numbers are never reissued after restoring an old backup.

## Scope decisions

- Python standard library only, single SQLite file, localhost
  read-only dashboard (Host-validated, GET/HEAD only, escaped),
  131 JSON-printing CLI commands. No card processing, no SMS/email
  sending, no cloud sync — stated as honest limits in the README.
- Demo shop seeds idempotently from `examples/demo-data.json`:
  four customers, three staff, twelve services, nine inventory
  items, four jobs across the pipeline, one gift card.
- Price point follows the Desk Pro line (see listings); the
  product ships as source with install/run/build-exe batch files.

## QA plan

- Unittest suite across domain/money, customers, catalog, watch
  registry, intake, rush/discount caps, pipeline + estimate gate,
  QC/rework, pickup/warranty, deposits/payments/refunds by route,
  gift cards, invoices, retail exact returns, inventory, staff
  payroll, claims cap, unclaimed/storage/disposal, expenses,
  18 reports, CSV round-trips and formula escaping, backup
  tamper/semantic rejection and number non-reissue, demo seed,
  CLI end-to-end flow, dashboard guards, and edge cases (corrupt
  DB refusal, rollback on failed intake, JPY, huge quantities).
- Smoke test in a temp directory: init, demo, full job flow,
  backup/restore, CSV export/import.
