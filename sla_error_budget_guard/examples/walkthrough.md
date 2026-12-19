# Walkthrough

Both examples are checked with default policy, with `--now` pinned to
the snapshot time (2026-01-15T12:00:00Z) so the export is fresh.
Numbers below are the tool's actual output, not hand-waved arithmetic.

## Healthy: `slo-healthy.json` — PASS, exit 0

`checkout-api` is a critical service with a 99.9% SLO over a 30-day
window, 15 days elapsed. It observed 2,000,000 events with 800 bad
(0.04% error rate) and forecasts 133,333 events/day, so expected window
traffic is 2,000,000 + 133,333 x 15 = 3,999,995 events. The window
budget is 0.1% of that: 3,999.995 allowed bad events. Consumed is
800 / 3,999.995 = 20.0%, remaining 80.0% (3,199.995 bad events of
headroom), overall burn 0.4x, Wilson upper-bound burn 0.4287x. At the
current rate the budget would last 60 days — twice the window — and
projected consumption at window end is 40%. All four burn-window pairs
are reported and calm (0.0x to 0.54x), data is 30 minutes old, and the
planned medium-risk release is **allowed**. Verdict: PASS, no findings.

What-if: five future days at a 0.5% error rate adds 666,665 events and
3,333 bad events. Consumption jumps to about 103% of the window budget,
the verdict becomes FAIL, and the same release is **blocked** for an
exhausted budget:

```bash
python3 scripts/sla_guard.py simulate --now 2026-01-15T12:00:00Z \
  examples/slo-healthy.json checkout-api \
  --future-days 5 --future-error-rate-percent 0.5
```

## At risk: `slo-at-risk.json` — FAIL, exit 3

Three services, three different failure modes, both planned releases
blocked (2 blocked of 2 planned; 0 pass of 3 checked):

- **payments-api** (critical, 99.9%): 2,500 bad events against a window
  budget of 1,500 allowed (expected traffic 1,000,000 + 50,000 x 10 =
  1,500,000; 0.1% of that is 1,500). Consumed 166.7% — budget
  **exhausted**. The 1h window burns at 20x and the 5m window at 25x,
  both above 14.4x, so `page-fast-burn` fires. The high-risk release is
  blocked for both reasons; no override can waive either. It also warns
  that the other three alert pairs are not reported — coverage is blind
  there.
- **search-api** (standard, 99.5%): 2,850 bad against 3,000 allowed
  (expected 500,000 + 20,000 x 5 = 600,000; 0.5% is 3,000). Consumed
  95%, remaining 5% — inside the 10% **freeze zone**, so the medium-risk
  release is blocked. Burn is 1.14x and the budget exhausts in about
  1.3 days, well before the 5 days left in the window. Even a valid
  freeze override cannot ship from here: projected exhaustion and the
  missing burn-window coverage are not waivable. Fix the burn and the
  exporter first.
- **docs-site** (internal, 99.0%): zero bad events — and still FAIL.
  Only 200 events observed, below the 1,000 minimum, so the verdict is
  `insufficient-data`. A quiet service is not a healthy service.

## Reading the exit code in CI

`0` ship, `2` ship with warnings on the record, `3` freeze, `1` the
export itself is broken — fix the exporter, do not treat it as a pass.
