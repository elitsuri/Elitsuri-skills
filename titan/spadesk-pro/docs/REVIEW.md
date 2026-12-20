# SpaDesk Pro — Independent Adversarial Review

Reviewer: independent (did not build the product). Read-only review;
probe scripts were run from `/tmp` only, no product code was edited.
Date of review: 2026-12-20. Target: $49 commercial release.

## Score: 7.5 / 10 — do not ship until Critical + first Majors are fixed

A genuinely strong Desk-line product: real safety rules, ledgered
credits/gift cards, `BEGIN IMMEDIATE` everywhere, honest docs, and a
large green test suite. But I found one money-creation bug in
cancellation settlement, one safety hole (partner allergens), and a
restore path whose "domain validation" is much thinner than claimed.
Those are exactly the failures a paying spa would hit in month one.

## Test suite (run by reviewer)

```
$ cd ~/workspace/software-upload/spadesk-pro && python3 -m unittest discover -s tests
Ran 328 tests in 19.294s
OK
```

Matches README/REPORT claim of 328 tests (REPORT's 2.532s is just a
faster machine).

## Critical

### C1. Cancellation settlement with 2+ gift cards creates money
`src/spadesk/services.py:1841-1895` (`_settle_cancelled_invoice`),
`services.py:930` (`_restore_gift_card` has no cap vs `initial_cents`)

Gift refunds are allocated to cards in sorted order, but the retained
fee is attributed to the *first* card (`card_id = next(iter(sorted(
paid_gift)))`, line 1887) regardless of which card economically funded
it. The first card can therefore be both refunded in full *and*
credited with paying the fee, and a later refund of the fee invoice
restores it a second time — above its initial value.

Reproduction (probe, clock 2026-02-02 09:00, tax 0,
`late_cancel_fee_cents=5000`):
1. Book a 10000-cent appointment starting today 12:00 (late-cancel zone).
2. Issue gift cards A=10000, B=10000. Pay invoice 5000 from A, 5000 from B.
3. Cancel (client, late). Result: refund 5000 — all to A (A back to
   10000, B stays 5000); fee invoice 5000 recorded as paid by card A.
4. `refund_invoice(fee_invoice, method="gift_card", gift_card_code="A")`
   succeeds: **A balance = 15000 on a 10000 card.** 5000 cents created;
   B silently funded a fee it was never credited for.

Fix: allocate retained gift money per-card consistently (e.g. retain
from cards in the same order you refund, or record a payment row per
card for the exact retained slice of that card), and cap
`_restore_gift_card` at `initial_cents` as defense in depth. Add a
two-card settlement test — the suite only covers one card.

### C2. Couples add-on allergens are checked only for the primary client
`src/spadesk/services.py:1675-1681` (allergen clash uses
`client["allergies"]`); partner is loaded and safety-checked later
(~line 1700) but never against add-ons.

Reproduction: partner client with `allergies=["lavender"]`, couples
service + add-on with `allergen_tags=["lavender"]`, two therapists,
couples room → **booking succeeds** (appointment id returned). The
primary-client equivalent is correctly refused.

Fix: run the allergen check for both clients (load partner before the
add-on loop). This is a safety feature the README advertises
("add-ons containing a client's allergens are refused") — for couples
it currently protects only one of the two people in the room.

## Major

### M1. JSON restore / CSV import "domain validation" is far thinner than claimed
`src/spadesk/io_csv.py:160-191` (`_validate_domain_rows`),
`io_csv.py:126` (`_coerce_row`)

README promises "shape, foreign-key and domain validation". FK and
shape mostly hold, but the domain check is ~10 SQL probes. All of the
following tampered backups **restored successfully** in my probes:
- payment inflated to 999999 on a 10000 invoice (paid ≫ total);
- extra credit-ledger grant of +1,000,000 → `usable_credits=1000005`;
- `settings.tax_rate_bps="abc"` → next invoice creation crashes with
  raw `ValueError`; unknown setting key + `consent_required=999` accepted;
- invoice `status="bogus"`, package `status="bogus"`, service
  `price_cents=-5000`, therapist `availability="not json"`,
  client `health_flags='["bogus_flag"]'`;
- duplicated appointment row overlapping itself (double-booked room/
  therapist/client restored as-is);
- invoice lines whose sum ≠ invoice net; cancelled gift card carrying
  a 10000 balance with no ledger (exempted by the `status!='cancelled'`
  clause); payments left on a void invoice.
