# Protocol — Automation Watchdog

Flow: **map → check → triage → contain/alert → fix (approved) → verify
→ log → monthly report**. Monitor-and-alert is the default; every
corrective action is a separate, approved step.

## Check cadence (working hours, small-business realistic)
- Critical automations: check at start of day + one midday check, or
  platform error notifications if available.
- Important: daily. Low: weekly.
- A check is only a check at a point in time, from the sources actually
  accessible. Record `checked_at` and the source for every verdict.

## Incident log entry (metadata only, secrets redacted)
`detected_at, automation, severity, signature (root-cause class),
business impact, containment, client alerted at, restored_at,
verified how, permanent fix or workaround, follow-up owner/date.`

Signatures: `auth_expired`, `api_timeout`, `rate_limited`,
`invalid_data`, `upstream_silent`, `quota_exhausted`, `provider_outage`,
`logic_bug`, `unknown`. Group recurring faults by signature (≥2/month).

## Escalation
No acknowledgement within the severity target → one reminder → alternate
channel or safe stop. Never repeat the same alert; re-alert only on
escalation, new impact, or the promised update time arriving.

## Verification before "fixed"
A fix is verified by a real successful run (or a controlled test record
clearly marked as test), not by "no error shown". State exactly what was
verified in the client message; anything unverified stays unstated.
