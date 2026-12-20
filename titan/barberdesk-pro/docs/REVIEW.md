# BarberDesk Pro — Independent Adversarial Review

Reviewer: independent (did not write this code). Scope: money integrity,
scheduling, safety/compliance gates, memberships, inventory, data safety
(CSV/JSON/SQL), web, CLI, docs-vs-reality. Every Critical/Major finding
below was reproduced by running probe code against the service layer,
CLI, or a live local HTTP server (probes kept outside the product tree).
No product code was modified.

## Overall score: 6/10 — DO NOT SELL at $49 yet

The foundation is genuinely strong: integer-cent money, `BEGIN IMMEDIATE`
transactions with a re-entrant lock, conflict-safe scheduling with
buffers, and a 275-test suite that passes. But two normal-workflow money
bugs (membership credits double-spent; payroll commission exceeding money
collected) plus a cluster of lifecycle/deposit/void holes would burn a
paying shop's trust in the first month. Fix the 2 Criticals and the
Major list, add regression tests for each, then re-review.

## Test suite (run by reviewer)

```
cd barberdesk-pro && PYTHONPATH=src python3 -m unittest discover -s tests
Ran 275 tests in 4.562s — OK   (second run; first run 9.793s, also OK)
```

No flaky/time-dependent tests observed: tests inject a fixed clock
(`tests/helpers.py`), no `datetime.now`/`sleep`/`random` in tests. The
suite's blind spots are exactly the findings below (e.g. no test redeems
a membership *before* completing, or combines membership + add-on in
payroll).

## Critical

### C1. Membership credit double-spent: redeem-then-complete burns 2 credits for 1 cut
- Where: `services.py:1335` `redeem_membership` sets
  `appointments.membership_id`; `services.py:965` `complete_appointment`
  then does `use_membership = membership_id or appt["membership_id"]` and
  calls `_redeem_membership_inner` again unconditionally.
- Reproduction (probe): 10-credit pack → `redeem_membership` → 9 credits
  → `complete_appointment` (no membership argument, the natural CLI flow
  `membership redeem` then `appointment complete`) → **8 credits**,
  invoice total 0. One cut, two credits.
- Also: calling `redeem_membership` twice on the same appointment burns
  2 credits (10 → 8) with no guard.
- Impact: customers silently lose prepaid cuts; ledger shows two
  `redeem` rows for one appointment. Direct money loss / disputes.
- Fix: track redemption state per appointment (e.g. only redeem in
  `complete_appointment` if no `membership_ledger` redeem row exists for
  that appointment, or make `redeem_membership` a pure assignment and
  debit exactly once at completion). Reject a second redeem on an
  appointment that already has one. Add regression tests for
  redeem→complete, redeem→redeem, complete-with-membership (single debit).

### C2. Payroll commission can exceed money collected (membership + add-on)
- Where: `services.py:1775` `payroll` — `membership_credit` lines are
  skipped, but the full-price `service` line is allocated against an
  invoice total that was reduced by the membership credit.
- Reproduction: fade 3500 covered by membership + beard add-on 1800 →
  invoice subtotal/total 1800, paid 1800. Payroll reports
  `commissionable_cents=5300`, `commission_cents=2385` at 45% — the shop
  pays out **2385¢ commission on 1800¢ collected**.
