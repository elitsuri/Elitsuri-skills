---
name: alert-quality-review
description: Review the alerts that page people before trusting them. Check what each one measures, where its threshold came from, who acts on it at 3 a.m., and which failure has no alert at all.
---

# Alert Quality Review

Use before an on-call handover, after a noisy week, and when a review asks whether monitoring works. This reviews an alert inventory. It does not build dashboards or change thresholds by itself.

1. Get the inventory from the monitoring tool rather than from memory: every alert with its query, threshold, routing, owner and last-fired date. An alert nobody has seen fire in a year is either useless or waiting.
2. Check what each alert measures: a symptom someone feels (error rate, latency, failed checkouts) or a cause (CPU high, queue depth). Cause alerts page for things that may not matter, so a page has to be justified by the symptom.
3. Check where the threshold came from: a derived baseline or a copied guess, and whether it accounts for normal variation such as nightly batches, weekends and deploys. A threshold copied from a blog produces a pager that fires on normal traffic.
4. Check the routing: page, ticket or dashboard. A page has to be actionable by whoever receives it at 3 a.m.; everything else belongs in a ticket or on a dashboard. An alert routed to a channel nobody reads is worse than no alert.
5. Check ownership and the runbook: every page has a named owner and a runbook with the first three steps, the dashboards to open and the escalation path. An alert whose runbook says "investigate" is a page to nowhere.
6. Check duplication and storms: several alerts firing for one cause, an alert on every instance of a fleet, and a dependency whose failure pages five teams. Group them and page once.
7. Check what is missing: no alert on the thing that failed last time, and nothing on certificate expiry, disk, backup failure or a queue that stopped consuming. The absent alert is what this review is for.
8. Return `alert | measures | threshold source | routing | owner and runbook | last fired | finding`. Label each finding `confirmed`, `possible` or `not checked`. Do not delete an alert during the review without its owner agreeing.

## Worked checks

- An alert pages on CPU above 80 percent on every host, and the fleet normally runs at 82 percent during the nightly batch. The threshold is a guess and the page arrives every night at the same time.
- Three alerts fire for one database failover: replication lag, connection errors and API latency. One page grouping the three signals is the fix; three pages to three teams is a storm.
- The checkout failure alert exists, has no owner, and its runbook is a link to the dashboard. The alert worked during the last incident and nobody knew what to do.
- Nothing alerts on the backup job, which has been failing for three weeks, and nothing alerts on certificate expiry. The most valuable finding in the review is the alert that does not exist.
