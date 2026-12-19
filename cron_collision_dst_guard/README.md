# Cron Collision & DST Guard

Stop scheduled jobs from colliding, double-running, or vanishing at a
daylight-saving change.

Schedules fail silently: a backup overlaps the vacuum job on the same
database, an hourly job starts before its previous run finished, a 02:30
job does not exist on spring-forward night, and `0 0 1 * MON` fires on
the 1st *and* every Monday. This skill computes when jobs will actually
fire — in named timezones, across DST transitions — and checks the whole
set against policy before it ships.

## What it checks

- **Real fire times** for any five-field cron expression (lists, ranges,
  steps, month/weekday names, `@daily`-style macros), with Vixie/cronie
  day-of-month/day-of-week semantics stated, not assumed.
- **DST policy, explicit**: gap wall times are skipped and reported,
  never shifted; fold wall times fire once at the first occurrence and
  are reported as ambiguous.
- **Shared-resource collisions** on run intervals `[fire, fire+duration)`,
  including runs that started before the check window, plus
  **self-overlap** for every job.
- **Minimum gap** between different jobs on one resource, **quiet
  hours** (wrapping midnight, per-job override), and **max fires per
  local day**.
- **Honest reporting**: true violation totals with a truncation flag,
  enabled/disabled and fire counts with denominators, deterministic
  JSON. Dense inputs fail closed instead of truncating silently.

## Quick start

Offline, Python 3.9+ standard library only. Nothing is executed, written,
or sent anywhere.

```bash
S=scripts/cron_guard.py

# What does this expression really mean?
python3 $S explain "0 0 1 * MON"

# When does it fire across the spring-forward gap?
python3 $S next "30 2 * * *" --timezone America/New_York \
    --from 2026-03-07T12:00:00Z --count 3

# Check a whole job set against policy (exit 0/2/3/1, see protocol)
python3 $S check examples/jobs.json --from 2026-03-01T00:00:00Z --days 31
python3 $S check examples/jobs_colliding.json \
    --from 2026-01-05T00:00:00Z --days 2 --json
```

## Layout

- `SKILL.md` — when to use it, the hard gate, the flow.
- `docs/protocol.md` — jobs-file schema, every rule, exit codes.
- `scripts/cron_guard.py` — the checker (`next`, `explain`, `check`).
- `examples/` — a passing job set and a colliding one, with walkthrough.
- `templates/` — jobs-file template, CI workflow, acceptance checklist.
- `tests/` — 47 unit tests: `python3 -m unittest discover -s tests -v`

## Limits

Five-field cron only (no seconds/year/`L`/`W`/`#`). Durations are your
declared estimates — declare p95, not best case. Timezone rules come
from the host IANA database; keep it current.
