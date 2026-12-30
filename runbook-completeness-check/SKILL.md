---
name: runbook-completeness-check
description: Review a runbook before someone needs it at 3 a.m. Check the trigger, the preconditions, the exact steps, the verification, the abort point and who to call when a step fails.
---

# Runbook Completeness Check

Use before publishing a runbook, after an incident where the runbook was wrong, and when a procedure moves to a new owner. This reviews one procedure. It does not run the procedure.

1. Identify the trigger: the alert, the request or the scheduled task that sends someone to this runbook. A runbook with no trigger is documentation nobody opens when it matters.
2. Check the preconditions: the access needed, the tools, the environment and the state the system must be in. A runbook that starts with "ssh to the primary" assumes access the on-call may no longer have.
3. Check the steps: numbered, one action each, with the exact command or the exact screen and the expected output after each. "Check the logs" is not a step.
4. Check the verification: how the person knows it worked, with the specific query, dashboard or check, and what a partial success looks like.
5. Check the abort point: at which step stopping is still safe, what undoing looks like, and what to do when the procedure makes things worse.
6. Check escalation: who to call when a step fails, with a name and a channel, and how long to try before calling. "Contact the team" is not an escalation.
7. Check the metadata that makes it usable: owner, last reviewed, last actually executed, the system version it matches, and whether someone who has run it wrote it.
8. Return `section | what it says | gap | fix`. Label each finding `confirmed`, `possible` or `not checked`. Do not run a destructive procedure to test the runbook.

## Worked checks

- The runbook starts with "ssh to the primary database" and the on-call has had no production SSH access since the last access review. The precondition is the finding, and it would be discovered during the incident.
- Step four says "check the queue is healthy" with no command and no threshold. Two people improvising the same step reach different conclusions.
- The runbook has no abort step, so the only options are finish or stop mid-migration. Nobody wrote down which is safe, so everyone chooses differently.
- The last-reviewed date is two years old and the service moved to a new cluster last spring. Every command points at hosts that no longer exist.
