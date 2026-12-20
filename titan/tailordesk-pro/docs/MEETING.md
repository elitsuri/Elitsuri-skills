# TailorDesk Pro — Product Meeting

Attendees: Product Manager (PM), Lead Developer (Dev), QA Lead (QA),
Sales Lead (Sales). All names are roles; no customer data discussed.

## Why a tailoring/alterations product

**PM:** Our desk-product line works because it is local-first: one
SQLite file, no subscription, the business owns its data. Tailoring
and alterations studios are a strong next vertical — every garment
is a tracked job with a promised date, measurements that must not be
lost, fittings in a diary, fabric on shelves, and a rail of finished
work waiting for pickup. Most small studios still run this on paper
tickets and memory.

**Sales:** Competing SaaS tools charge monthly and hold the client
measurement book hostage in their cloud. A one-time license undercuts
a year of SaaS immediately. Price decision: **$49**, same as the rest
of the line, single-business use.

## Scope decisions

**Dev:** The rules that must be enforced in the service layer, not
left to the UI:

- A job moves through a guarded pipeline: intake → measured →
  cutting → sewing → fitting → adjustments → qc → ready →
  picked-up, with fitting↔adjustments and qc→adjustments rework
  loops and cancellation only before ready. No skipping stages.
- Garment intake tags are unique **forever** — a tag is never
  reused after pickup or disposal, so a tag always identifies one
  garment's history. A garment can have only one live job.
- Measurement profiles are **versioned**: adding measurements
  appends a new version; old versions are never rewritten, and a
  job can pin the exact profile version it was cut from.
  Measurements are integer millimetres with plausible-range checks.
- Pickup is refused while a balance is owed. An owner override
  exists but requires a written reason, stored on the job.
- Fittings cannot double-book a tailor or a room; back-to-back is
  fine, cancelled fittings free the slot, and cancelling a job
  cancels its fittings and open assignments.
- Unclaimed work accrues storage fees after a configurable grace
  period; assessment is idempotent per date, fees join the balance
  (so they also block pickup until paid), and disposal is only
  allowed after the configured unclaimed window.

**QA:** Money rules are where desk products lose trust. Integer
cents only, half-up rounding, rush surcharges snapshotted onto the
job (later setting changes never reprice existing work), price-list
lines snapshot their base price, deposits tracked against a
configurable percent, refunds capped at money actually held,
sequential VAT invoices whose numbers are never reused even after
voiding, and marking an invoice paid records a linked payment that
voiding removes again. Fabric quantities are integer milli-units
(1.5 m = 1500) so consumption never needs floats, and stock can
never go negative.

**PM:** Payroll?

**Dev:** Tailors carry an hourly rate and a piece rate in basis
points of the job total. Assigning a stage snapshots the piece pay;
payroll sums piece + hourly for done work, excludes cancelled jobs,
and paid assignments become immutable history.

**QA:** Damage claims are the trust feature: claimed vs settled,
settlement capped at the claim, closed claims immutable, and a
settlement payout is recorded without polluting the job balance.
Reports must not flatter: on-time rate and turnaround carry
denominators and report `null` when there is nothing to divide by;
money is grouped by currency and never summed across currencies.

## Out of scope for v1

- Online booking / client-facing portals (local-first is the point).
- Card processing integration (record payments; use your reader).
- Email/SMS reminders, multi-location sync, staff login roles.
- Pattern drafting / CAD, currency conversion.

## Pricing and packaging

**Sales:** $49 one-time, single studio, proprietary license. Windows
`install.bat` / `run.bat` / `build-exe.bat`, demo data seed so a
buyer sees a working studio in one command, README with CLI examples.
