---
name: sla-error-budget-guard
description: Stop releases from spending an error budget that is already gone — compute SLO error-budget consumption over the full window, multi-window burn-rate page/ticket alerts, exhaustion projections, statistical confidence, capped bad-event exclusions, and a release freeze gate with audited overrides. Offline, read-only, no API keys, no network.
version: 1.0.0
---

# SLA / SLO Error Budget Guard

Use this skill for any team running services against an SLO who needs an
honest answer to three questions: how much error budget is left, is it
burning fast enough to page, and may this release ship. Dashboards show
graphs; they rarely enforce the policy the team agreed on. This skill
keeps one JSON export per check and enforces that policy **before** the
release, in CI or cron. It never connects to a monitoring system, never
pages anyone, and never writes a file.

## The hard gate: what is never done

- **No release on anything but a checked budget.** `check` exit `0` is
  PASS, `2` is PASS_WITH_WARNINGS, `3` is FAIL (breaking findings),
  `1` means the gate itself failed — malformed input, unknown keys,
  duplicate services, inconsistent window counts, secret-like keys —
  fail closed.
- **The budget covers the whole window.** Allowed bad events are the
  allowed error rate times expected window traffic (observed plus
  forecast for the remaining days), not just traffic seen so far. That
  is what lets a burn rate above 1x coexist with budget still remaining
  early in a window — and what makes the exhaustion projection real.
- **A quiet service is not a healthy service.** Below
  `min_events_for_verdict` observed events (default 1000) the verdict is
  FAIL with `insufficient-data`, even at zero bad events. The Wilson
  upper bound on the error rate is always reported; when the point burn
  is under 1x but the upper bound is over, that is a
  `statistically-unclear` warning, not a silent pass.
- **Alerts need both windows, with real traffic.** Page/ticket rules
  follow the Google SRE multi-window pattern (14.4x over 1h+5m and 6x
  over 6h+30m page; 3x over 1d+2h and 1x over 3d+6h ticket). One hot
  window alone never pages; a pair whose window is missing or below
  `min_window_events` (default 100) is blind and warns instead of
  pretending the alert cleared. Nested windows must nest: a shorter
  trailing window reporting more events than a longer one is an
  inconsistent export and fails closed — including good-event counts,
  so a window cannot hide bad events outside itself. Window traffic
  must also be plausible against the observed daily rate
  (`window-traffic-implausible`): day-scale windows warn outside
  0.5x-2x of expected traffic and break outside 0.1x-10x; hour-scale
  windows warn outside 0.25x-4x; minute-scale windows get a wide
  diurnal band. This also catches understating `elapsed_days` to
  inflate a derived forecast. A reported window burning past its alert
  threshold whose pair cannot confirm or clear it blocks a planned
  release at any tier — including a sub-minimum window that is
  unambiguous evidence (at least 10 bad events with a Wilson
  lower-bound burn past the threshold: 99 bad of 99 is an outage,
  1 of 1 is not evidence). Omitting data cannot evade the
  gate: a planned release needs verifiable freshness at every tier,
  complete alert pairs on critical services, complete page pairs on
  standard services, and at least one complete pair on internal ones.
- **Exclusions are capped and approved.** Bad events may be excluded
  (for example a third-party outage) only with a reason and an approver
  who is not the service owner, up to
  `max_exclusion_percent_of_bad` (default 20%). Raw and effective counts
  are both reported; over-cap exclusions are breaking.
- **Overrides waive the freeze zone, never reality.** A freeze override
  (approver different from the owner, reason, expiry within
  `override_max_days`) can let a release ship from the freeze or
  high-risk warning zone. It can never waive an exhausted budget, a
  firing page alert, insufficient data, stale critical data, or a
  ticket alert on a high-risk release. An unused override warns so it
  cannot be reused silently.
- **Weakening policy is visible.** Any loosening of any policy knob
  versus the shipped defaults — sample minimum, freeze/warning lines,
  burn thresholds, exclusion cap, data age, confidence bound, override
  lifetime, window-traffic minimum — surfaces as a `policy-weakened`
  warning. There is no invisible band just under a threshold. The
  config fingerprint covers policy plus every SLO target, window, tier,
  and owner, so CI pinning detects silent weakening.
- **Forecasts cannot inflate the budget.** A forecast more than 3x the
  observed daily rate is a breaking `forecast-inflated` finding that
  blocks releases, checked from the first elapsed hour, not after a
  day. Under 0.2x warns. And when the current error rate projects
  exhaustion before the window ends, that is breaking and blocks the
  release whatever the remaining percentage says.
- **Old exports cannot replay as fresh.** The CLI compares `as_of`
  against the wall clock (or `--now` for deliberate snapshot replay);
  an export older than the freshness limit is a breaking
  `stale-export` and blocks planned releases in the decision fields
  too, not just the exit code. Data age and override expiry are also
  measured against the wall clock when known, so freshness windows
  cannot stack. `--allow-stale-export` skips the check explicitly.
  CLI usage errors exit 1, never 2, so a typo'd flag in CI cannot
  masquerade as PASS_WITH_WARNINGS.

