---
name: severity-escalation-review
description: Review how an incident is classified and escalated before the next one. Check the severity definitions, who gets woken, the response windows, and whether the level people declare matches the impact.
---

# Severity and Escalation Review

Use before an on-call handover, after an incident that was under- or over-classified, and when a new service joins the rotation. This reviews the rules. It does not run an incident.

1. Write the severity definitions as tests, not adjectives: what impact makes a SEV1 (total outage for all customers, data loss, a security breach), a SEV2 (a major feature broken, a large subset affected), a SEV3 (degraded, workaround exists), a SEV4 (cosmetic, internal). A definition that says "significant impact" produces arguments during an incident.
2. Check each definition against a real example from the last year: would the team classify that incident the same way twice? If two people disagree on the same case, the definition is the problem.
3. Check the escalation path per severity: who is paged, in what order, after how many minutes, and what happens when the first person does not answer. A path that ends at one person is a single point of failure on top of the outage.
4. Check the response windows: acknowledgement, first update, status-page update cadence, and the interval between updates as the incident drags. A cadence that only exists for SEV1 leaves the SEV2 customer waiting all day.
5. Check who can declare and who can escalate. If only a manager can declare, the incident waits for a manager. If anyone can, the path has to say how the wrong classification gets corrected without blame.
6. Check the customer communication trigger: which severity produces a status-page post, an email, or a support macro, and who writes it. Silence during a SEV1 is a second incident.
7. Check the overlap with business hours and timezones: the same severity at 3 a.m. and 3 p.m., and who is on the other side of the world.
8. Return `severity or step | current rule | example from the record | gap | fix`. Label each finding `confirmed`, `possible` or `not checked`. Do not reclassify a past incident as part of the review.

## Worked checks

- The SEV1 definition says "major outage" and a total outage of the checkout for six hours was declared SEV2 because payments still worked. The definition is the finding, and the example is the evidence.
- The escalation path pages the primary and then the secondary after thirty minutes, with nothing after that. If both are asleep the incident sits until morning, so the path needs a third step and a time limit.
- Status-page updates are required every thirty minutes for SEV1 and not specified for SEV2. A four-hour SEV2 leaves customers with a stale page, which is how a small incident becomes a trust problem.
- Only the engineering manager can declare an incident, and the manager was in a flight. Two engineers watched a database fail over for forty minutes before anyone could call it an incident.
