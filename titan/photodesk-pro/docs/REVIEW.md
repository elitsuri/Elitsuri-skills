# PhotoDesk Pro — Independent Adversarial Review

Reviewer: independent (did not build this product). Date: 2026-12-20.
Scope: `README.md`, `docs/MEETING.md`, `docs/REPORT.md`,
`src/photodesk/*.py` (package name confirmed: `photodesk`),
`tests/*.py`, plus throwaway probes in `/tmp` (product files were not
edited by the probes; this review is the only file written).

## Score: 6.0 / 10

The product is broad, coherent, and honestly documented, and the
builder's headline claims check out (see below). It is not yet safe to
sell at $49: several money paths can refund money the policy says to
keep, reuse invoice numbers, double-count collected revenue, and
multiply JPY amounts by 100 from the CLI, and the conflict engine
double-books second shooters and misses cross-midnight buffer/travel
windows. Those are trust-destroying defects in exactly the areas the
README promises are guarded.

## Verification performed

- Test suite re-run by reviewer:
  `PYTHONPATH=src python3 -m unittest discover -s tests`
  → `Ran 333 tests in 4.116s — OK`. The claimed 333 tests are real.
- CLI command count verified programmatically from the argparse
  subparsers: **127 commands**, as claimed.
- Adversarial probes (in-memory services with a fixed/mutable clock,
  CLI against a throwaway DB in `/tmp`, real HTTP requests to the
  dashboard) covering deposits/refunds/cancellation tiers, gift
  cards, session packs, travel fees, extra-image charges, invoice
  numbering across restore, photographer/space/gear/staff conflicts
  with buffers and time off, pipeline guards, backup/restore
  validation, CSV formula injection and duplicates, and dashboard
  Host validation/escaping.
- Confirmed working (no finding): cancellation tier boundaries
  (14/13/7/6/3/2/1 days → 0/25/50/75/100%), CSV formula escaping on
  export (`=2+2`, `+cmd`, tab-prefixed values are apostrophe-escaped),
  dashboard HTML escaping (script/img payloads in business name and
  client name render escaped), evil `Host: evil.example.com` → 403,
  duplicate gift-card code / broken FK in a backup → rejected.

Only reproduced defects are listed below. Amounts are integer cents
unless stated. "Expected" is per README/MEETING/REPORT claims.

## Critical

### C1. Cancellation forfeiture can be bypassed by waiting; early-cancel refunds get blocked later
- Repro: clock 2026-12-21; booked shoot 2026-12-22, price 35000,
  deposit 10500, pay deposit+final (35000). Cancel → correctly
  `forfeit_percent=100, forfeited=10500, refund_due=24500`.
  Advance clock to 2026-12-23 and call
  `add_refund(35000, booking_id=...)` without `--override`.
  Reverse case: cancel 20 days ahead (0% forfeit, refund due 35000),
  advance clock to 1 day before the shoot, try to refund 35000.
- Expected: refund cap fixed by the policy at cancellation time in
  both cases.
- Actual: first case refunds the full 35000 (forfeited deposit paid
  back); second case is rejected with `REFUND_CAP`. The cap is
  recomputed from *today's* notice and disabled entirely once today
  is past the shoot date; no cancellation date/forfeiture is stored.
- Where: `src/photodesk/services.py:2029` (`add_refund`, esp.
  2058–2072, condition `self.today() < shoot` at line 2068).

### C2. Invoice numbers are reused after restoring an older backup
- Repro: add a client, take `backup()`. Create invoice → `INV-0001`
  (10000). `restore()` the older backup (non-empty, so no `--yes`
  needed and no warning). Create another invoice for different work
  (20000).
- Expected: "sequential VAT invoices (`INV-0001`, …, never reused)".
- Actual: second invoice is also `INV-0001`. Numbering is
  `max(existing numbers)+1` with no persistent counter outside the
  restored tables, and restore only guards empty-over-live, not
  rolling the sequence (or gift-card codes/ids) backwards.
- Where: `src/photodesk/services.py:2406` (`create_invoice`);
  `src/photodesk/io_csv.py:828` (`restore`, guard at 836–843).

### C3. Gift-card sale + redemption double-counts collected revenue/profit
- Repro: booking total 35000. Sell gift card 10000 to the client
  (records a paid `gift-card` payment), redeem 10000 against the
  booking (records a second paid `gift-card` payment).
