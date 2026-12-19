# Protocol: Cron Collision & DST Guard

## Exit codes

| Code | Meaning |
|---|---|
| 0 | PASS |
| 2 | PASS_WITH_WARNINGS — DST skip/ambiguity, a job that never fires in the horizon, or fewer `next` fires than requested |
| 3 | FAIL — a policy violation, or no fire at all in the `next` search window |
| 1 | Gate error — bad expression, bad jobs file, unknown timezone, bad arguments. Fail closed. |

## Cron expressions

Five fields: `minute hour day-of-month month day-of-week`.

- Values: minute 0-59, hour 0-23, day-of-month 1-31, month 1-12,
  day-of-week 0-7 (both 0 and 7 are Sunday). Month and weekday names
  (`JAN`…`DEC`, `SUN`…`SAT`) are case-insensitive.
- Lists (`1,15`), ranges (`9-17`, `MON-FRI`), steps (`*/15`, `0-30/10`).
  A single value with a step means value-to-maximum: `5/20` in minutes
  is 5, 25, 45 (Vixie semantics).
- Wrap-around ranges (`FRI-MON`, `22-2`) are rejected; write two list
  items (`FRI-SUN` is also a wrap — write `FRI,SAT,SUN` or `5-7`).
- Macros: `@hourly`, `@daily`, `@midnight`, `@weekly`, `@monthly`,
  `@yearly`, `@annually`. `@reboot` is rejected (nothing to schedule).
- Not supported, rejected explicitly: seconds/year fields, `L`, `W`,
  `#`, `?`, signed or decimal numbers.
- **Day rule (Vixie/cronie):** if either day field is a star field
  (`*` or `*/n`), both day fields must match. If both are restricted,
  either matching fires the job. So `0 0 1 * MON` fires on the 1st and
  on every Monday; `0 0 */2 * MON` fires on Mondays whose day-of-month
  is in the `*/2` set.

## Timezones and DST policy

- Timezones are IANA names (`Europe/London`, `America/New_York`, `UTC`)
  resolved through the host database. Unknown names are gate errors.
- `--from` must be ISO-8601 **with an offset** (`2026-03-01T00:00:00Z`
  or `+02:00`), year 1970-2100. Naive datetimes are rejected.
- **Spring-forward gap:** a wall time that does not exist is skipped
  and reported (`dst_skipped`). It is never shifted to a nearby time.
- **Fall-back fold:** a wall time that occurs twice fires once, at the
  first occurrence, and is reported (`dst_ambiguous`).
- `next` returns fires strictly after `--from` unless `--inclusive`,
  searching up to five years in growing chunks. Finding none is FAIL
  (the expression may be impossible, e.g. April 31); finding fewer
  than `--count` is PASS_WITH_WARNINGS.

## Jobs file schema

```json
{
  "version": 1,
  "default_timezone": "Europe/London",
  "policy": { "...": "see below" },
  "jobs": [
    {
      "name": "nightly-backup",
      "cron": "30 2 * * *",
      "timezone": "Europe/London",
      "duration_minutes": 45,
      "resource": "database",
      "enabled": true,
      "quiet_hours": null,
      "max_fires_per_day": null
    }
  ]
}
```

Strictness (all violations are exit 1): unknown keys at any level,
duplicate JSON keys, `NaN`/`Infinity`, booleans where integers belong,
non-integer numbers, duplicate job names ignoring case, empty names or
resources, control characters, more than 200 jobs, files over 5 MiB.

Job fields:

| Field | Required | Default | Meaning |
|---|---|---|---|
| `name` | yes | — | Unique ignoring case, max 100 chars |
| `cron` | yes | — | Five-field expression or macro |
| `timezone` | no | `default_timezone` (`UTC`) | IANA name |
| `duration_minutes` | no | 1 | 1 to 10080 (7 days). Declare p95 runtime. |
| `resource` | no | null | Shared-resource name; grouping ignores case and surrounding space. Jobs without a resource only collide with themselves. |
| `enabled` | no | true | Disabled jobs are counted and listed and not schedule-checked, but still schema-validated: a bad cron in a disabled job is a gate error. |
| `quiet_hours` | no | inherit policy | Object `{start, end}` (`HH:MM`, may wrap midnight, start ≠ end), or explicit `null` for no quiet hours on this job. Absent means inherit. |
| `max_fires_per_day` | no | inherit policy | Positive integer or explicit `null` for no limit. Absent means inherit. |

Policy fields (all optional):

| Field | Default | Meaning |
|---|---|---|
| `min_gap_minutes` | 0 | Required quiet time between runs of *different* jobs on one resource, measured from the latest-ending earlier run. A positive value also forbids overlap between different jobs (negative gap), even when `max_concurrent_per_resource` would allow the overlap itself. 0 disables. |
| `max_concurrent_per_resource` | 1 | Runs allowed on one resource at once. Self-overlap fails regardless. |
| `max_fires_per_day` | null | Default per-job daily cap, counted per local calendar date in the job's timezone (a fall-back day still has 24 wall hours, so an hourly job counts 24). |
| `quiet_hours` | null | Default quiet window for jobs that do not override it. |
| `fail_on_dst_skip` | false | Promote DST skips from warning to violation. |
| `fail_on_never_fires` | false | Promote "no fire in horizon" from warning to violation. |
| `max_reported_violations` | 50 | Display cap for violation/warning lists. Totals and the `truncated` flag are always exact. |

## Check semantics

- Window is `[from, from + days)`, `days` 1-366. Fires are counted in
  the window; quiet-hours, DST, and never-fires findings consider
  in-window fires only. Rate limits are counted over the full local
  dates overlapping the window, so a noon-to-noon window cannot split
  one day's fires across two dates and undercount both.
- Collision and gap checks look back `max duration + min_gap` before
  the window, so a run started earlier that overlaps (or crowds) the
  window is caught. Pure pre-window pile-ups are not reported.
- A run occupies `[fire, fire + duration)`. Touching intervals do not
  collide. A concurrency violation is one maximal over-limit segment
  (with peak and involved jobs), not one entry per overlapping pair;
  `from_utc` is when the resource first exceeded the limit and `jobs`
  lists every job involved during the segment, so a job may join after
  `from_utc`.
- Caps fail closed: over 500,000 candidate minutes for one job in the
  horizon, or over 1,000,000 total runs, is a gate error telling you to
  shorten the horizon — never a silently partial answer.
- Output is deterministic: violations and warnings are sorted, JSON
  keys are sorted, and counts always carry their denominators
  (enabled/total jobs, fires in window, resource groups, reported/total).

## What this does not prove

Declared durations are estimates; the proof is only as honest as they
are. Platform retries, queues, replicas, and clock skew are outside the
model — represent them as duration and resource policy. Timezone rules
are only as current as the host IANA database.
