# NailDesk Pro — Independent Adversarial Review

Reviewer role: independent adversarial reviewer (did not write this code).
Scope: `src/naildesk/` (services, domain, store, cli, web, io_csv, reports),
tests, README claims. Method: read all source, ran the suite, and probed the
service layer, CLI, and a live local HTTP server with throwaway scripts
outside the product tree. Every Critical/Major finding below was reproduced
by running code; amounts are integer cents. No product code was modified.

Test suite as shipped: **256 tests, all passing** (`PYTHONPATH=src python3 -m
unittest discover -s tests`, ~1.3 s). The holes below are in paths the suite
does not cover — mostly refund/void/invoice-combination paths.

## Verdict

**Score: 5/10. DO NOT SELL at $49 yet.**

The core is genuinely strong: safety gates re-checked at completion,
`BEGIN IMMEDIATE` money transactions, concurrent gift-card double-spend
correctly serialized (verified with two connections), atomic recurring
booking and retail sale, honest commission clawback on refund. But several
ordinary operator actions — refunding a payment, voiding an invoice,
creating a second invoice — silently create money, credits, or stock, and
backup restore fails on common real data. Those are exactly the failures a
paying salon discovers months later in its books. Fix the Critical list and
this becomes sellable; none of the fixes are architectural.

Counts: **4 Critical, 9 Major, 11 Minor.**

---

## Critical

### C1. `refund_payment` / `void_invoice` create money on deposit, gift-card-sale, and membership-purchase payments
`services.py:1760` (refund), `services.py:1794` (void)

`refund_payment` only refuses payments whose *method* is
`membership-credit`/`deposit`. It does not look at payment *kind*, so the
cash/card payments that fund deposits, gift cards, and memberships can be
refunded while the funded balance stays alive. All reproduced via the
public API (and reachable from the CLI: `invoice refund <payment_id>`):

- Deposit 900 paid by card → refund that payment (-900) → complete visit →
  invoice still applies the 900 deposit. Client got the money back **and**
  the credit.
- Gift card sold for 10000 → refund the sale payment (-10000) → card
  balance still 10000 and spendable (verified by selling a product with it).
- Membership pack bought for 16000 → refund the purchase payment → pack
  still `active` with all 4 credits.
- Same via void: voiding the membership-purchase invoice reverses the
  payment but leaves the pack active with full credits.
- Gift-card-funded deposit variant is worse: refund re-credits the gift
  card to full **and** the deposit ledger still applies 900 to the invoice.

Impact: direct money creation / free services, invisible in reports
(collected cash drops, liabilities do not).
Fix direction: refund/void must be kind-aware — refuse or properly unwind
`deposit`, `gift-card-sale`, and `membership-purchase` payments (debit the
deposit ledger / deactivate the card / cancel the pack and its ledger),
inside the same transaction.

### C2. Invoice membership application can spend another pack's value, pre-completion, and survive cancellation
`services.py:1600-1638` (`_create_invoice_impl`)

The membership block trusts the caller-supplied `membership_id` for the
applied *value* but debits whatever pack is attached to the appointment,
and never checks appointment status:

- Appointment redeemed pack A (credit value 1000); invoice created with
  `membership_id=` pack B (value 10000) applied 3600 of B's value while B
  was never debited (B remaining unchanged).
- Invoice created against a merely *scheduled* appointment applied the
  full 4500 membership credit; cancelling the appointment then restored
  the credit to the pack while the invoice stayed paid. Free visit value,
  credit back in hand.
- Invoice against a *no-show* appointment applied 4000 of membership
  credit to a visit that never happened (on top of the forfeited deposit).

Impact: membership money applied without a corresponding debit; breaks the
README's "debited exactly once per visit" promise.
Fix direction: require `appointment.status == "completed"`, require the
applied membership to be the appointment's own redeemed membership (reject
a mismatched `membership_id`), and debit/apply from one and the same pack.

### C3. Second invoice for the same visit re-applies membership credit and double-charges / double-pays commission
`services.py:1616` (guard), `services.py:1872` (`invoice_for_appointment`)

The re-application guard only fires when a prior invoice has
`membership_applied_cents > 0`. Reproduced: first invoice where the
deposit covered the whole total applied 0 membership cents (credit still
debited); a second invoice for the same appointment then applied 2000 of
the same already-spent credit. Separately, `invoice_for_appointment` can
be called repeatedly with no guard: two full-price invoices for one
4500 visit, both paid, produced payroll collected base 9000 and double
commission (1800 instead of 900) for one 60-minute visit.

