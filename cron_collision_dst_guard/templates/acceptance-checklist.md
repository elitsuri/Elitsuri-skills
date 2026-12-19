# Schedule acceptance checklist

Before shipping a new or changed schedule:

- [ ] Every job is in the jobs file with its real timezone (not the
      server's accidental local time) and an honest p95
      `duration_minutes`.
- [ ] Jobs that touch the same database, API quota, lock, or downstream
      system share a `resource` name.
- [ ] `check` passes (exit 0) over a horizon of at least 92 days, so a
      DST transition and month boundaries are covered. Any exit-2
      warnings are accepted in writing by a named human.
- [ ] Every `dst_skipped` occurrence has a decision: move the job, add a
      catch-up run, or accept the missing run.
- [ ] Every `dst_ambiguous` job is idempotent, or the platform's
      fall-back behavior is verified to fire once.
- [ ] Quiet-hours exemptions are explicit per job (`"quiet_hours":
      null`), not achieved by weakening the policy for everyone.
- [ ] Expressions with both day fields restricted were run through
      `explain` and the OR rule is intended.
- [ ] The jobs file is in version control and CI runs the gate on
      changes (see `ci-workflow.yml`).
- [ ] The host running the check has a current IANA timezone database.