- Impact: owner overpays every membership redemption that has any paid
  add-on/retail on the same invoice. Headline feature ("commission on
  collected money only") is false in this combination.
- Fix: allocate collected money across *all* lines including the
  negative membership-credit line (as `reports._line_revenue` already
  does), or cap commissionable at the collected share of the invoice.
  Decide and document whether membership-covered services earn commission
  at all; if yes, base it on the membership's per-credit value, not the
  list price, and never above collected. Add the exact probe as a test.

## Major

### M1. Deposit gate bypass: completing from `checked_in` skips `start_service`
- `services.py:965` allows completion from `checked_in` or `in_service`;
  the deposit check lives only in `start_service` (`services.py:950`).
- Repro: color service, deposit_required 2700, paid 0 → `start_service`
  correctly raises → `complete_appointment` from `checked_in` succeeds,
  invoice 9000. Same for a seated walk-in. This also defeats full-prepay
  for flagged no-show clients if the operator completes directly.
- Fix: require `in_service` for completion, or repeat the deposit check
  in `complete_appointment`. README lifecycle says
  booked → checked in → in service → completed; enforce it.

### M2. Redeemed credit is lost on cancel/no-show; pre-redeem past expiry wedges the appointment
- `services.py:837/872` cancel/no-show never restore a redeemed
  membership credit. Repro: redeem (10→9), early-cancel with no fee →
  still 9. Monthly fair-use count is likewise not restored.
- `redeem_membership` validates expiry *today*, not on the appointment
  date. Repro: membership expires Feb 7, redeem Feb 2 for a Feb 20
  appointment (allowed, credit taken), then completion on Feb 20 raises
  "membership is expired" and the appointment is stuck `in_service`
  with no way to clear `membership_id` via CLI/API.
- Fix: restore credit/fair-use on cancel/no-show (ledger `restore` row),
  validate membership validity on the appointment date at redeem time,
  and let completion proceed if the credit was already legitimately
  debited (see C1 fix).

### M3. Voiding an invoice does not unwind what it sold
- `services.py:1742` `void_invoice(refund_payments=True)` refunds money
  and restocks products, but: voiding a **membership sale** invoice
  leaves the membership `active` with all 10 credits — repro: sell pack
  27000, void+refund, then redeem successfully. Free membership.
  Voiding a completed service invoice does not restore the membership
  credit spent on it, and the appointment stays `completed`.
- Fix: voiding a membership invoice cancels/zeroes the membership (or
  block void and require a membership-cancel flow); voiding a service
  invoice restores any redeemed credit. At minimum, refuse to void
  membership invoices without cancelling the membership.

### M4. Tip on gift-card / client-credit payments is never collected, but payroll owes it
- `services.py:1635` debits only `amount_cents` from the gift card /
  client credit; `tip_cents` is recorded with no funding source.
- Repro: pay 3500 by gift card + 1000 tip → card debited 3500 only,
  payroll `tips_cents=1000` owed to the barber. Same with client credit
  (balance 3500 → 0, tip 1000 owed). Unless the tip was separate cash
  (undocumented, and not how card tips work in this system), the shop
  pays tips it never collected.
- Fix: debit amount+tip from gift card/credit (checking balance for the
  sum), or reject tips on those methods and require a separate cash tip
  payment. Document the rule.

### M5. Refund restoration traps money: deposit refunds and expired gift cards
- Refunding a `deposit`-method payment (`services.py:1687`) credits the
  deposit ledger of a completed/cancelled appointment. Repro: color
  invoice, deposit payment 2700 refunded → `deposit_balance=2700`,
  client credit 0, invoice balance back to 9000, and repaying with
  `method="deposit"` is rejected for external payments. The 2700 is
  stranded; if the client pays the balance in cash, the shop has
  double-collected.
- Refunding to an expired gift card restores its balance (5000) but it
  can never be spent ("gift card has expired").
- Fix: refund deposit payments to client credit (or cash-out record),
  not back into a dead appointment's deposit ledger; refund expired
  gift cards to client credit or extend/reactivate with an audit note.

### M6. Check-in sanitation is evaluated at `starts_at`, not now; no revalidation at start/complete
- `services.py:481/930`: `check_chair_usable(..., for_booking=False)`
  uses `check_at = starts`. Repro A: sanitation logged Feb 3 09:30 for a
  Feb 3 10:00 appointment; check-in on **Feb 5** (sanitation 48.5h old)
  succeeds. Repro B: sanitation 1h old now, check-in a day early is
  blocked because it would be 25h old at `starts_at`.
- `start_service`/`complete_appointment` re-check nothing: repro —
  barber deactivated + license expired after check-in → start and
  complete both succeed; client deactivated and service flipped to
  chemical after booking → check-in and complete succeed.
- Fix: check sanitation freshness at `now()` on check-in (and ideally
  start); revalidate barber active/license and client/service
  eligibility at check-in. The README claim "check-in re-checks
  freshness" is currently true only in a time-travel sense.

### M7. Chemical-service gate holes (minor without DOB, future consent, allergy text, category flip)
- `services.py:253`: under-16 chemical block uses computed age only.
  Repro: client `is_minor=True`, no date of birth, guardian on file,
  consent + patch test → chemical booking **allowed**, contradicting
  "chemical services are never offered under 16".
- `add_client` (`services.py:130`) accepts `consent_signed_on` in the
  future (2027) and `consent_valid` returns True today; chemical booking
  allowed. `sign_consent` correctly rejects future dates — the add/CSV
  import path does not.
- Allergy block is exact substring of `chemical_type`: allergies
  "PPD allergy" does **not** block a `ppd-dye` service; only the literal
  "ppd-dye" does.
- `update_service` (`services.py:549`) breaks the add-time invariant:
  changing category to `color` leaves `chemical=0`; setting
  `chemical=False` on Hair Color leaves category `color` bookable with
  no consent/patch test. (API-only today — no CLI update command — but
  it is the public service API and CSV/restore can create the same state.)
- Fix: treat `is_minor` as under-16 for chemical purposes; reject future
  consent on every path and require `signed_on <= today <= expires_on`;
  match allergy tokens (split chemical_type on `-`, check parts) or
  require manager override for any allergy text on chemical services;
  enforce `category == "color" ⇒ chemical` in update too.

### M8. Add-ons don't raise the deposit and skip most eligibility gates
- `services.py:714`: after a flagged client prepays 100% (3500), adding
  a beard add-on raises the total to 5300 but `deposit_required_cents`
  stays 3500 — full-prepay enforcement is bypassed; same for
  long/chemical deposit percentages.
- Add-on also succeeds with the barber inactive + license expired, and
  after the appointment time with stale sanitation (only specialty,
  chair type, working hours, conflicts, and client chemical eligibility
  are checked).
- Fix: recompute `deposit_required_cents` from the new total on add-on;
  run the same barber/chair eligibility checks as booking.

### M9. Main service price is not snapshotted at booking
- `appointment_total_cents` (`services.py:764`) and completion read the
  service's *current* price (add-on prices are snapshotted; the main
  service is not). Repro: book fade at 3500, `update_service` price to
  9900 → appointment total and invoice become **9900**. Late-cancel /
  no-show fees likewise reprice retroactively.