## The flow

```text
export counts from monitoring (total/bad per service + burn windows)
  -> check     in CI before release and in cron daily; FAIL freezes releases
  -> explain   show the math for one service before defending a freeze
  -> simulate  what-if: added bad events, or future days at an error rate
  -> report    Markdown report with denominators for the team channel
  -> ship      a human ships only releases the gate allowed
```

## Commands

All commands are read-only and offline. Input is a JSON file path, or
`-` for stdin (5 MB cap).

```bash
python3 scripts/sla_guard.py check slo.json            # exit 0/2/3, 1 = bad input
python3 scripts/sla_guard.py check --json slo.json     # machine-readable result
python3 scripts/sla_guard.py report slo.json           # Markdown, exit mirrors check
python3 scripts/sla_guard.py explain slo.json checkout-api
python3 scripts/sla_guard.py simulate slo.json checkout-api --add-total 100000 --add-bad 5000
python3 scripts/sla_guard.py simulate slo.json checkout-api --future-days 5 --future-error-rate-percent 0.5
python3 scripts/sla_guard.py fingerprint slo.json      # pin in CI to detect SLO weakening
python3 scripts/sla_guard.py template                  # starter JSON on stdout
```

`simulate` never mutates the input. The forecast is pinned to its
original effective value, so simulated bad events cannot re-derive a
bigger forecast and inflate their own budget; simulating future days
without a positive forecast is refused rather than assuming zero
traffic. Burn-rate windows and freshness are carried over unchanged
(not simulated) and the output says so. Fractional events are rounded
and the simulated counts are printed. `--add-total`/`--add-bad` model
immediate extra events, not future traffic — adding the remaining
forecast as good events double-counts it; use `--future-days` with
`--future-error-rate-percent` to model the future.

`explain` and `fingerprint` are informational and exit 0 when the
service/input is valid, whatever the verdict — gate releases on
`check`, not on them. `check`/`report`/`explain`/`simulate` accept
`--now ISO` to replay a snapshot as of a fixed clock, and
`--allow-stale-export` to skip export-staleness explicitly.

## Input shape

See `templates/slo-template.json` and `examples/`. Per service: `name`,
`owner` (a team alias — email-shaped owners are rejected so reports stay
free of personal data), `tier` (`critical`/`standard`/`internal`),
`slo_target_percent`, `window_days`, `elapsed_days`, `total_events`,
`bad_events`, optional `forecast_events_per_day` (derived from elapsed
traffic when omitted), `data_updated_at`, `windows`
(`window_minutes`/`total_events`/`bad_events`), `release`
(`planned`/`risk`/optional `freeze_override`), and `exclusions`.
Timestamps must carry a timezone. A window fully inside the elapsed
period may not report more events than the service total — inconsistent
exports fail closed instead of producing a confident wrong answer.

Policy defaults are the SRE multi-window thresholds plus: freeze at
10% remaining, warn at 25%, minimum 1000 events, exclusion cap 20%,
data freshness 24h, Wilson z=1.96, overrides live at most 7 days.
Every threshold is configurable in `policy`; weakening any of them is
reported, and burn thresholds must stay in descending order.

## Release decision matrix

A planned release ships only when the service has **no breaking
finding** — exhausted budget, page alert, insufficient data, stale or
unverifiable freshness, blind alert coverage for its tier, exclusion
cap exceeded, inflated forecast, projected exhaustion inside the
window — except the budget freeze/warning zone, which a valid freeze
override may waive. A high-risk release also blocks on a ticket alert
or warning-zone budget. When an override waives the freeze zone, that
finding downgrades to a warning, so the release decision and the exit
code never contradict each other. Everything else needs the budget to
recover or the alert to clear — that is the point of an error budget.

## What this skill does not do

It does not verify that monitoring counts are truthful, define what
counts as a bad event, page anyone, roll back a release, or negotiate
an SLA contract. It checks budget arithmetic and policy against the
numbers you export. Choosing SLO targets, windows, and freeze policy
remains a human decision; this skill makes that decision enforceable
and its weakening visible.

## Files

- `scripts/sla_guard.py` — the whole tool, standard library only.
- `tests/test_sla_guard.py` — 80 tests: budget math, alert pairs,
  release matrix, overrides, exclusions, validation, simulate,
  fingerprint, CLI exit codes.
- `examples/slo-healthy.json` — PASS, release allowed.
- `examples/slo-at-risk.json` — FAIL: exhausted budget with a page
  alert, a freeze-zone service, and an insufficient-data service;
  both planned releases blocked.
- `examples/walkthrough.md` — the worked numbers for both examples.
- `templates/slo-template.json`, `templates/ci-workflow.yml`.
- `docs/protocol.md` — operating protocol: cadence, freeze handling,
  override audit, fingerprint pinning.