- Expected: net collected increases by 10000 of real money.
- Actual: `Reports.summary()["by_currency"]["USD"]["net_cents"]`
  is 20000. The same double count flows into revenue-by-month and
  profit, which sum all paid non-refund payments. (Pack purchase is
  counted once; invoice payment + schedule payment for the same
  booking likewise double-count — see M6.)
- Where: `src/photodesk/services.py:2097` (`add_gift_card` payment),
  `src/photodesk/services.py:2149` (`redeem_gift_card` payment),
  `src/photodesk/reports.py:27` (`_money_by_currency`).

### C4. CLI money edits parse JPY amounts at 100x (settings currency used instead of entity currency)
- Repro (settings currency USD): `package-add JP --price 10000
  --currency JPY` → `price_cents=10000` (correct). Then
  `package-edit 1 --price 20000` → `price_cents=2000000`.
  Likewise `payment-edit` on a JPY due payment: `--amount 5000`
  stores 500000. `refund-add` on a JPY booking also parses with the
  settings currency.
- Expected: zero-decimal JPY amounts stay whole yen on every path
  (README: "JPY amounts are whole yen, no minor unit").
- Actual: edit/refund paths parse with the studio settings currency,
  silently multiplying JPY by 100 (and mis-parsing any entity whose
  currency differs from settings).
- Where: `src/photodesk/cli.py:1001` (package-edit), `:1026`
  (addon-edit), `:1254` (payment-edit), `:1265` (refund-add),
  `:1383` (assignment-edit), `:1414` (expense-edit) — all use
  `currency` (settings) instead of the entity's currency; contrast
  booking-edit/tip-add which correctly use `booking["currency"]`.

### C5. Second shooters can be double-booked three ways
- Repro A: lead P1 booked Mon 10:00–11:00, P2 assigned as second
  shooter. Create a new booked shoot Mon 10:30 with lead = P2 →
  succeeds. Repro B: inquiry Mon 12:00 (lead P1) with P2 assigned;
  P2 booked as lead Mon 12:30; move inquiry → booked → succeeds
  with P2 in two places. Repro C: edit a booking's lead to its own
  assigned second shooter → succeeds (person is both lead and paid
  assignment).
- Expected: "conflicts are checked for … every assigned second
  shooter"; editing/reviving "re-check[s] conflicts atomically".
- Actual: `_check_conflicts` only compares lead-vs-lead and space;
  it never checks other bookings' staff assignments, and
  inquiry→booked re-checks gear but not staff.
- Where: `src/photodesk/services.py:689` (`_check_conflicts`),
  `src/photodesk/services.py:1177` (`set_booking_status`, gear-only
  re-check at 1201–1207).

### C6. Buffer/travel windows crossing midnight are invisible to conflict checks
- Repro: photographer works 00:00–23:59. Book Mon 22:00, 60 min,
  buffer 480 (occupied until Tue 07:00). Book Tue 01:00, 60 min,
  same photographer → succeeds. Same for a Tue 00:30 outdoor shoot
  with 120 min travel overlapping a Mon 22:00–23:00 shoot, and for
  the same studio space with a different photographer.
- Expected: "The occupied window includes buffer time and travel
  time both ways" for photographer, space, gear, and staff.
- Actual: all conflict queries filter `shoot_date = candidate date`
  only, so windows spilling into the adjacent day never collide.
- Where: `src/photodesk/services.py:723` (photographer/space),
  `:764` (gear), `:2629` (staff); window math at `:682`.

### C7. Idempotency keys are global and unscoped: a reused key silently fakes success on a different card/pack
- Repro: gift cards GC-A and GC-B (10000 each). Redeem GC-A 1000
  with key `K1`. Redeem GC-B 9000 with key `K1` → returns
  `duplicate: True` with GC-A's ledger row; GC-B balance unchanged,
  no error. Redeeming with the card's own issue key (`issue:<id>`)
  also returns `duplicate: True` with the *issued* ledger row.
  Same for packs: use pack 1 with key `K`, then use 5 credits on
  pack 2 with key `K` → `duplicate: True`, pack 2 untouched.
- Expected: idempotency dedupes a retry of the *same* operation;
  a key reused for a different card/amount/booking is an error.
- Actual: lookup is by key alone across all cards/packs and both
  issue/redeem reasons; caller is told it was a duplicate.