Impact: README explicitly promises "a second invoice for the same visit
cannot re-apply it" — false in the zero-applied case; duplicate invoicing
also inflates commission payroll.
Fix direction: track credit application per appointment (flag or ledger
row) regardless of applied amount; refuse a second non-void invoice for an
appointment unless it is explicitly an extras-only invoice.

### C4. Product invoice lines never touch stock, but voiding restocks — inventory from nothing
`services.py:1564-1571` (line validation), `services.py:1831-1836` (void)

`create_invoice` with a `product_id` line checks expiry only: no stock
check, no decrement, no active check. Reproduced: invoiced 5 units
(stock 20 → still 20), voided → stock 25. Also invoiced 9999 units of a
20-stock product, and invoiced an inactive product, both accepted.
`void_invoice` unconditionally restocks every product line.

Impact: stock counts and inventory value inflate on every void of a
manually-created product invoice; overselling through invoice lines is
unbounded. Breaks "stock never goes below zero / every movement ledgered"
in spirit (the void movement is ledgered, the missing sale movement is not).
Fix direction: either decrement stock (with availability + active checks)
when a product line is invoiced, or only restock lines that were actually
decremented (record which).

---

## Major

### M1. Stored XSS on the compliance page
`web.py:184`

Incident rows render any cell whose text starts with `<form` as raw HTML
(to allow the Resolve button). An incident description of
`<form><script>alert(1)</script>` is served unescaped on `/compliance`
(verified against a live server). Incident text can arrive via CLI,
restore, or another staff member; the README's "escaped output" claim is
false for this page, and the script runs in the operator's browser on the
dashboard origin, where it can read the CSRF token from the page and POST.
Fix: build the button cell separately from data cells; escape everything.

### M2. Backup restore fails on common real data (FK order)
`io_csv.py:301-318` (`_restore_tables`)

Delete/insert follows raw `TABLES` order, which violates foreign keys.
Reproduced clean-backup restore failures (nothing restored, misleading
"broken references" error) when the data contains: any gift-card sale
payment, a client with a preferred technician, or a redeemed membership
(ledger row referencing an appointment). Baseline data restores fine,
which is presumably why tests pass. A salon discovers this when it
actually needs the backup.
Fix: delete/insert in true dependency order (or `PRAGMA defer_foreign_keys`
inside the transaction with the existing `foreign_key_check` before commit).

### M3. Restore validation accepts corrupt values that break safety gates and books
`io_csv.py:239-298` (`_validate_backup`)

Validation checks column names and str/int types, but not ranges, dates,
boolean domains, or several vocabularies. Reproduced accepted restore
with: stock -50, service price -1000, technician commission 999999 bps,
`medical_clearance = "false"` (string), invalid consent date. The string
`"false"` is truthy in Python: a diabetic client then **booked a pedicure
without medical clearance**. Negative gift-card balance / inflated
remaining credits are likewise accepted where restore otherwise works.
README claims restore "fully validates … column types, choice
vocabularies" — it does not.
Fix: per-column type/range/date/boolean validation mirroring the service
layer's rules before replacing data.

### M4. Changing a service's kind (or blanking overrides) silently disables allergy/skill/station gates
`services.py:665` (`update_service`), `services.py:614` (`add_service`)

`update_service(kind="acrylic-full-set")` on a manicure leaves
`chemicals=""`, `required_skill="manicure"`. Reproduced: an
acrylate/HEMA-allergic client booked the acrylic-kind service with a
technician who has no acrylic skill. Similarly `add_service(...,
chemicals="")` creates a gel service an allergic client can book, and
`required_skill=""/station_type=""` creates acrylic work bookable with
any technician and no station at all. No warning in any path.
Fix: when kind changes, recompute kind-derived defaults unless explicitly
overridden in the same call; refuse empty chemicals/skill/station for
chemical/enhancement kinds (or require an explicit unsafe-override flag).

### M5. Freeze/unfreeze loop extends membership expiry indefinitely
`services.py:1254` (`unfreeze_membership`)

Unfreeze credits back `frozen_until - today` days even if unfrozen
immediately. Reproduced: three same-day freeze(+30d)/unfreeze cycles moved
expiry 2026-08-01 → 2026-10-30 with zero days actually frozen.
Fix: record the freeze start date; extend only by days actually frozen.

### M6. Waitlist booking ignores queue order, desired date/window, and technician preference
`services.py:1132` (`book_from_waitlist`)

