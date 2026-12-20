# Payment Reconciliation Guard

Offline, read-only, stdlib-only Python gate for month-end close and payout
release. Feed it a normalized JSON export of orders, payments, refunds,
chargebacks, processor fees and payouts (schema in `docs/protocol.md`) and
it fails the close on deterministic integer-cent math, not sampling:

- order tie-out: under/over capture, stale authorizations, partial captures,
  duplicate captures, idempotency conflicts, duplicate processor txn ids
- refunds: succeeded+pending reserved never exceed captured; double-dip review
- chargebacks: refunds + open/lost disputes never exceed captured (one
  precise recovery definition), evidence deadlines, representment
- fees recomputed from a per-currency schedule (bps + fixed, half-up
  rounding, refund fee return full/none/proportional), variance, missing
  fees, fees on failed payments
- payouts: net = lines + carryforward to the cent, line mirroring,
  double-counted lines, only paid payouts settle (failed/pending do not),
  captures missing from paid payouts past settlement lag, evidenced
  adjustments/carryforward only (aggregate unevidenced magnitude per
  payout escalates to FAIL beyond gross lines; splitting cannot evade
  it), negative-payout carryforward, bank deposit tie-out; gate policy
  via `--policy` (embedded is exporter-controlled, `policy_source` is
  reported — when pinning, also pin `"waivers": []` and
  `allow_partial_captures` explicitly, since omitted fields merge in
  from the embedded policy)
- strict schema, currency consistency (never mixed/converted), timelines,
  stale/future/empty exports, policy hard floors, audited expiring waivers
  (integrity findings unwaivable, waived never clean PASS), structurally
  masked reports, canonical CI fingerprint, honest n/N metrics, money at
  risk per currency, remediation plan ordered by money at risk

## Quick start

```bash
python3 scripts/payment_reconciliation_guard.py template > export.json
python3 scripts/payment_reconciliation_guard.py check export.json        # exit 0 PASS
python3 scripts/payment_reconciliation_guard.py check examples/failing.json \
    --as-of 2026-12-20T12:00:00Z --format md                            # exit 1 FAIL
python3 scripts/payment_reconciliation_guard.py summary export.json
python3 scripts/payment_reconciliation_guard.py plan export.json
python3 scripts/payment_reconciliation_guard.py explain fee-variance
```

Exit codes: `0` PASS · `1` FAIL / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS ·
`2` input/usage error (hostile JSON included, never a traceback).

## Layout

- `SKILL.md` — agent-facing instructions and the hard gate
- `docs/protocol.md` — export schema, math, rules, policy, waivers
- `scripts/payment_reconciliation_guard.py` — the whole tool, one file, stdlib only
- `examples/` — healthy + failing exports and a walkthrough
- `templates/` — export/policy templates and a CI workflow
- `tests/` — 248 tests: `python3 -m unittest discover -s tests`
  (also pytest-compatible)

No network, no API keys, no processor/bank connection, no writes. MIT licensed.
