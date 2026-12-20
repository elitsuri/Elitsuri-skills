# NailDesk Pro — product meeting notes

Attendees: product lead, builder agent, QA reviewer (roles only).
Date: 2026-12-20. Price point agreed: $49 one-time, single business,
fully local, Python standard library only, one SQLite file.

## Decisions

1. **Safety gates are enforced in the service layer**, not the UI:
   allergy/chemical matching (HEMA, acrylate, acetone, …),
   fungal-infection and open-wound refusal, diabetes/neuropathy/
   poor-circulation pedicure clearance, under-16 acrylic/gel
   guardian-consent policy with an absolute chemical age floor
   (default 12), consent validity, technician skill and
   license/hygiene certification, station sterilization, lamp
   bulb-hour, maintenance and filter blocking, full deposit and
   fresh single-use confirmation before completion. The CLI and web
   dashboard cannot bypass them.
2. **Sterilization timing:** autoclave logs are daily by default, so
   booking checks sterilization as of today (a future log cannot
   exist yet) while maintenance, filter and lamp state are checked
   as of the appointment date; completion re-checks everything on
   the day of work. A failed latest autoclave cycle always blocks;
   chemical/UV logs are traceability only and do not satisfy the
   gate.
3. **Lamp exhaustion blocks only lamp-cured work** (gel, acrylic,
   fill-in, nail art). A plain manicure at the same table may
   proceed; logging a bulb change resets the hour counter.
4. **Money is integer cents everywhere.** Deposits default to 20%
   with per-service overrides; late-cancel/no-show forfeiture is a
   policy percentage; deposits are ledger-tracked (paid / applied /
   forfeited / refunded / restored) and applied to the final
   invoice after completion.
5. **Membership credits debit exactly once per visit.** The
   appointment carries a `membership_redeemed` flag and every debit
   writes a ledger row; redeem-then-complete, complete-then-invoice
   and invoice-apply paths all check the flag first. Cancelling
   restores the credit, a no-show consumes it, and a second invoice
   for the same visit cannot re-apply the credit value.
6. **Commission pays only on collected money.** The collected share
   of an invoice excludes membership-credit payments (prepaid pack
   money was collected at purchase and must not generate full-price
   commission a second time), is capped at the invoice total,
   allocated to lines pro-rata, and reduced by refunds. Hourly pay
   for completed minutes is added separately.
7. **Revenue counts cash once:** deposits, gift-card sales and
   membership purchases count when money arrives; gift-card
   redemptions, deposit applications and membership-credit
   applications are not counted again. Forfeited deposits are
   reported as their own line.
8. **Recurring fill-ins book atomically** on a 2- or 3-week cycle
   (all occurrences or none) under one recurrence group; the
   waitlist supports offer/book with the same booking gates.
9. **Reports carry honest denominators** (n/N) for no-show,
   cancellation, rebooking and utilization rates; an empty
   denominator reports `percent: null` rather than a fake 0%.
10. **Data portability:** CSV export for every table, CSV import
    for clients/products/technicians/services with per-row errors,
    atomic JSON backup with full validation (types, vocabularies,
    uniqueness, settings, foreign keys) before restore touches data.
11. Out of scope for v1: online booking, SMS/email reminders,
    multi-location sync, card processing. No network calls at all.

## Risks noted

- Minor/chemical and medical-clearance rules vary by jurisdiction;
  defaults are strict and configurable via settings.
- The dashboard is read-mostly with a few POST actions; full data
  entry is via CLI. Acceptable for v1 at this price.
- Membership credit value is price ÷ credits (integer division);
  a pack whose price does not divide evenly leaves a small residual
  the salon keeps — documented behaviour, liability report uses the
  same per-credit value.