Reproduced: second waitlist entry booked ahead of the first, on a
different date and time than desired, with a different technician than
requested — no check or warning. If the waitlist is sold as a fairness
queue ("offer/book flow"), this is a silent queue-jump.
Fix: at minimum warn/require confirmation when booking out of order or
outside the desired window/preference; ideally only the head entry for a
slot is bookable.

### M7. Recurring series over-commits membership credits; reschedule never re-checks the membership
`services.py:811` (`book_recurring`), `services.py:983` (reschedule)

Booking checks only `remaining_credits >= 1` per occurrence and debits
nothing: a 1-credit pack booked a 4-visit recurring series. The shortfall
surfaces at completion time, visit by visit. Rescheduling also performs
no membership check: reproduced rescheduling past the pack's expiry and
while the pack was frozen. (Completion does re-check and refuses, so the
client is turned away at the door instead of at booking.)
Fix: count already-booked unredeemed visits against remaining credits at
booking/recurring time; re-run `_check_membership_usable` on reschedule.

### M8. Gift-card-funded deposit refunded on cancel is not re-credited to the card
`services.py:877-963` (cancel / no-show)

Deposit 900 paid by gift card, early cancel: refund recorded as a -900
`other` cash payment, gift-card balance stayed debited (4100 of 5000).
The salon keeps the gift-card money and pays out cash; collected-cash
reports also drop by 900 although no cash left. Same shape on the
no-show remainder path.
Fix: refund to the original tender — re-credit the gift card (the payment
rows already store `gift_card_id`).

### M9. Dashboard has no Host validation and no auth; `--host` exposes medical data silently
`web.py:240-261` (`do_GET`), `cli.py:175` (`serve --host`)

Verified live: `GET /clients` with `Host: evil.example` returns 200 with
DOB, allergies, and medical flags. With no Host allowlist, DNS rebinding
lets a malicious website read these pages from the operator's browser
(CSRF token protects POSTs, not reads). `serve --host 0.0.0.0` additionally
publishes the unauthenticated dashboard (including incident resolve and
client creation, token scrapable from the page) to the LAN with no warning.
Fix: reject non-local Host headers by default; warn/refuse non-loopback
binds without an explicit acknowledgement.

---

## Minor

1. **CLI tracebacks on hostile input** (`services.py:90`, `cli.py:451`):
   huge ID (`client consent 99999999999999999999999`) → uncaught
   `OverflowError` traceback; `serve --port 99999` likewise. Negative and
   huge money amounts are handled cleanly. Cap IDs in `_get_or_404` and
   catch `OverflowError` in `main`.
2. **Web malformed Content-Length** (`web.py:264`): non-numeric value
   crashes the handler thread with a traceback and drops the connection;
   negative value hangs the thread in `read(-1)`. Validate before reading.
3. **Origin check is suffix-based** (`web.py:271`): `Origin:
   http://evil.example//127.0.0.1:<port>` passes the same-origin test
   (still needs the CSRF token, so impact is low). Parse the origin and
   compare host exactly.
4. **CSV formula injection, BOM variant** (`io_csv.py:49`): `=`, `+`, `-`,
   `@`, leading-space variants are neutralized, but a name starting with
   U+FEFF followed by `=2+5` is exported unescaped. Strip BOM/zero-width
   characters before the check.
5. **Membership credit value floors** (`services.py:1200` area): 10000
   pack / 3 credits → 3333 per visit, 1 cent stranded forever and
   liability understated. Also VAT is added on top of the pack price at
   purchase (10000 → 11800 at 18% VAT) while credit value is computed from
   the pre-VAT price — document or align.
6. **Lamp hours are manual only**: completing lamp-cured work never
   increments `lamp_bulb_hours`; at 999/1000 hours unlimited future gel
   bookings succeed. The blocking gate works, but only if staff log hours.
7. **Empty technician availability = unrestricted** (`domain.py`
   `within_availability`): a technician added without availability can be
   booked at 03:00. Documented in code, not in README; the CLI default
   path hits it.
8. **Backdated `cancelled_at`** (`services.py:881`): service API accepts a
   cancellation timestamp weeks in the past, converting a late cancel
   (100% forfeit) into a full refund. CLI does not expose it; still,
   clamp to now.
9. **Completion cert check uses appointment date, not today**
   (`services.py:1031`): completing 7 days late with license/hygiene
   expired after the appointment date succeeded. Client eligibility and
   station compliance correctly use today.
10. **Free-form invoice/payment dates**: future `issued_on` and backdated
    `paid_on` shift revenue/commission between periods without limit
    (commission landed in a 2030 payroll run). At least bound paid_on.