- Where: `src/photodesk/services.py:2155` (`redeem_gift_card`),
  `src/photodesk/services.py:2276` (`use_pack_credit`), same pattern
  in `refund_pack_credit` at `:2321`.

## Major

### M1. Revived/rebooked bookings lose their unpaid final-payment schedule
- Repro: booked 35000 (deposit 10500 paid, final 24500 due).
  Cancel → inquiry → booked. Or: no-show → booked.
- Expected: reviving re-checks conflicts and the balance is
  scheduled again.
- Actual: payments are `[deposit paid 10500, final void 24500]`;
  balance shows 24500 owed but no due row exists (nothing will ever
  appear overdue). `_create_deposit_schedule` returns early if any
  non-void deposit/final/installment row exists — the paid deposit
  suppresses recreating the voided final.
- Where: `src/photodesk/services.py:907` (early return at 913–915),
  called from `set_booking_status` at `:1177`.

### M2. `payment_schedule` ignores add-ons/extra images, inflates deposit with travel, and counts tips as payment toward the price
- Repro: price 35000 + travel fee 5000, deposit 10500. Auto schedule
  is deposit 10500 / final 29500 (correct). Run
  `payment_schedule(replace_unpaid=True)` → deposit 12000 / final
  28000 (deposit percent re-derived from price, then applied to
  price+travel). Add a 10000 album add-on (balance total 50000) and
  re-run → schedule still totals 40000. Separately: pay only a 5000
  tip on a 35000 booking, re-run schedule → final shrinks to 19500.
- Expected: schedule reconciles to the booking total (price +
  travel + add-ons + extra images) minus money paid toward it;
  tips are not price payments.
- Actual: total is `price + travel` only, and "paid" is all paid
  non-refund kinds including tips/fees.
- Where: `src/photodesk/services.py:1875` (paid at 1895, total at
  1905).

### M3. Editing proof counts via `booking-edit` leaves extra-image charges stale; `proof_total=0` accepts any selection
- Repro: package includes 15 digitals; walk booking to proofing,
  `record_proof_selection(total=100, selected=20)` → extra 5,
  total 47500. `update_booking(proof_selected=15)` → `extra_images`
  stays 5 and total stays 47500. Then
  `update_booking(proof_total=0, proof_selected=50)` is accepted.