And a row that is a JSON list instead of an object crashes with
`AttributeError: 'list' object has no attribute 'keys'` (uncaught,
traceback via CLI) instead of `ValidationError`.

Threat model is mostly self-inflicted (operator's own backup), which
is why this is Major not Critical — but a corrupted/hand-edited backup
silently producing negative prices, million-credit packages and a
crashing tax setting is not "domain validation". Fix: validate enums
for every status column, non-negative money/price/stock, settings
keys+ranges, JSON columns parse + token membership, ledger balance ≤
credits_total (+adjust allowance), payments net ≤ invoice total,
invoice lines sum = net, gift balance = ledger for *all* statuses,
and guard `_coerce_row` with `isinstance(raw, dict)`.

### M2. A cancelled gift card makes its appointment uncancellable
`src/spadesk/services.py:930-935`, settlement at 1813+

Reproduction: book, pay in full with gift card G, `cancel_gift_card(G)`,
then `cancel_appointment(reason="spa")` →
`ConflictError: Cannot restore money to a cancelled gift card`, and
the appointment stays `booked` forever (no-show settlement hits the
same wall; check-in/complete is the only exit). Fix: settlement should
fall back to cash refund (or a recorded payable) when the card is
cancelled, rather than rolling back the whole cancellation.

### M3. Refund to an expired gift card strands invisible money
`src/spadesk/services.py:930-945`; `reports.py` gift liability counts
`status='active'` only; `sweep_expired` only expires `active` cards.

Reproduction: pay with a card expiring 2026-02-05, spa-cancel on
2026-02-06 → card `status=expired, balance=10000`, liability report
shows **0**, sweep does nothing. The 10000 exists in the ledger but is
unspendable and invisible. Fix: either extend/revive the card on
refund, refund cash, or at minimum include expired-with-balance in
liability and sweep it to a ledgered expire entry.

### M4. No safety re-check at check-in; completion before the treatment starts
`src/spadesk/services.py:1772` (`check_in`), `1797`
(`complete_appointment`)

Reproduction: book a heat treatment for a healthy client, then
`update_client(pregnant=True, health_flags=["hypertension"])`;
check-in succeeds and `complete_appointment` succeeds *30 minutes
before the start time*, producing a completed (payroll-bearing)
treatment. Same gap for consent expiring after booking, therapist
certification lapsing / therapist leaving, room/service deactivation.
Fix: re-run `_check_client_bookable` (and therapist cert/status) at
check-in; refuse completion before `starts_at` (or before
`ends_at` minus a grace).

### M5. Credits refunded into a cancelled/expired package are trapped and reports disagree
`src/spadesk/services.py:1440` (`cancel_package`), `1899`
(`_release_credits`); `reports.py` summary vs package liability

Reproduction: buy 5-pack, book with 1 credit (balance 4),
`cancel_package` (balance 0, appointment still validly credit-paid),
spa-cancel the appointment → `credits_refunded=1`, package balance 1
with status `cancelled`, usable 0, summary
`package_credits_outstanding=1`, package-liability report `0`. The
client paid for that credit and can never use it; two reports
disagree about whether it exists. Same shape via sweep-expired
packages. Fix: block `cancel_package` while future appointments hold
reserved credits (or settle them), and on credit refund to a
cancelled/expired package either reactivate-with-expiry-extension or
convert to a money refund; make summary and liability use one
definition.

### M6. Buying an already-expired package takes the money
`src/spadesk/services.py:1220` (`purchase_package`)

`purchase_package(..., starts_on="2025-01-01", pay_method="cash")`
for a 30-day plan in Feb 2026 → package `status=active`,
`expires_on=2025-01-30`, invoice paid 50000, usable credits 0. Fix:
refuse `starts_on` so far in the past that `expires_on < today`
(or refuse past starts entirely), and set initial status via
`_refresh_package_status`.

### M7. Payroll is retroactively rewritten by rate changes
`src/spadesk/reports.py:357` (`payroll`) reads current
`per_treatment_fee_cents`/`revenue_share_bps`; nothing snapshots rates
at booking/completion.

Reproduction: complete a couples treatment; payroll total 18000.
`update_therapist(fee=99999, share_bps=10000)`; same period now
reports **113499**. A spa that raises rates in March silently restates
February payroll. Fix: snapshot fee/share bps onto the appointment at
completion (schema v2) or into a payroll ledger.

### M8. Waitlist couples promotion only ever tries one second therapist
`src/spadesk/services.py:2126` (`therapist2_id = others[0]`)

Reproduction: couples waitlist entry; first other active therapist
has no availability, a third therapist is fully eligible →
`promote_waitlist` returns `None`, entry keeps waiting. It retries
therapist/room candidates but never therapist2 candidates. Also,
waitlist has no partner-client field, so a promoted couples booking
is created for a single client. Fix: loop therapist2 candidates like
the other dimensions; document or support partner on waitlist.

### M9. Certification check is substring matching; future-issued certs count
`src/spadesk/services.py:1540-1575` (`required.lower() in c["name"].lower()`,
no `issued_on` check)

Reproduction: therapist cert named **"NOT prenatal - revoked"**,
issued 2027-01-01, expires 2028 → prenatal booking for a pregnant
client succeeds in Feb 2026. Fix: exact (case-insensitive) name match
or a cert-type field, and require `issued_on <= appointment date`.

### M10. Sauna/hammam room type does not imply heat safety
`src/spadesk/domain.py` `contraindications()` keys off `is_heat` only.

Reproduction: service `room_type="sauna"`, `is_heat=False` (easy
catalog mistake) → pregnant client books successfully. The
heat/deep-pressure built-in lists are good defense-in-depth; extend
it: `room_type in ("sauna","hammam")` should imply heat
contraindications, or `add_service` should refuse sauna/hammam
without `is_heat`.

### M11. Settlement uses today's tax rate and resurrects written-off invoices
`src/spadesk/services.py:1813+` (`rate = _setting_int(...tax_rate_bps)`)

Reproduction A: book+pay at 17% VAT (gross 11700), set tax to 0,
late-cancel with 10000 fee → refund 1700, fee invoice 10000 — the
retained/refunded split is computed at a rate the client never paid.
Use the original invoice's `tax_rate_bps`. Reproduction B: pay 4000,
`write_off_invoice`, late-cancel → original invoice flips
`written_off → void`, fee invoice created with 4000 "retained" —
write-off accounting is silently undone. Refuse or explicitly handle
settlement when the appointment invoice is void/written_off.

### M12. Dashboard "Upcoming appointments" shows the oldest past bookings
`src/spadesk/web.py:62-63` (first 25 `booked`/`checked_in` from a
`starts_at ASC` list, no `starts_at >= now` filter)

Reproduction: 26 past still-`booked` appointments + 1 future
("FutureZed"); dashboard rendered after the 26 → shows Past0…,
**FutureZed absent**. Any spa that doesn't mark no-shows loses its
dashboard within a month. Fix: filter `starts_at >= now` (keep a
small lookback for today's earlier appointments if desired).

### M13. CLI crashes with tracebacks on ordinary bad input
`src/spadesk/cli.py:256-263` (`--now` parse and `SpaService`
construction are outside the `try`), `services.py:740`
(`create_invoice` doesn't type-check `lines`)

Verified: `launcher.py --now bogus init` → traceback, rc 1;
corrupt DB file → `sqlite3.DatabaseError` traceback;
`create-invoice --lines 123` → `TypeError` traceback (API:
`lines=123` TypeError, `lines={...}` ValueError, neither is a
`SpaError`). Fix: move clock/DB setup inside the error handler,
validate `lines` is a list of dicts/triples, catch `sqlite3.Error`
with a friendly message.

## Minor

- **Exact-midnight end refused**: 23:00–24:00 with availability to
  24:00 → "would run past midnight" (`services.py` `_book`
  `end.date() != start.date()`), while `domain.availability_covers`
  explicitly allows ending at 00:00. README says "cannot cross
  midnight" — ending *at* midnight shouldn't count.
- **Refund method need not match payment method** (non-gift):
  pay by card, refund as cash succeeds (`refund_invoice` pools all
  non-gift payments). Accounting labels will lie; cap per method or
  document as deliberate.
- **Revenue includes written-off and fully-refunded invoices** in
  net/gross (`reports.py:80`, only `void` excluded): after a full
  refund, net revenue still counts the sale (refunds shown
  separately; collected is correct). Documented in README, but a
  "revenue" headline that never decreases on refunds will mislead.
- **Couples payroll odd cent**: price 10001 split `//2` = 5000+5000,
  1 cent unallocated (`reports.py` payroll). Give the remainder to
  therapist 1.
- **CSV round-trip is lossy for quote-prefixed text**: client named
  `'=2+2` exports as `'=2+2` and imports back as `=2+2`
  (`io_csv.py:88-99`). Also a stored value with leading whitespace
  before `=` (only reachable via import/restore, since `require_text`
  strips) is exported un-neutralized.
- **Demo seed is idempotent only same-day**: re-seed next day creates
  4 fresh appointments (37 skipped → 33 skipped, appointments 4→8),
  because appointment identity is client+start and start is relative
  to `now`. README says "seed-demo" without the same-day caveat.
- **Intro packs have no intro rule**: "Intro 3-Pack" can be bought
  repeatedly (3× → 9 usable credits). No rule is documented, so this
  is a product gap, not a bug — but the demo data implies one.
- **Waitlist accepts hopeless entries**: left/paused clients and
  expired-consent clients can join (only contraindication/prenatal
  checked at add); they are skipped at promotion forever.
- **Check-in allowed during cleanup buffer** (until `buffer_end_at`),
  and freeze/unfreeze counts whole calendar dates (freeze 23:00,
  unfreeze next day 01:00 = 1 frozen day).
- **Web**: `HEAD`/`OPTIONS` return 501 not 405; `--host 0.0.0.0` is
  accepted with no warning and `/api/appointments` exposes notes —
  README says "localhost only", the CLI should at least warn.
  500 responses echo `str(exc)`.
- **CLI/API asymmetry**: API has `update_product`, addon/plan
  active toggles, client name/notes update; CLI lacks several.
  66 subcommands verified, so "60+" is accurate.
- **Packaging**: `build-exe.bat` doesn't bundle
  `examples/demo-data.json`, so `seed-demo` in the EXE will fail to
  find it; `install.bat`/`run.bat`/`launcher.py`/`pyproject.toml`
  otherwise look correct (offline, venv-local, Python ≥3.11 check).

## Verified correct (probed, not just read)

- **Money**: integer cents throughout, no floats; VAT round-half-up
  exact (incl. half-cent cases in suite); partial payments;
  overpayment refused; cash refund capped at cash paid; gift-card
  payment capped at balance; gift issuance creates no invoice/revenue
  (liability only); credit-paid appointment invoices add-ons only;
  single-card cancellation settlement refunds gift money to the card
  and re-invoices the fee without double-counting collected revenue;
  arrears buckets and void/write-off state machine behave.
- **Scheduling/safety**: therapist/room/client conflicts including
  cleanup buffer (11:05 refused, exact buffer-end 11:15 allowed);
  couples same-therapist-twice refused; couples atomicity (suite);
  room-type enforcement; heat contraindications (hypertension etc.)
  and deep-pressure list enforced even if catalog omits them;
  prenatal requires pregnant client + cert; consent expiry blocks;
  availability windows incl. split windows; booking horizon/past
  refused; waitlist promotion skips ineligible entries in order
  (except M8).
- **Credits**: ledger invariants, never negative (adjust/consume
  capped), earliest-expiring-first, reserve-at-booking, late/no-show
  forfeit vs free/spa/excused refund, freeze allowance cap and
  expiry extension cap, double-spend refused sequentially **and**
  under a two-connection race I ran myself (exactly one winner,
  balance 0, one appointment).
- **Concurrency**: every mutation + its validation reads inside
  `BEGIN IMMEDIATE` (`store.py` transaction + service layer);
  savepoint rollback for waitlist attempts; WAL + busy_timeout +
  thread lock for the dashboard.
- **IO/security**: CSV formula neutralization for `= + - @ \t \r`
  prefixes; all-or-nothing CSV import with deferred FKs; JSON
  restore rejects wrong app/schema/unknown/missing tables, duplicate
  PKs and FK violations atomically; dashboard HTML-escapes all
  dynamic values, binds 127.0.0.1 by default, POST/PUT/DELETE/PATCH
  → 405, `nosniff`; SQL is parameterized (f-strings only over
  internal table/column constants); no path handling surprises in
  export/import/backup.
- **Validation**: bool-as-int and string-as-int rejected for money;
  negative/zero/huge (`>10^15`) rejected with `ValidationError`;
  dates/datetimes strict ISO with real-calendar checks; naive-only
  datetimes; health-flag/specialty/token whitelists; settings ranges.
- **Docs/packaging**: README policies (reserve-at-booking, liability,
  buffer past closing, one-appointment-per-room, CSV ids) match
  behavior; demo seed idempotent on same-day re-run (37 skipped,
  0 created); LICENSE, pyproject (stdlib-only, ≥3.11), install/run
  batch files coherent.

## Bottom line

Fix C1 (money creation), C2 (partner allergen), M1–M3 (restore
validation, gift-card settlement traps) and M12 (dashboard) and this
is a solid $49 product. M4–M11 are the difference between "works in
the demo" and "survives a real spa's first quarter".