11. **Waitlist accepts past desired dates**; utilization report cost grows
    linearly per technician per day (200-year range, 2 techs: 0.35 s —
    a 9999-year range is a self-DoS). Cap report ranges.

## What held up under probing (credit where due)

- Allergy, fungal/open-wound refusal, diabetes pedicure gate, minor
  guardian consent, and consent expiry are re-checked at completion —
  recording an allergy or revoking guardian consent after booking blocks
  completion.
- Deposit forfeiture math (late cancel 50%: forfeit 450 / refund 450,
  ledger sums to zero, reports agree); lifecycle transitions
  (cancel/no-show/complete on terminal states) all refuse.
- Recurring series is atomic (mid-series conflict rolls back all);
  insufficient gift-card balance rolls back membership purchase and
  retail sale completely; concurrent gift-card spend across two
  connections debits exactly once.
- Commission excludes membership-credit portions and is clawed back on
  refund; VAT and percent rounding are integer half-up, no float drift.
- CSRF token required for POSTs (403 without), cross-origin POST refused,
  SQL is parameterized (injection string stored as a plain name), unicode
  names round-trip, CSV export neutralizes the standard formula prefixes.
- Expired products cannot be sold, invoiced, or consumed; duplicate
  product consumption in one visit cannot drive stock negative.

## Docs vs reality

README claims contradicted by reproduction: "second invoice … cannot
re-apply" membership credit (C3); "debited exactly once per visit" (C2);
"void-with-reversal (gift-card and deposit balances restored, stock
restocked)" (C1, C4, M8); "restore fully validates the payload" (M3) and
restore working at all on gift-card data (M2); "escaped output" (M1);
"other websites cannot drive it" — true for POSTs, false for reads under
DNS rebinding (M9). Claims verified accurate: safety gates, atomicity,
commission-on-collected (outside C3), demo seeding shape, offline/stdlib.

## Recommended fix order

1. C1 + C2 + C3 (money creation paths) — one kind-aware refund/void
   unwind, completed-only same-pack membership application, per-visit
   application tracking.
2. C4 (stock integrity), M2 + M3 (restore must work and validate).
3. M1, M9 (web), M4 (service-kind safety), then M5–M8.
4. Add regression tests for every reproduction above; the current 256
   tests pass while all of these holes exist, so coverage of
   refund/void/second-invoice combinations is the gap to close.

---

## Fixes applied

Fixer pass, 2026-12-20. Every finding above was fixed in the service
layer (not the UI), with a regression test per finding in
`tests/test_review_regressions.py` (48 new tests; suite 256 -> 304,
all passing). One pre-existing test encoded buggy behaviour and was
corrected: `test_unfreeze_restores_and_extends_expiry` expected a
same-day freeze/unfreeze to extend expiry (M5); it now advances the
clock while frozen and asserts extension by days actually frozen.
Schema gained `memberships.frozen_since` and `invoices.extras_only`
with in-place migration for existing databases; older backups
restore with defaults for the new columns.

- **C1** — `refund_payment` is kind-aware and unwinds in the same
  transaction: refunding a `deposit` payment debits the deposit
  ledger and reduces `deposit_paid_cents` (capped at the ledger
  balance, so applied/forfeited deposits cannot refund); refunding
  a `gift-card-sale` requires the full amount and an unused card,
  then zeroes and cancels the card; refunding a
  `membership-purchase` requires the full amount and an unused
  pack, then cancels the pack via a `cancelled` ledger row.
  `void_invoice` likewise cancels the pack funded by a
  membership-purchase invoice and refuses to void a partly-used
  pack. Gift-card-funded payments refund onto the card, and the
  deposit ledger is debited, so no funded balance survives.
- **C2** — Membership application requires
  `appointment.status == "completed"`, rejects a `membership_id`
  that differs from the appointment's attached pack, and debits
  and values one and the same pack. Pre-completion and no-show
  application are refused with no debit.
- **C3** — One live (non-void, non-extras) invoice per appointment:
  a second visit invoice is a `ConflictError` regardless of how
  much membership value the first applied (including zero), so
  credit cannot re-apply and commission cannot double. Later
  extras use an explicit `extras_only` invoice (flag stored on the
  invoice), which applies no deposit/membership value and does not
  block the visit invoice. Voiding frees the visit; re-invoicing
  re-applies the same already-debited credit exactly once.
- **C4** — Product invoice lines check active/expiry/stock
  (aggregated across duplicate lines) and decrement stock in the
  invoice transaction with a ledgered movement. `void_invoice`
  restocks exactly the quantities the stock ledger shows that
  invoice decremented, so legacy invoices whose lines never
  touched stock create no inventory on void. `sell_product` no
  longer double-decrements.