- Fix: snapshot `price_cents` (and ideally duration/buffer) on the
  appointment at booking; invoice and fees use the snapshot.

### M10. Backup restore accepts corrupt invariants despite "validates everything"
- `io_csv.py:311` validates structure/types/enums/FKs/settings ranges,
  but repro restores all succeeded with: gift-card balance −9999, stock
  −50, negative prices; appointment `starts_at="not-a-date"`;
  barber `working_hours="{broken"` (then `barber_hours()` returns `{}`
  = "not configured" = **working-hours check fails open**),
  `commission_bps=999999`, `license_expires_on="garbage"`, service
  `category="bogus"`, `duration_minutes=-30`, `chemical=999`;
  `family_client_ids="abc,def"` (later `redeem_membership` crashes with
  raw `ValueError`, not a `BarberError`).
- What restore does well: wrong app/schema, missing tables, duplicate
  unique keys, and nulls in NOT NULL columns are rejected and existing
  data is preserved (transaction rollback verified).
- Fix: range-check every numeric column (non-negative money/stock/
  credits, bps 0–10000, booleans 0/1, durations), parse every date/
  timestamp column, validate enum-like text columns (category,
  specialties, plan type, methods, kinds), validate `working_hours`
  JSON and `family_client_ids`, and cross-check obvious invariants
  (refunded ≤ amount, balance ≤ initial). README must not claim
  "validates everything" until then.

