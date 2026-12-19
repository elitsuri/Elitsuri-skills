---
name: cron-collision-dst-guard
description: Stop scheduled jobs from colliding, double-running, or vanishing at a daylight-saving change — compute real fire times in named timezones with explicit DST skip/ambiguity policy, detect shared-resource overlaps (including runs started before the window), self-overlap, minimum-gap, quiet-hours and max-fires-per-day violations, and gate schedule changes in CI with honest totals. Offline, read-only, no API keys, no network.
version: 1.0.0
---

# Cron Collision & DST Guard

Use this skill whenever a schedule is created or changed: cron jobs,
automation triggers, backup windows, report builders, reminder senders,
anything that fires on a clock. Schedule bugs are silent by default — a
backup and a vacuum job overlap on the same database, an hourly job
starts before its previous run finished, a 02:30 job simply does not
exist on spring-forward night, a "weekdays" expression also fires on the
1st of the month because of the day-of-month/day-of-week OR rule — and
they surface as corrupt data, duplicate emails, or a missing report.

This skill computes when jobs will *actually* fire, in their real
timezones, and checks the whole set against policy before it ships. It
never executes a job and never writes a file.

## The hard gate: what is never done

- **No ship on anything but exit 0** (or exit 2 with warnings explicitly
  accepted). `check` exit `0` is PASS, `2` is PASS_WITH_WARNINGS, `3` is
  FAIL, `1` means the gate itself failed — bad expression, bad jobs
  file, unknown timezone — fail closed, ship nothing. CLI usage errors
  are also exit `1`, never confused with warnings.
- **DST is explicit, never guessed.** A wall time inside the
  spring-forward gap does not exist: the occurrence is *skipped and
  reported*, never silently shifted. A wall time in the fall-back fold
  occurs twice: the job fires *once, at the first occurrence*, and the
  ambiguity is reported. If your scheduler behaves differently, that is
  a finding to resolve before shipping, not a detail to ignore.
- **Day fields follow Vixie/cronie semantics.** If either day field is a
  star field (`*` or `*/n`), both must match; if both are restricted,
  *either* matching fires the job. `0 0 1 * MON` means "the 1st **and**
  every Monday", not "Mondays that are the 1st". `explain` states the
  rule for any expression.
- **Collisions are computed on run intervals, not start times.** A job
  occupies `[fire, fire + duration)`. Intervals that merely touch do
  not collide. Runs that started *before* the check window are looked
  back for, so a 23:30 backup still running at 00:15 is caught. A job
  overlapping *itself* always fails, resource or not.
- **Typos fail closed.** Unknown keys anywhere in the jobs file,
  duplicate JSON keys, `NaN`, booleans where integers belong, duplicate
  job names (even differing only by case), wrap-around ranges
  (`FRI-MON`), seconds/year fields, `@reboot`, naive datetimes without
  an offset: all gate errors (exit 1), because a typo must never
  silently weaken the check.
- **No silent truncation.** Dense expressions and long horizons hit
  explicit caps and fail closed with the reason, instead of returning a
  partial answer that looks complete. Violation lists are capped for
  display, but the report always carries the true total and a
  `truncated` flag.

## The flow

```text
list jobs (name, cron, timezone, honest duration, shared resource)
  -> explain   unsure what an expression means? see its field sets
  -> next      when does one job really fire, across the DST change?
  -> check     whole set vs policy over a horizon that covers a DST
               transition and a month boundary (31-92 days)
  -> ship      only on PASS, or warnings a human accepted in writing
```

## Commands

Offline Python 3.9+, standard library only (uses the system IANA
timezone database via `zoneinfo`):

```bash
S=scripts/cron_guard.py
python3 $S explain "0 0 1 * MON"
python3 $S next "30 2 * * *" --timezone America/New_York \
    --from 2026-03-07T12:00:00Z --count 3
python3 $S check examples/jobs.json --from 2026-03-01T00:00:00Z --days 31
python3 $S check examples/jobs_colliding.json \
    --from 2026-01-05T00:00:00Z --days 2 --json   # exit 3
```

The jobs-file schema, every policy knob, and the exit-code contract are
in `docs/protocol.md`. Worked examples in `examples/`, copy-ready
templates in `templates/`.

## Policy knobs (jobs file)

- `min_gap_minutes` — quiet time required between runs of *different*
  jobs on one shared resource, measured from the latest-ending earlier
  run, not just the previous start. A positive value also forbids
  overlap between different jobs, even if concurrency policy allows it.
- `max_concurrent_per_resource` — how many runs may share a resource at
  once (default 1). Self-overlap fails regardless of this limit.
- `quiet_hours` — local wall-clock window (may wrap midnight) in which
  a job must not fire; per-job override, explicit `null` disables.
- `max_fires_per_day` — per local calendar date in the job's timezone;
  per-job override, explicit `null` disables.
- `fail_on_dst_skip`, `fail_on_never_fires` — promote those warnings to
  failures when a skipped or absent run is unacceptable.

## Limits, stated plainly

- Five-field cron only: no seconds, no year, no `L`/`W`/`#`/`?`
  extensions, no `@reboot`. Macros `@hourly`…`@yearly` are supported.
- Durations are the estimates you declare. The guard proves the
  schedule is safe *for those durations*; pad them honestly (p95, not
  best case) or the proof is worthless.
- It models one scheduler firing each job once per occurrence. If your
  platform retries, queues, or runs multiple replicas, model that as
  duration/resource policy — the guard cannot see your platform.
- Timezone rules come from the host's IANA database; a stale database
  means stale DST answers. Keep `tzdata` current on the checking host.