- Expected: extra-image charge follows the selection (README:
  selections beyond included digitals "are charged per extra image
  and added to the balance"); selected ≤ total always.
- Actual: the edit path validates counts but never recomputes
  `extra_images`, and the selected≤total check is skipped when
  total is 0 (also in `record_proof_selection`).
- Where: `src/photodesk/services.py:1004` (proof fields at 1047,
  check at ~1062), `src/photodesk/services.py:1410`.

### M4. Cancelled bookings are fully editable; booked bookings can be edited onto inactive space/package
- Repro: cancel a booking, then
  `update_booking(price_cents=99900, shoot_date="2027-02-01")` →
  succeeds, rewriting cancelled history (and any later revival
  inherits it). Edit a booked booking to a deactivated space or
  deactivated package → succeeds.
- Expected: cancelled is a terminal-ish state (only revival to
  inquiry is documented); inactive parties are rejected as they are
  at creation.
- Actual: only `archived` is read-only in `update_booking`;
  `_check_conflicts` checks photographer-active but not
  space/package/client-active.
- Where: `src/photodesk/services.py:1004`, `:689`.

### M5. Time off can be added over staff assignments and over shot bookings
- Repro: P2 assigned as second shooter Mon; `add_time_off(P2, Mon,
  Mon)` → succeeds. Lead's booking already `shot` on Mon;
  `add_time_off(lead, Mon, Mon)` → succeeds.
- Expected: time off "cannot be added over booked shoots".
- Actual: clash check only looks at bookings where the person is
  lead with status exactly `booked` — assignments and
  shot/culling/etc. statuses are ignored.
- Where: `src/photodesk/services.py:370` (query at 381).

### M6. Invoices accept wrong client/currency, double-count against the schedule, and voiding after a manual refund refunds twice
- Repro A: `create_invoice(client2, [...], booking_id=client1's
  booking, currency="EUR")` on a USD booking → created.
  Repro B: pay deposit+final (35000), create+pay a 35000 invoice
  for the same booking → balance −35000, net collected 70000.
  Repro C: pay invoice 10000, manually refund 10000 to the client,
  then void the invoice → a second 10000 refund row is inserted
  (refunds total 20000 against 10000 collected).
- Expected: invoice client/currency match its booking; marking paid
  records the payment once; void offsets only money still held.
- Actual: no client/currency cross-check; invoice payment is
  additional to schedule payments with no linkage guard; void
  offsets unconditionally.
- Where: `src/photodesk/services.py:2353` (`create_invoice`),
  `src/photodesk/services.py:2446` (`set_invoice_status`).

### M7. Refunds can be attributed to the wrong client; client-level refund cap mixes currencies
- Repro A: pay booking (client 1) in full;
  `add_refund(1000, booking_id=..., client_id=client2)` → refund
  recorded under client 2. Repro B: client paid 10000 EUR
  (client-level payment); `add_refund(10000, client_id=...)`
  records a 10000 **USD** refund, leaving EUR net +10000 and USD
  net −10000.
- Expected: refund client matches the booking; caps are per
  currency ("never summed across currencies").
- Actual: `client_id` is not checked against the booking, and
  `_paid_cents/_refunded_cents` sum across currencies for
  client-level refunds, which are then booked in settings currency.
- Where: `src/photodesk/services.py:2029`, `:978`/`:991`.

### M8. Payment/order/expense linkage validation is porous
- Repro: order in EUR on a USD booking → created; payment for that
  order with a different client and GBP currency → recorded paid.
  Expense in EUR linked to a USD booking → recorded.
  `add_payment(kind="gift-card", method="gift-card", status="paid")`
  with no gift card → recorded. Paid payment on a cancelled
  booking → recorded. Gift-card redemption of 99900 against a
  35000 booking → balance −64900. Deleting a booking add-on the
  client already paid for → balance −10000.
- Expected: one currency per booking and consistent client linkage
  (as enforced for booking payments); gift/pack kinds only via
  their ledgers; paid-for add-ons are history.
- Actual: only the booking-payment currency/client pair is checked;
  order/expense/invoice/gift paths and add-on deletion are not.
- Where: `src/photodesk/services.py:1829` (`add_payment`), `:1647`
  (`add_order`), `:2801` (`add_expense`), `:2149`, `:1463`
  (`delete_booking_addon`).

### M9. Waitlist and assignment lifecycles can be rewound via edit
- Repro: convert a waitlist entry (booking created), then
  `update_waitlist(status="waiting")` and convert again on another
  date → second booking from one entry. Cancel a booking (its
  assignment is cancelled), then
  `update_assignment(status="paid")` → succeeds and staff payroll
  reports 10000 paid for a cancelled shoot; a `completed`
  assignment likewise stays owed after cancellation.
- Expected: converted/cancelled are terminal for these records;
  payroll reflects work on live bookings.
- Actual: waitlist edit only forbids setting `converted` directly;
  assignment edit accepts any status (conflict check only for
  assigned/confirmed/completed, not paid), and cancellation only
  cancels assigned/confirmed assignments.
- Where: `src/photodesk/services.py:1598`, `:2717`, `:1246`.

### M10. Contract flags can be signed by the wrong client; un-signing minor consent does not re-arm the shoot gate
- Repro A: `add_contract(client2, kind="contract",
  booking_id=client1's booking, status="signed")` → booking's
  `contract_signed=1`. Repro B: minor client, sign contract +
  minor consent, then `sign_booking_flags(minor_consent=False)` →
  booking flag clears but `clients.guardian_consent` stays 1, and
  `set_booking_status("shot")` still passes the consent gate.
- Expected: a shoot "cannot be marked shot until the contract is
  signed (and guardian consent is in place for minors)" — by/for
  that booking's client, and revocation revokes.
- Actual: contract client is never checked against the booking
  client; minor-consent sync only ever sets `guardian_consent=1`,
  never clears it (delete has the same gap).
- Where: `src/photodesk/services.py:2490`, `:2512`
  (`_sync_contract_flags`), gate at `:1234`.

### M11. Backup/restore semantic validation accepts internally inconsistent money/state
- Repro (each: take a real backup, mutate one thing, restore into a
  fresh service — all accepted): gift-card balance 10000 with
  ledger summing to 0; pack `used_credits=5` with ledger showing 0
  used; booked booking with `photographer_id=null`; minor client
  with no guardian; an extra EUR refund payment of 999999 against a
  USD booking (refunds ≫ collected); invoice `payment_id` pointing
  at the booking's deposit payment; two identical overlapping
  booked bookings; `extra_images=100` with `proof_selected=0`;
  gift card status `redeemed` with balance 10000; invoice line VAT
  9999 on a 10000 line at 0 bps (totals adjusted to match);
  settings currency stored as lowercase `usd` (validation result
  is discarded, raw value restored); `schema_version: true`.
- Expected: restore "validates the whole payload semantically …
  cross-field consistency" before replacing live data.
- Actual: cross-field checks cover only deposit≤price, midnight,
  proof counts, shoot_date presence, work hours/days, time-off
  order, order-client, pack used≤total, gift balance≤initial, and
  invoice totals/duplicates. Ledger-vs-balance, currency/client
  linkage, refund caps, overlap, guardian, status/balance
  consistency, and settings normalization are unchecked.
- Where: `src/photodesk/io_csv.py:765` (`_validate_cross_field`),
  settings handling at `:745`–763, schema check at `:691`.

### M12. Conversion report double-counts no-shows; revenue reports drop collected money on cancelled bookings
- Repro A: one booking, mark no-show. `conversion()` →
  `converted=1, no_shows=1, conversion_rate=1.0, no_show_rate=0.5,
  denominators.decided=2` for a single booking.
  Repro B: pay deposit 10500 on a package booking, cancel it.
  `revenue_by_package()` and `revenue_by_photographer()` → `[]`
  (the collected 10500 vanishes from both reports).
- Expected: honest denominators; collected money reported.
- Actual: no-show is counted as both converted and decided-again;
  revenue rows are built from non-cancelled bookings and collected
  amounts are only joined onto those rows.
- Where: `src/photodesk/reports.py:249`, `:201`, `:225`.

### M13. Gear lifecycle: damaged gear can be checked out; damage fee on a never-checked-out item; fees are due but not in the booking balance
- Repro: reserve gear, set gear status `damaged`, `checkout_gear`
  → `checked-out`. Separately reserve gear and immediately
  `return_gear(condition="damaged")` without checkout → 50000 fee
  payment due, gear marked damaged; booking balance total still
  35000 (fee excluded), so balance and amount actually due disagree
  (same for the no-show fee: full-paid booking marked no-show gets
  a 17500 fee due while balance shows 0).
- Expected: lifecycle states gate checkout/return; amount due and
  balance agree.
- Actual: checkout checks only the link status; return accepts
  `reserved`; `booking_total_cents` excludes fee payments.
- Where: `src/photodesk/services.py:1502`, `:1515`, `:958`.

### M14. Travel fee/minutes are not recomputed when location type changes; lead pipeline is bypassable via client edit
- Repro A: settings 100/km, 10 free km. Studio booking with
  `travel_km=50` (fee 0, travel_min 0). Edit
  `location_type="outdoor"` → fee stays 0, travel_min stays 0,
  balance unchanged (editing `travel_km` afterwards does recompute).
  Repro B: `update_client(lead_status="client")` on a fresh lead →
  succeeds, skipping the guarded pipeline (service API only; the
  CLI `client-edit` does not expose the field).
- Expected: travel fees "are part of the booking total and
  schedule" for on-location work; lead pipeline is guarded.
- Actual: fee recompute triggers only on `travel_km` edits;
  `lead_status` is a plain editable field in `update_client`.
- Where: `src/photodesk/services.py:1004` (travel at ~1090),
  `:138` (allowed fields at 139–142).

### M15. Gift-card void strands balance and erases liability; pack credits usable/refundable in terminal states
- Repro: gift card 10000, redeem 4000, void → status `void`,
  balance 6000 stranded, summary gift-card liability drops to
  `{}` with no ledger entry or refund. Pack: use a credit on an
  `archived` booking → succeeds; refund a credit on a `void` pack
  → `used_credits` decrements but pack stays void (credit neither
  usable nor accounted).
- Expected: voiding settles or preserves the liability visibly;
  credits attach to live bookings.
- Actual: void only flips status; pack use checks only
  cancelled bookings; pack refund checks neither status nor
  booking.
- Where: `src/photodesk/services.py:2204`, `:2267`, `:2312`,
  liability query in `src/photodesk/reports.py:46`.

## Minor

### m1. CSV duplicate detection misses re-imported expenses with blank date; empty header column silently drops values
- Repro: existing expense lab/Film/1000 dated today (default).
  Import `lab,Film,10.00,USD,` (blank date) with
  `skip_duplicates=True` → imported again, no warning (key uses the
  blank date, stored row has today's). Import
  `name,,email` / `Emma,SECRET,emma@example.com` → imported,
  `SECRET` silently discarded instead of an extra-values error.
- Where: `src/photodesk/io_csv.py:412` (`key_of` at 429), `:75`
  (empty-header skip at 99–100).

### m2. CSV import crashes with an uncaught ValueError on very long money digits
- Repro: import expenses with amount = 5000-digit number →
  `ValueError: Exceeds the limit (4300 digits)…` propagates out of
  `import_expenses` (CLI prints it as a generic IO error; the
  per-row error report is lost, and earlier good rows in the same
  file are already committed).
- Where: `src/photodesk/domain.py:359` (`int(whole)` at 390–392);
  `_run_import` catches only `PhotoError`
  (`src/photodesk/io_csv.py:142`).

### m3. CSV export/import is lossy in ways that change state
- Repro: deactivate a client, export clients, import into a fresh
  DB → client is active again (no `active` column). Export a
  `shot` booking → CSV contains `status=shot`, which import then
  rejects row-by-row (only inquiry/booked importable), so a
  bookings export cannot be re-imported once shoots progress.
  Deposit/buffer/travel-minutes/included-digitals are likewise not
  exported.
- Where: `src/photodesk/io_csv.py:167`, `:316`, `:345`.

### m4. Dashboard Host validation accepts malformed local hosts; non-GET/POST methods return bare 501
- Repro: `Host: localhost:evil`, `Host: [::1]evil`, and
  `Host: 127.0.0.1:8769@evil.com` all return 200; `Host:
  localhost.` returns 403. `PUT`/`HEAD` return BaseHTTPRequestHandler's
  default 501 (no security headers, no Host check — but also no
  data). Escaping and the evil-domain 403 work correctly; this is
  robustness, not a demonstrated rebinding bypass, since a browser
  will not send those Host values for an attacker origin.
- Where: `src/photodesk/web.py:215`, handler at `:228`.

### m5. Summary "outstanding" includes no-show/cancelled-booking due rows that overdue excludes
- Repro: mark a booking no-show (fee 17500 due today). Summary
  `outstanding_cents=17500` while `overdue_payments=0` and the
  reports module docstring says cancelled/no-show never count as
  due. The fee is arguably legitimately due; the inconsistency is
  between the two figures and the stated rule.
- Where: `src/photodesk/reports.py:46` (outstanding at 54–58).

### m6. Utilization ignores time off
- Repro: photographer on time off for the whole queried week →
  `working_minutes=5040, utilization_rate=0.0` instead of a null
  rate / reduced denominator.
- Where: `src/photodesk/reports.py:306`.

### m7. Order cancellation leaves paid money with no refund-due signal
- Repro: order 10000 paid, cancel order → status cancelled, net
  collected still 10000, no refund-due figure anywhere (unlike
  booking cancellation). Manual refund is possible but nothing
  surfaces that it is owed.
- Where: `src/photodesk/services.py:1733`.

## What is genuinely good

- 333 real tests, all passing; 127 real CLI commands; claims in
  README/REPORT match the code on counts, tiers, escaping, and
  localhost binding.
- Integer-cent money, exact installment splits, per-line VAT,
  BOM/duplicate-header/extra-value CSV handling, scratch-DB restore
  with FK checking, and fail-closed validation are all present and
  mostly work.
- The defects above are concentrated in cross-entity consistency
  (staff vs lead, invoice vs schedule, gift sale vs redemption,
  ledger vs balance, edit paths vs create paths) — fixable without
  redesign, but they must be fixed before charging for this.

## Recommendation

Do not publish at $49 yet. Fix C1–C7 first (refund policy snapshot
at cancellation, persistent invoice counter + restore rollback
warning, single-counting gift/invoice money, entity-currency CLI
parsing, staff conflict checks incl. inquiry→booked, adjacent-day
conflict windows, scoped idempotency), then M1–M15, and add
regression tests for each repro above — the current suite passes
while every one of these defects exists, so coverage of
cross-entity paths is the real gap.