### M11. Web dashboard: no Host validation (DNS-rebinding), malformed requests crash the handler
- `web.py:233/244`: any `Host` header is accepted and there is no auth.
  Repro: `GET /clients` with `Host: evil.example.com` → 200 (page
  contains the CSRF token); POST with that token + evil Origin → client
  created. A malicious website using DNS rebinding against
  127.0.0.1:8767 can therefore read client PII and mutate data despite
  the CSRF token. Binding 127.0.0.1 only (verified, other hosts refused)
  does not stop rebinding.
- Malformed `Content-Length: abc` and invalid-UTF-8 bodies raise
  uncaught `ValueError`/`UnicodeDecodeError`, dropping the connection
  with a server traceback.
- Fix: reject non-localhost `Host` headers (allow `127.0.0.1`/`localhost`
  with optional port), consider an `Origin`/`Referer` check on POST,
  add basic security headers, and wrap request parsing in error handling
  returning 400.

### M12. Walk-in lifecycle is disconnected from its appointment
- `finish_walkin` (`services.py:1145`) marks the walk-in done but leaves
  the seated appointment `checked_in`, which keeps blocking the barber
  and chair (repro: booking the same barber at that time conflicts with
  the "finished" walk-in). Conversely completing the appointment leaves
  the walk-in `in_service`. There is no single flow that invoices and
  frees the chair.
- Fix: finishing a walk-in should complete (or require completing) its
  appointment; completing an appointment should close its walk-in.

### M13. Payroll refunds are retroactive; no clawback in the refund period
- `payroll` subtracts `refunded_cents` from payments in the period they
  were *received*, whenever the refund happened. Repro: February payroll
  commission 1575 + tips 500; refund everything on Mar 5 → February
  payroll recomputes to 0, March payroll shows 0 (no negative clawback).
  If February was already paid out, the books silently rewrite history
  and March never recovers it. Same pattern in revenue reports.
- Fix: attribute refunds to the refund date (the `refunds` table has
  `created_at`) so a later period shows the clawback; document it.

### M14. CSV export/import are not round-trippable as claimed
- Exported appointments CSV cannot be re-imported: export writes raw IDs
  (`client_id,barber_id,...`), import requires
  `barber_name,service_name` → "CSV missing columns" (repro).
- Re-importing exported clients duplicates everyone (8 → 16, repro) and
  silently drops `id`, `active`, `no_show_count`, `consent_expires_on`,
  `preferred_barber_id`.
- A UTF-8 BOM header (typical Excel export) is rejected:
  "CSV missing columns: name" — CLI reads with `encoding="utf-8"`, not
  `utf-8-sig`.
- Row-level errors otherwise work well (bad email, minor without
  guardian, extra columns all reported with row numbers; valid rows
  import).
- Fix: align export/import schemas (or document export as report-only),
  dedupe clients on email, accept BOM. README "CSV round-trips" is
  currently false for appointments.

### M15. No-show flag acquired after booking is never enforced on existing bookings
- Repro: book a future appointment, then accrue 3 no-shows → client is
  flagged, but the existing booking still has `deposit_required=0` and
  `start_service` succeeds with no prepay. Combined with M1/M8, the
  "flagged clients must prepay in full" rule has three bypasses.
- Fix: at check-in/start, if the client is flagged and deposit paid <
  required-for-flagged, block until prepaid (or recompute deposit
  requirement when the flag trips).

## Minor

- **API-only discount-cap bypass:** `create_invoice` accepts arbitrary
  negative `membership_credit` lines (10000 − 9000 = 1000 invoice, no
  membership). Not reachable via CLI/web; restrict negative lines to the
  internal completion path.
- **Membership date/status laxity:** future-start membership can be
  redeemed today; selling with a past `starts_on` takes payment for an
  already-expired membership; selling to an inactive client succeeds;
  `add_membership_credits` tops up a cancelled membership; duplicate
  family IDs stored verbatim (`"2,2"`); freezing a monthly plan does not
  pause its 30-day fair-use period (46-day freeze → used count reset on
  unfreeze, expiry extended — customer-favorable but inconsistent with
  "freeze pauses the clock"); `valid_days` is inclusive (+1 day).
