# On-Call Rotation Fairness & Fatigue Guard

Audit an on-call roster before it burns people out: coverage gaps,
double-booked self-escalation, rest floors, rolling 7/28-day hours,
night/weekend load in each member's own timezone, FTE- and
eligibility-proportional fairness (ratios, Gini, concentration, rebalance
amounts), skill expiry, PTO collisions, roster staleness/horizon, and
audited expiring waivers that can never waive coverage or the absolute
rest floor. Offline, read-only, no API keys, no network. Python 3.9+
standard library only.

## Quick start

```bash
python3 scripts/oncall_guard.py check examples/roster-healthy.json
# PASS ... primary coverage 100.0% ... no findings   (exit 0)

python3 scripts/oncall_guard.py check examples/roster-unhealthy.json
# FAIL ... coverage gaps, double-booked, PTO collision ...   (exit 3)

python3 scripts/oncall_guard.py simulate examples/roster-healthy.json \
  --shift-id s00p --to-member eng-2
# INTRODUCED rest-below-absolute-floor ...   (exit 3)

python3 scripts/oncall_guard.py fingerprint examples/roster-healthy.json
python3 scripts/oncall_guard.py defaults
```

Exit codes: `0` PASS, `2` PASS_WITH_WARNINGS, `3` FAIL, `1` input error
(fail closed). Add `--json` to `check`/`simulate` for machine output.

## Layout

- `SKILL.md` — agent-facing skill instructions and the hard gate.
- `scripts/oncall_guard.py` — the whole tool (stdlib only, read-only).
- `docs/protocol.md` — input schema, policy knobs, rule catalogue.
- `examples/` — a healthy 7-person rotation (PASS) and an unhealthy one
  (FAIL), with a walkthrough.
- `templates/` — roster export template (a skeleton: it FAILs the audit
  until filled with a real rotation) and a CI workflow.
- `tests/` — 95 unit/CLI tests, no third-party runner needed.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## Privacy

Member ids are opaque by design (`eng-1`); email-shaped ids and
secret-like keys are rejected as input errors. Unavailable blocks carry a
reason code (`pto`, `sick`, `parental`, `training`, `other`), never free
text. The tool reads one local file and writes nothing.

## License

MIT — see `LICENSE`.
