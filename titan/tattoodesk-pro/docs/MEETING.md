# TattooDesk Pro — product meeting notes

Attendees: product lead, builder agent, QA reviewer (roles only).
Date: 2026-12-20. Price point agreed: $49 one-time, single business,
fully local, Python standard library only, one SQLite file.

## Decisions

1. **Safety gates are enforced in the service layer**, not the UI:
   18+ (with an opt-in guardian-consent policy), verified ID, valid
   consent, blocking medical flags, artist license/bloodborne
   certification, station sterilization/spore-test compliance,
   design approval and full deposit before work starts. The CLI and
   web dashboard cannot bypass them.
2. **Sterilization timing:** booking checks station compliance as of
   today (spore tests are weekly, so checking the appointment date
   would block all bookings more than a week out); completion
   re-checks on the day of work. A failed latest test always blocks.
3. **Money is integer cents everywhere.** Deposits default to 30%
   with per-service overrides; late-cancel/no-show forfeiture is a
   policy percentage; deposits are ledger-tracked (paid / applied /
   forfeited / refunded) and applied to the final invoice.
4. **Traceability:** completing tattoo/piercing work requires the
   single-use needle lot; ink lots, jewelry, aftercare flag and
   healing follow-ups (14 and 42 days) are recorded automatically.
5. **Commission payroll pays only on collected money**, prorated by
   the paid fraction of each invoice, so unpaid invoices never
   generate commission.
6. **Reports carry honest denominators** (n/N) for no-show and
   cancellation rates; an empty denominator reports `percent: null`
   rather than a fake 0%.
7. **Data portability:** CSV export for every table, CSV import for
   clients/products with per-row errors, atomic JSON backup with
   full foreign-key validation before restore touches data.
8. Out of scope for v1: laser-removal referrals, online booking,
   SMS/email reminders, multi-location sync. No network calls at all.

## Risks noted

- Consent/age rules vary by jurisdiction; defaults are strict (18+,
  guardian policy off) and configurable.
- The dashboard is read-mostly with a few POST actions; full data
  entry is via CLI. Acceptable for v1 at this price.