- **Fee boundary/VAT:** cancelling exactly 24h before start charges the
  late fee (document the boundary); with 20% VAT a 4500 late fee becomes
  a 5400 invoice — deposit forfeiture covers only the pre-VAT fee, so
  the client owes more than the quoted fee percent. Decide/document.
- **No-show after check-in** is allowed (100% fee + count) even though
  the client demonstrably showed up; consider requiring `booked` only.
- **Walk-in wait estimate** ignores `called` walk-ins ahead (45 → 0 min
  when the person ahead is called) and ignores booked appointments
  entirely; `add_walkin` accepts inactive services/barbers (seat-time
  validation catches some of this). Booking a standard service with no
  chair at all is allowed — document if intentional.
- **CLI rough edges:** `--db` pointing at a directory and
  `serve --port 99999` produce raw tracebacks (exit 1) instead of clean
  errors; `payroll --hours` without `--barber` is silently ignored;
  docstring example `report summary --json` fails (`--json` must precede
  the command, as README correctly says); non-JSON output hides nested
  data (invoice lines/payments, recurring appointments); there are no
  CLI update/deactivate commands for clients/barbers/services/products,
  so "full CLI" overclaims — a price change or typo fix requires the
  Python API. Unique-constraint errors leak raw SQLite text
  ("UNIQUE constraint failed: gift_cards.code").
- **Seed demo:** README's example seeds demo data into `shop.db`,
  including a redeemable gift card `DEMO-GIFT-50` (5000¢) with a known
  code; seeding is not atomic, so a mid-seed failure leaves partial demo
  data and retry hits unique-name errors.
- **Gift cards / client credit issuance** records no sale/payment, so
  revenue is recognized only at redemption/spend and staff can create
  balance from nothing — acceptable for a trusted-operator tool, but
  document it; creating an already-expired gift card is allowed.
- **Reports:** `_line_revenue` attributes collected money to the invoice
  *issue* period (all-time paid), inconsistent with `revenue_summary`'s
  payment-date collection; `open_balance_cents` is all-time inside a
  period report; chair utilization capacity assumes 600 min/day
  regardless of actual hours (documented in code, not in README output).
- **CSV formula guard** covers `= + - @ \t \r` at position 0 (verified),
  but a value with a leading space (`" =2+5+cmd"`, only creatable via
  restore/API since text fields are stripped) is exported unguarded;
  negative numbers export as `'-5` text.
- **`percent_of` on negatives** rounds toward +∞ (−1050 at 5% → −52,
  not −53); only reachable via negative invoice lines.
- **Web:** no `X-Content-Type-Options`/frame/CSP headers; PUT/DELETE
  return 501 (fine). CSRF token is per-process and embedded in every
  form (fine once Host is validated).
- **Time off / buffers:** an appointment starting the day before time
  off can cross midnight into it; cleanup buffer may extend past
  closing time. Both plausibly intentional — document.

## Verified correct (do not break these)

- **Money math:** integer cents throughout; VAT/discount/percent/bps
  half-up (20% VAT on 999 → 200; 5% of 1050 → 53); discount cap enforced
  on normal paths (31% > 30% cap rejected); invoice subtotal cannot go
  negative; overpayment rejected; partial payments track balance/status.
- **Refunds capped:** refund > paid and tip-refund > tip rejected;
  double refund rejected; gift-card and client-credit balances restored
  on refund (subject to M5 traps); refunded money earns no commission
  when refunded in the same period; tips never commissionable; payroll
  nets VAT + discount correctly (3500 −10% +20% VAT → commissionable
  3150); partial collection earns proportional commission (1000 of 3500
  → commissionable 1000).
