---
name: data-retention-job-check
description: Check that a retention or deletion job deletes what the policy says, and only that. Compare the policy, the job's filters, the evidence it leaves and the copies it cannot reach.
---

# Data Retention Job Check

Use before trusting a retention job, after a policy or schema change, and when someone asks whether old data is really gone. This checks the job against the policy. It does not decide the policy and it does not run a deletion to test one.

1. Write the policy as a table before reading the code: data category, where it lives, how long it is kept, what starts the clock (creation, last activity, account closure), and what must be kept anyway (legal hold, tax, fraud, an open dispute). "Deleted after 90 days" without saying 90 days from what cannot be implemented or tested.
2. Read the job's filter and compare it with the policy line by line: which table or bucket, which timestamp column, which status values are excluded, and whether it deletes rows, blanks columns or moves them to an archive. The most common failure is a filter on the wrong timestamp, so records survive because they were updated recently.
3. Run the job's selection as a read-only query and count what it would delete, grouped by category and age. A job that selects zero rows every month is either correct or broken, and the count is the only way to tell.
4. Check the boundary cases: a record exactly at the cutoff, a record with a null timestamp, a record dated in the future by a clock or import error, a soft-deleted record the filter skips, and a category that has no records at all.
5. Check what the job cannot reach: backups and snapshots with their own schedule, replicas and read models, the search index, the analytics warehouse, the dead-letter store, log sinks, exports sent to a vendor, and any cache with a long TTL. Name each copy and how it expires.
6. Check the evidence the job leaves: a count of deleted rows per run, a run record with start, end and outcome, an alert when a run deletes nothing or fails, and an audit trail that survives the deletion. A job that deletes silently cannot be audited or debugged.
7. Check the single-record path separately: one record that has to go now, including from derived copies and, where feasible, backups. That path is usually manual and undocumented, which is a finding on its own.
8. Return `category | policy | job filter | rows eligible | rows deleted last run | copies outside the job | evidence | finding`. Label each finding `confirmed`, `possible` or `not checked`. Do not run a deletion to test it; use the read-only selection.

## Worked checks

- The policy keeps events for 90 days from creation and the job filters on `updated_at`. A record edited yesterday is kept another 90 days, so for anything that gets touched the retention period is unbounded in practice.
- The job reports success every night and deletes zero rows because a status filter excludes the only state the records ever reach. The zero is the finding, not the success.
- Records older than the cutoff with a null timestamp are never selected, and neither are future-dated rows from a bad import. Both need an explicit rule and a count, or they accumulate forever.
- The job clears the table and the data still exists in a nightly warehouse export and in a snapshot kept for a year. The retention period for that category is the longest of those, and the report has to say so.
