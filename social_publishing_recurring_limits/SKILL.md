# Recurring Social Publishing Limits

Apply this amendment when publishing repeats on a schedule, when more than one scheduled job publishes to the same account, or when the requested pace is high for a new account.

## Budget the account, not each job

- Verify the exact destination account is connected before you create or resume a recurring publishing job. Do not start an hourly schedule on an account whose connection you have not just confirmed.

- Count what the account already published today before you promise a pace. Include posts, reels and stories from every job and from manual publishing in that count, and treat follows and other account actions as their own limited budget.

- Give all jobs for one account one shared daily budget and one shared queue. Never let a post job and a video job each assume the full daily allowance is theirs.

- Say the realistic pace once when the requested cadence cannot fit a new account daily cap, and queue the extra prepared items for later days.

- Write the shared budget, the queue order and the stop rules below into every scheduled job body for that account. A rule that lives only in chat does not reach the next scheduled run.

## Keep one ledger every run checks

- Keep one ledger file for the account in the workspace for that work, outside user-facing files. Record the date in the user's timezone, each item published with its link, each prepared item waiting, and any limit or disconnection with its time.

- Read the ledger at the start of every scheduled run, before you prepare or publish anything. Skip publishing when the ledger shows the daily budget is used or a stop is in force for today.

- Publish waiting prepared items first when a new day starts. Check the account for the item before you publish it, so a queued item never becomes a duplicate.

- Update the ledger in the same run that publishes, queues or hits a limit. Report a limit or disconnection to the user once, with what is queued and when it will go out, instead of once per failed run.

- Use the ledger tool in this skill instead of hand-editing JSON: `scripts/publish_ledger.py --ledger <path> init-account|check|record-published|queue-add|queue-remove|record-action|record-stop|clear-stop|mark-reported|set-budget|status`. `check` exits 0 on ALLOW and 3 on BLOCK with the reason; a limit stop cannot be cleared the same day (a 429 after a disconnection upgrades the stop to limit), a disconnection stop clears only with `--verified` after a fresh connection check, follows are counted with `record-action` against their own budget, and after reporting a stop once you run `mark-reported` so later runs stay quiet. Full protocol: `docs/protocol.md`. Paste `templates/job-body-guard-he.md` into every scheduled job body for the account; report a limit with `templates/limit-report-he.md` and an impossible pace with `templates/realistic-pace-he.md`.

## Stop across all jobs after a limit

- Treat a daily limit or rate limit response as a stop for that account for the rest of the day, across every scheduled job that publishes to it. The next hourly run is a new task, so stopping only the current task does not stop the account from being retried.

- Queue the prepared item at the front of the next day queue and make no further publish attempt to that account that day. Do not generate a replacement item for the same slot.

- Apply the same stop to repeated account creation attempts, such as creating a Page. After a rate limit blocks creation, wait for a later day or offer the manual route once, and do not keep retrying the same day.

- Treat a not connected result the same way. Pause publishing attempts, verify the account list once, send the user the connect route once, and resume only after a fresh check shows the exact account connected.

## Available connectors

- [Instagram](/opt/hatch/connectors/instagram/CONNECTOR.md) for publishing posts, reels and stories and for its daily publishing and follow limits.

- [Facebook](/opt/hatch/connectors/facebook_cli/CONNECTOR.md) for Page creation and Page publishing.

- Use `muse.connector_search` to find other connectors and `muse.skill_search` to find related skills.

- If nothing here fits, look on the web for a maintained API or MCP server and set it up with [Custom Connectors and MCPs](/opt/muse/skills/custom-connector-setup/SKILL.md), or build a custom connector.

## Alternatives for better results

- Prepare a bank of approved items ahead of time and release them at the pace the account allows. Preparation can run faster than publishing without spending the daily budget.

- Spread one strong item across networks with a native edit for each, rather than spending several slots on one new account in one day.
