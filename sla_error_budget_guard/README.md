# SLA / SLO Error Budget Guard

Stop releases from spending an error budget that is already gone.

An error budget only works if someone enforces it. This skill turns the
policy your team already agreed on — SLO target, freeze line, burn-rate
alerts — into a gate that runs in CI before a release and in cron every
day, from one JSON export of event counts. Offline, read-only, standard
library only, no API keys, no network.

## What it checks

- **Budget consumption over the full window** — allowed bad events are
  the allowed error rate times expected window traffic (observed plus
  forecast), so burn above 1x and budget remaining can coexist early in
  a window, and the exhaustion projection means something.
- **Multi-window burn alerts** — Google SRE pattern: 14.4x (1h+5m) and
  6x (6h+30m) page; 3x (1d+2h) and 1x (3d+6h) ticket. Both windows
  must burn; a missing pair warns instead of silently clearing.
- **Release freeze gate** — exhausted budget, freeze zone, page alert,
  insufficient data, stale critical data, and high-risk releases in the
  warning zone block shipping. Audited overrides waive the freeze zone
  only, never an exhausted budget or a firing page.
- **Honest small samples** — below the minimum event count the verdict
  is FAIL, not a quiet pass; the Wilson upper bound on the error rate
  is always reported.
- **Capped, approved exclusions** — bad events excluded for a
  third-party outage need a reason and a non-owner approver, capped at
  20% by default, with raw counts still shown.
- **Visible policy weakening** — any loosening of any policy knob warns,
  and a config fingerprint (policy + SLO targets, not traffic) can be
  pinned in CI.
- **No evasion by omission** — missing burn windows, near-empty alert
  windows, missing freshness timestamps, inflated forecasts, and stale
  export replays all block a planned release instead of passing quietly.

## Quick start

```bash
python3 scripts/sla_guard.py template > slo.json   # fill in counts AND set as_of/data_updated_at to now
python3 scripts/sla_guard.py check slo.json        # exit 0 pass, 2 warnings, 3 fail, 1 bad input
python3 scripts/sla_guard.py explain slo.json checkout-api
python3 scripts/sla_guard.py simulate slo.json checkout-api --future-days 5 --future-error-rate-percent 0.5
python3 scripts/sla_guard.py report slo.json       # Markdown with denominators
python3 scripts/sla_guard.py fingerprint slo.json  # pin this in CI
```

Try the bundled examples:

```bash
python3 scripts/sla_guard.py check --now 2026-01-15T12:00:00Z examples/slo-healthy.json   # PASS, release allowed
python3 scripts/sla_guard.py check --now 2026-01-15T12:00:00Z examples/slo-at-risk.json   # FAIL, both releases blocked
# --now pins the clock to the snapshot; without it, the January export is
# correctly rejected as a stale export when replayed months later.
```

## Tests

```bash
python3 -m unittest discover -s tests
```

80 tests cover budget math, alert pairs, the release matrix, overrides,
exclusions, input validation, simulation, fingerprinting, and CLI exit
codes.

## Limits

The guard checks arithmetic and policy against the counts you export.
It does not verify monitoring truthfulness, define bad events, page
anyone, or negotiate SLA contracts. Owner fields are team aliases;
email-shaped owners are rejected so reports carry no personal data.
