---
name: api-deprecation-sunset-check
description: Review an API or endpoint deprecation before a sunset date is announced. Check who still calls it, whether the notice period fits the contracts and release cycles, whether the migration path is usable, and what happens on the kill date.
---

# API Deprecation Sunset Check

Use before announcing a sunset date, before removing an endpoint, field or event, and when a deprecation has been open long enough that someone asks why it is still there. This reviews the plan. It does not run the migration or change the API.

1. Name the exact thing being retired: version, endpoint, field, parameter or event type, and what replaces it. A deprecation that names a whole version while leaving a field without a replacement pushes the problem to whoever finds it next.
2. Inventory the callers from evidence, not from memory: gateway or access logs over a full cycle that includes the monthly and quarterly jobs, API keys, client and SDK versions from request headers, partner contracts and internal services. Count distinct callers and requests, and separate the ones that can migrate from the ones that cannot.
3. Check the notice period against what the callers need: published terms, partner agreements, app-store review cycles for mobile clients, and the slowest known integrator. Thirty days is shorter than the release cycle of the app that uses the old client, so the notice period is a finding on its own.
4. Verify the migration path exists and is usable: the replacement has the same capability, is documented, exists in every language the callers use, and is reachable before the sunset date. If the replacement is missing a capability, name the callers it blocks.
5. Define the observable signal that migration is done, and make it the gate for the kill date: zero requests to the old path from a non-test caller over a full cycle, or a named exception list with an owner. Traffic from your own smoke tests and health checks will otherwise keep the endpoint alive forever, or hide the one real caller.
6. Plan the technical shutdown: return a clear error with a link to the migration guide, then remove. If it helps find the last callers, keep a shadow period where the old path logs but does not serve. Decide whether the kill is a flag, a deploy or a DNS change, and who is on call for it.
7. Communicate where callers actually look: changelog, developer email to registered contacts, a deprecation and sunset header on the response, a docs banner, and direct notice to anyone with a contract. Check the notice reaches the people who own the integration, not a general list.
8. Return `item | caller evidence | request share and caller count | notice period against contract | migration blockers | shutdown plan and gate | owner`. Label each finding `confirmed`, `possible` or `not checked`. Do not set a sunset date before the caller inventory exists.

## Worked checks

- Gateway logs show 0.4 percent of requests on v1 and the top caller is an internal cron job whose owner left the company. The traffic share alone would justify a sunset; the inventory shows an unmigrated, unowned caller, which is the finding.
- A 30-day notice goes to a partner whose contract requires 90 days. The notice period is the finding, not the traffic, and the date moves whether or not the partner is small.
- The replacement endpoint exists but has no batch variant, and three callers use the old batch endpoint nightly. The migration path is incomplete, so the sunset date is unsupported until the variant ships.
- Health checks and the team's own smoke tests hit the old path every minute. A naive "zero requests" gate never passes, and a gate that ignores the path entirely hides the one partner still calling it. Exclude the named internal probes and require an explicit exception list for anything else.
