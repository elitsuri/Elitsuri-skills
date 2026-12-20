# LaundryDesk Pro — Product Meeting

Attendees: Product lead, Lead engineer, QA lead, Sales (TITAN
Software Labs). Subject: scope and rules for a local-first laundry /
dry-cleaning shop management application, in the same house style as
the existing Desk Pro line.

## What shop owners actually lose money on

- **Lost and mixed-up garments.** Without a tag on every piece, the
  counter argues from memory. Decision: every garment line gets a
  unique tag at intake, never reused, searchable in one command.
- **Delicate items taken in without a record.** Silk, leather and
  cashmere come back "damaged" with no note of pre-existing wear.
  Decision: delicate intake requires the customer's recorded
  acknowledgment plus damage/stain notes before the order exists.
- **Rewashes charged twice, or QC skipped.** Decision: an explicit
  quality-check stage. Fail sends the order back to cleaning free,
  with counters; ready is unreachable without a QC pass.
- **Unclaimed clothes filling the rails.** Decision: free storage
  window, then a per-day fee that accrues idempotently, recorded
  warnings, and disposal only after the policy period *and* the
  minimum warnings — so the shop can prove it tried.
- **Machines run past maintenance, loads that ruin whites.**
  Decision: maintenance-overdue and out-of-service machines are
  hard-blocked; loads enforce capacity and colour/fabric separation
  (whites vs darks, delicates alone, mixed bags separate), with a
  planner that suggests safe batches.
- **Prepaid packs and loyalty as informal IOUs.** Decision: credit
  packs with an exactly-once ledger (idempotency keys, so a retried
  click never double-debits), expiry, pro-rata refund of unused
  credit; loyalty earned once at completion, redeemable against
  balances, never below zero.
- **Claims settled by shouting.** Decision: compensation capped at a
  configurable multiple of the cleaning charge (default 10×, the
  industry-standard liability limit), a proper
  open/investigating/approved/paid workflow, partial payments
  capped at the approved amount.
- **Ironing paid by guesswork.** Decision: piece-rate logging per
  garment, paid once per garment per work kind, combined with
  hourly shifts and collection commission in one payroll report.
- **Cash drawer that never reconciles.** Decision: every payment,
  refund, account charge and settlement is a record; end-of-day
  report shows expected cash by method. Sequential VAT invoices
  whose numbers are never reused.

## Architecture decisions

- Python 3 standard library only; runs offline on the shop PC.
- Single atomic JSON database (temp file + fsync + rename).
  Corrupt/empty files are refused, never silently replaced.
- Integer cents for money, integer grams for weight, basis points
  for percentages. No floats anywhere in stored data — the backup
  validator rejects them.
- Guarded state machines everywhere (order pipeline, claims,
  deliveries, loads, packages, invoices): illegal transitions are
  conflicts with clear messages, not silent no-ops.
- Full CLI (91 commands, JSON output) plus a read-only localhost
  dashboard. Mutations only through the CLI/service layer.
- CSV import/export for customers, price list and orders with
  formula-injection escaping; JSON backup/restore validated
  semantically before an atomic replace.
- Demo shop seeded idempotently; refuses to merge into a database
  that already holds real records.

## Pricing and packaging

Single-business license, one shop location. Price band $19–$49 per
the TITAN listings plan, final price set at publish time. Ships as
a zip with `install.bat`, `run.bat`, `build-exe.bat` and this
documentation; documentation in English only.

## Explicit non-goals for v1

- No cloud sync, multi-branch, or customer-facing app.
- No card-terminal integration; payments are recorded, not processed.
- No SMS/email sending; warnings and reminders are recorded, the
  shop sends them through its own channels.
- No automatic machine control; loads are planned and tracked, not
  started remotely.

## Quality bar

250+ automated tests minimum, all passing, covering the pipeline,
money invariants, separation rules, claims cap, storage accrual,
backup validation and the CLI/dashboard. Independent review before
packaging and publishing.
