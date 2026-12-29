---
name: incident-timeline-reconstruction
description: Rebuild what happened during an incident from alerts, logs, chat and deploys in one timezone, with the gaps and contradictions left visible. Separate detection from response, and response from recovery.
---

# Incident Timeline Reconstruction

Use after an outage or a serious degradation, before the postmortem discussion, and whenever two accounts of the same incident disagree. This builds the record. It does not assign blame and it does not write the corrective actions.

1. Fix one timezone and one clock for the whole timeline, and write it at the top. The sources will disagree: application logs in UTC, chat in local time, a screenshot with no zone, a deploy record in the CI runner's zone. Convert once, and record the offset applied to each source.
2. Collect from every source before writing anything: alert firings and resolutions, log lines with timestamps, deploy and configuration records, feature-flag changes, chat messages, ticket updates, status-page posts, and customer reports. Customer reports usually predate the first alert, which changes what "detected" means.
3. Order by event time, not by when it was written. A message at 10:40 describing a problem at 10:12 is evidence for 10:12. Mark each time as observed (a log line, an alert record) or remembered (someone's recollection), and never let a remembered time acquire precision it never had.
4. Mark the phases with their boundaries: first customer impact, first signal from monitoring, first human notice, first response, mitigation start, mitigation effective, full recovery. Detection latency is measured from first impact to first response, not from the alert.
5. Find the contradictions and leave them visible: an alert that fired after the first customer report, a deploy recorded as complete before the errors started, two clocks off by a fixed offset, a status page saying operational during impact. Do not silently keep the convenient one.
6. Look for what is missing: a stretch with no signal at all (a monitoring gap), no logs from the affected component itself, a step nobody can account for, or a change with no record of who made it. A blank stretch is a finding, not a pause.
7. Check the causal claims against the timeline: the trigger in the summary has to precede the impact, the fix has to precede the recovery, and the rollback has to appear where it is claimed. A cause that starts after the first impact is a second cause or a coincidence.
8. Return `time in the chosen zone | event | source and its original timestamp | observed or remembered | phase | contradiction or gap`. Label each finding `confirmed`, `possible` or `not checked`. Keep the customer-facing summary consistent with the reconstructed times.

## Worked checks

- The first customer report is at 10:12 and the first alert fires at 10:31. Detection latency is measured from 10:12, and the 19-minute gap between impact and alert is a monitoring finding rather than a footnote.
- A deploy record shows completion at 10:05 and errors start at 10:06, but the deploy log's clock runs four minutes behind the application clock. Correcting the offset puts the deploy at 10:09, after the errors began, so the deploy is not the trigger.
- Chat says "everything is down" at 11:02 while the status page says operational until 11:40. Both belong in the timeline, and the status-page gap is reported instead of resolved by choosing one account.
- There are no log lines from the affected service between 10:14 and 10:52 because the service was down. The blank is the outage, so the timeline shows it as a gap instead of joining the lines on either side.