- **M1** — Compliance incident rows escape every data cell; only
  the Resolve button cell (built in code, never from stored text)
  is raw HTML.
- **M2** — Restore runs with `PRAGMA defer_foreign_keys=ON` inside
  the transaction and `foreign_key_check` before commit, so
  gift-card sales, preferred technicians, redeemed memberships and
  self-referencing refund payments restore correctly while broken
  references still restore nothing.
- **M3** — Restore validates per column: integer types and ranges
  (negative stock/price, absurd commission bps rejected), booleans
  strictly 0/1 (the string `"false"` is rejected, never truthy),
  dates/datetimes parse, choice and CSV vocabularies for every
  table (payment method/kind, ledger kinds, severity, sterilization
  method/result, maintenance kind, preferred shape, required
  skill, membership service kind), availability JSON and days-off,
  emails, and cross-field consistency (remaining <= total credits,
  credit value == price // credits, gift balance <= initial,
  invoice subtotal + VAT == total and VAT matches bps, applied
  amounts <= total, line total == qty * unit, service rows must
  keep kind-inherent chemicals/skill/station). All rejections are
  atomic.
- **M4** — `add_service`/`update_service` refuse chemicals below
  the kind-inherent set and blank required skill/station for kinds
  that need them; changing `kind` recomputes
  chemicals/skill/station defaults unless explicitly overridden in
  the same call (overrides still validated). Eligibility checks
  also union kind-inherent chemicals/skill/station, so legacy or
  restored rows cannot disable the gates.
- **M5** — Freeze records `frozen_since`; unfreeze extends expiry
  only by days actually frozen. Same-day cycles extend by zero.
- **M6** — `book_from_waitlist` enforces desired date, time window,
  technician preference and queue order (no earlier
  waiting/offered entry for the same service and date), with an
  explicit `override=True` / CLI `--override` queue-jump.
- **M7** — Scheduled unredeemed visits reserve credits:
  `_check_membership_usable` requires an unreserved credit, so a
  1-credit pack cannot book a recurring series or a second visit
  (atomic rollback). Reschedule re-runs the membership check on
  the new date (expiry/freeze/kind), without demanding a new
  credit when one is already redeemed.
- **M8** — Cancel/no-show deposit refunds go to the original
  tenders, oldest first, linked via `refund_of_payment_id`:
  gift-card portions re-credit the card and record no cash
  movement; cash/card portions record negative payments of the
  same method.
- **M9** — Dashboard rejects non-local `Host` headers on GET and
  POST (DNS-rebinding reads closed); `serve` refuses non-loopback
  binds without explicit `allow_remote` / CLI `--allow-remote`
  acknowledgement and warns when used. Security headers
  (nosniff, frame denial, CSP) added.
- **Minor 1** — IDs capped at SQLite int64 in `_get_or_404`;
  `serve` validates port 1..65535; CLI catches `OverflowError`.
  Huge IDs/ports are clean errors, no tracebacks.
- **Minor 2** — Non-numeric or negative `Content-Length` returns
  400 without crashing or hanging the handler thread.
- **Minor 3** — Origin check parses the URL and compares scheme and
  netloc exactly with the Host header; suffix tricks are refused.
- **Minor 4** — CSV formula neutralization strips BOM/zero-width
  characters and whitespace before checking the first character.
- **Minor 5** — Final credit carries the division remainder
  (10000/3 applies 3333, 3333, 3334; liability includes the
  remainder while credits remain). Pack price documented as
  pre-VAT in README/REPORT, with a test pinning the behaviour.
- **Minor 6** — Completing lamp-cured work automatically logs
  ceil(duration/60) bulb hours on the station; manual logging
  still adds on top, and the exhaustion gate then blocks further
  lamp bookings.
- **Minor 7** — Empty technician availability = unrestricted is
  now documented in README and the technician CLI help, with a
  regression test pinning the documented behaviour.
- **Minor 8** — `cancelled_at` is clamped to now minus a 60-minute
  recording grace, so backdating cannot turn a late cancel into
  an early one.
- **Minor 9** — Completion checks technician certification as of
  today, not the appointment date; booking still checks the
  appointment date.
- **Minor 10** — `issued_on` and `paid_on` must not be in the
  future or more than a year in the past; `due_on` is capped at a
  year after issue.
- **Minor 11** — Waitlist rejects past desired dates; report date
  ranges are capped at five years and compliance `within_days`
  at 0..3650.
