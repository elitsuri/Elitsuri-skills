# System Business Automation Watchdog

Use this skill **after go-live**, for client automations that are already
live (Make / n8n / API / webhooks). It complements the audit skill (which
sells), client delivery (which ships) and lead follow-up (which answers
replies): this one makes sure a live automation does not die quietly,
and turns that care into a monthly maintenance package. The most
expensive failure is the silent one — no error, no runs, leads falling
for a week before anyone notices.

Default mode is **monitor and alert only**. This skill never fixes,
re-runs, sends, charges or deletes anything in production by itself.

## 1. Map before you monitor

For every live automation keep one registry row (`templates/registry.he.md`):
business purpose in the client's words, trigger, expected cadence or
expected volume, owner, criticality (critical / important / low),
last verified success, and where the evidence lives (scenario ID, log
view). No raw passwords, tokens or client message content in the
registry — metadata only.

Coverage must be explicit: what is checked, from which source, and when
it was last actually verified. If there is no access to Make/n8n/CRM/
mail logs, the status is **"unknown / not checked"** — never "healthy".
Never promise 24/7 monitoring, zero failures, or a fix time that depends
on an external provider. Promise a process: check, diagnose, update.

## 2. Check health — silence is a signal

Signals per automation: last successful run vs. expected cadence,
error rate (24h / 7d) and whether the same error repeats, run/record
volume vs. its normal baseline, run duration, connection/token expiry
and remaining quota.

- **Silent failure:** no errors is not health. If the last success is
  older than ~2× the expected interval (or volume drops to near zero
  while input exists), treat it as a failure even with an empty error log.
- Score and triage with `scripts/watchdog.py check` before alerting.
  Missing data yields `unknown`, never 100 and never 0.
- Thresholds and a cooldown prevent alert fatigue: one alert per
  incident, re-alert only on escalation or after the agreed window.
  A transient error that recovered on retry with no business impact is
  logged internally, not sent to the client.

## 3. Triage by severity (P1–P4)

- **P1 critical:** money/leads being lost now, wrong messages to
  customers, duplicates, exposed data. Stop the automation first
  (with approval if stopping itself has a cost), alert immediately,
  update every ~30 min until contained.
- **P2 high:** a core process is stuck (leads not entering, invoices
  not sent), damage accumulating. Respond within ~1 working hour,
  fix or workaround the same working day.
- **P3 medium:** some records failing, delay/desync, manual workaround
  exists. Handle within one working day.
- **P4 low:** cosmetic/log/report issue, no client or revenue impact.
  Weekly queue; do not disturb the business owner.

These are working-hours response targets for a small business, not a
24/7 SLA — say so in the maintenance offer, in writing, before selling it.

## 4. Retry rules — never create duplicates

- Retry only transient errors (timeout, 429, 5xx, network): max 3 tries,
  backoff ~1 → 5 → 15 minutes with jitter; honour `Retry-After`.
- Never auto-retry: auth errors (401/403 — connection expired, needs
  re-authorisation), invalid data (400/422), blocked/limited accounts,
  or any irreversible or paid action (sending a message, posting,
  charging). If it is unknown whether an action already succeeded,
  check the destination/log first — do not send again.
- Every corrective action needs: explicit approval, an idempotency key
  (`source_id + action + version`), a check of prior state
  (pending/sent/done/failed), a lock against parallel runs, and a log
  of the attempt and result. Re-run only the failed records, never the
  whole batch. Same error 3 times, or >20% of a batch failing: stop,
  preserve state and one redacted error sample, report one clear action.

## 5. Alert the client in plain Hebrew

A good alert (`templates/alerts.he.md`) says: what happened, since when,
what was already done, what the client should do now (usually: keep
working manually), and when the next update comes — even if there is no
fix yet. No jargon (no API/webhook/deploy/logs), no absolute promises
("מובטח", "100%", "לעולם לא יקרה שוב", "אפס תקלות"), no invented cause
and no "nothing was lost" before that was verified.

Do not alert the client for: self-recovered transients, tiny delays
with no impact, planned maintenance, duplicate alerts, or an unverified
suspicion with no immediate risk. Log those internally; report them in
the monthly summary if they had real impact.

## 6. Security and privacy (hard boundaries)

- Never log or forward passwords, tokens, API keys, cookies or
  Authorization headers. Keep only integration name, status, error
  code and time. The script redacts secret-looking values from output
  and flags them as P1.
- Minimum client data: technical metadata for diagnosis only — no
  message content, contact details or client files.
- Anonymous as System Business only: no personal name, employer or
  internal workplace systems in any log, alert or report.
- Nothing real goes to GitHub: no `.env`, real logs, client data or
  screenshots with details. Code and fictional examples only.
- If a secret appears in an error log: stop sharing it, rotate/revoke
  the secret, delete the log everywhere it was uploaded, check for
  misuse, and document the incident without copying the secret.

## 7. Monthly value report — honest numbers

Report only what was actually recorded (`scripts/watchdog.py report`,
`templates/monthly-report.he.md`): planned runs, succeeded without
intervention, failed-and-rescued before the business deadline, failed
with impact — always with the denominator (`47/50 = 94%`, never a bare
percentage, never "99.9%" from dozens of runs). MTTR as median + range
+ n; if there were no incidents, MTTR is "not defined", not 0. One
incident rescued = one rescued run, however many retries it took.
Recurring faults are grouped by root-cause signature (≥2 occurrences).
Unmeasured = "לא נמדד". Never invent hours or money saved; show faults
caught before the client noticed, and one clear recommendation.

## 8. Maintenance package (recurring revenue, honest scope)

Offer maintenance from day one: first month included in the project,
then a fixed monthly fee by number of monitored automations, cancellable
with notice. Included: run/error monitoring, connection and quota
checks, small fixes within a defined monthly hour cap, periodic export/
backup of the automation, monthly report. Not included: new automations,
major logic changes, out-of-hours support, the external provider's own
outage, hours beyond the cap — priced separately, in advance.
