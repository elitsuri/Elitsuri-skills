# Protocol: one shared daily budget per account

Why this exists: on 2026-12-17/18 the System Business Instagram account
hit HTTP 429 daily-limit blocks repeatedly. An hourly
post job and a 3-hourly video job each behaved as if the full daily
allowance was theirs, a not-connected result and a 429 were retried by
later runs the same day, and the owner got a failure report per run
instead of one clear report. This protocol makes the account, not each
job, the budgeted unit.

## The ledger

- One ledger JSON per workspace, outside user-facing files (for System
  Business: under the goal's `hidden_files/`). Every job for the account
  points at the same file.
- Initialize once per account with a conservative `daily_budget` for a
  new account; raise it only on evidence (days that completed without a
  limit), never on hope.
- Manual publishing counts. Record it the same day, or the budget lies.

## Every run, in order

1. `check` with today's date in Asia/Jerusalem. BLOCK means: publish
   nothing, prepare no replacement for that slot, report nothing new if
   today was already reported.
2. ALLOW means: take the queue head first (`next=`), verify on the
   account that it is not already published, then publish.
3. On success, `record-published` in the same run, with the link.
4. On 429 / daily limit: `record-stop --kind limit`, put the blocked
   item at the queue front, report to the owner once
   (`templates/limit-report-he.md`). No job tries again that day; a
   limit stop cannot be cleared the same day, by design.
5. On not-connected: `record-stop --kind disconnected`, verify the
   account list once, send the owner the connect route once. Clear only
   with `--verified` after a fresh check shows the exact account
   connected.
6. Follows and other account actions are their own limited budget; do
   not spend them as if publishing budget covered them.

## Pace promises

- Count what the account already published today before promising a
  pace. If the requested cadence cannot fit, say the realistic pace
  once (`templates/realistic-pace-he.md`) and queue the surplus.
- Preparation may run faster than publishing. A content bank is the
  pressure valve; the account cap is not negotiable by retrying.
- The same stop applies to repeated account-creation attempts (e.g.
  creating a Page): after a rate-limit block, wait for a later day or
  offer the manual route once.

## Writing it into jobs

A rule that lives only in chat does not reach the next scheduled run.
Paste `templates/job-body-guard-he.md` (filled in) into every scheduled
job body that publishes to the account, and keep the ledger path
identical across all of them.
