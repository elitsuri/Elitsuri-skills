# Walkthrough

All commands run from the skill folder. Outputs below are real.

## 1. A job set that passes

`examples/jobs.json` has four Europe/London jobs sharing one `database`
resource, 15-minute minimum gap, quiet hours 23:00-05:00 (the backup
opts out explicitly with `"quiet_hours": null`).

```bash
python3 scripts/cron_guard.py check examples/jobs.json \
    --from 2026-03-01T00:00:00Z --days 31
```

```text
verdict: PASS
window 2026-03-01T00:00:00Z .. 2026-04-01T00:00:00Z (31 days)
jobs 4 enabled / 4 total, 1108 fires in window, 1 shared resource group(s)
  nightly-backup: 31 fires (30 2 * * * [Europe/London])
  report-build: 22 fires (0 5 * * MON-FRI [Europe/London])
  cache-warm: 1054 fires (*/30 6-22 * * * [Europe/London])
  monthly-invoice: 1 fires (0 6 1 * * [Europe/London])
```

Exit code 0. Note the horizon covers the 2026-03-29 clock change; the
02:30 backup still exists that night in London (the gap is 01:00-02:00),
so no DST warning is raised.

## 2. A job set that fails

`examples/jobs_colliding.json`: a 90-minute backup at 03:00 and a vacuum
at 03:30 share the `database` resource, and everything fires inside
quiet hours 23:00-05:00.

```bash
python3 scripts/cron_guard.py check examples/jobs_colliding.json \
    --from 2026-01-05T00:00:00Z --days 2
```

Verdict `FAIL`, exit code 3, 10 violations: 6 quiet-hours fires, 2
`resource_concurrency` segments (one per day, 03:30-04:00 UTC, peak 2,
jobs `backup` and `vacuum`), and 2 `min_gap` violations (the vacuum
starts 60 minutes before the backup ends, a negative gap). Fix by moving the vacuum to 04:45 or later
(backup ends 04:30, plus the 15-minute minimum gap) and giving the
night jobs an explicit quiet-hours exemption — or moving them.

## 3. The night a job does not exist

```bash
python3 scripts/cron_guard.py next "30 2 * * *" \
    --timezone America/New_York --from 2026-03-07T12:00:00Z --count 3
```

```text
verdict: PASS_WITH_WARNINGS
30 2 * * *  [America/New_York]  found 3/3
  2026-03-09T06:30:00Z  local 2026-03-09T02:30:00-04:00
  2026-03-10T06:30:00Z  local 2026-03-10T02:30:00-04:00
  2026-03-11T06:30:00Z  local 2026-03-11T02:30:00-04:00
  SKIPPED by DST gap: intended local 2026-03-08T02:30:00 [America/New_York]
```

On 2026-03-08 the clocks jump 02:00 to 03:00 in New York, so 02:30
never happens. The guard reports the skip instead of pretending the job
ran at 03:30. If that run matters, move the job to 03:30 or set
`fail_on_dst_skip` so CI blocks the schedule until a human decides.

## 4. The OR rule that surprises everyone

```bash
python3 scripts/cron_guard.py explain "0 0 1 * MON"
```

The `day_rule` line states that either day field matching fires the
job: the 1st of the month **and** every Monday. For "first Monday",
cron alone cannot say it — fire weekly and check the date in the job,
or accept both.