- **Gift cards / credit:** expired card rejected, over-redeem rejected,
  insufficient client credit rejected, duplicate code rejected,
  `method="deposit"` rejected for external payments, deposit overpay
  rejected, gift-card deposit method rejected. **Concurrency:** two
  service instances on one DB file racing to redeem a 5000 gift card —
  exactly one succeeds, balance ends at 0 (`BEGIN IMMEDIATE` works).
- **Scheduling:** barber and chair double-booking blocked including
  buffers; boundary-touching at buffer end (10:45) allowed, 10:44
  blocked; cancelled slots free up; reschedule into conflict rejected
  with original unchanged; recurring series is atomic (week-3 conflict
  rolls back all occurrences and the series row); add-on conflicts and
  specialty checked; working hours, days off, inactive
  barber/client/service/chair, out-of-service chair all block booking.
- **Safety gates at booking:** expired/missing license blocks (license
  expiring on the appointment day is allowed, day before blocks);
  specialty mismatch blocks; sanitation overdue blocks booking and a
  fresh log unblocks; chemical service requires valid consent + passed,
  unexpired patch test; failed patch test blocks; under-16 by DOB
  blocked from chemical; minors require guardian name+phone; flagged
  no-show client must prepay at booking time.
- **Lifecycle:** complete/check-in/cancel/no-show/reschedule/pay-deposit
  on a cancelled appointment all rejected; double check-in rejected;
  cancel twice rejected (no double fee); no-show after cancel rejected;
  early cancel returns deposit to client credit; late-cancel/no-show
  deposit forfeiture with excess to credit; deposit applied on
  completion with excess to credit.
- **Memberships:** pack credits never go negative in normal redeem;
  expired/cancelled membership redeem rejected; monthly fair-use cap
  enforced and resets after 30 days; freeze extends expiry by exactly
  the frozen days (10 days → +10); family member can redeem from the
  shared pool, stranger cannot; category-restricted plans enforced;
  failed membership payment rolls back membership + invoice.
- **Inventory:** stock never negative; oversell rejected; sale rolls
  back stock + invoice when payment fails (bad gift card); void restocks
  exactly once (second void rejected, no double restock); low-stock
  report works.
- **Data safety:** SQL injection probes stored as inert text
  (`Robert'); DROP TABLE clients;--` round-trips, table intact);
  parameterized queries throughout; CSV formula injection guarded for
  `=,+,-,@` (exported as `'=...`); CSV bad rows reported per-row without
  aborting valid rows; backup restore rejects wrong app/schema/missing
  tables/duplicate uniques and preserves existing data on failure;
  backup write is atomic via tmp+replace.
- **Web:** binds 127.0.0.1 only and refuses other hosts; XSS escaped
  (`<script>` client name renders as `&lt;script&gt;`); POST without/with
  wrong CSRF token → 403 and no mutation; GET does not mutate.
- **CLI:** bad IDs, missing args, unknown commands, bad emails, negative
  amounts, missing import file all fail cleanly with exit 1/2 and no
  traceback; `--json` before the command produces valid JSON;
  `seed-demo` is idempotent on second run.
- **Docs/packaging:** README feature list is mostly accurate (exceptions:
  M6, M10, M14, "full CLI", lifecycle in M1); no personal details leaked
  anywhere (demo data is fictional, `example.com`, 555 numbers);
  `LICENSE` (proprietary single-location), `install.bat` (offline,
  stdlib-only, checks Python ≥3.11), `run.bat`, and `build-exe.bat`
  (PyInstaller in a local venv, demo data bundled) are present and sane;
  timestamps are timezone-aware and cross-offset conflicts are detected
  correctly (12:00+02:00 conflicts with 10:00Z).

## Recommended gate before sale

1. Fix C1 + C2 with regression tests (the exact probes above).
2. Fix M1–M9, M12, M15 (money/lifecycle/safety), M10–M11 (data/web
   trust), M13–M14 (accounting/docs honesty) — or explicitly document
   any behavior kept by design in the README.
3. Re-run the full suite plus new tests; independent re-review of the
   membership/payroll/deposit paths before listing at $49.
