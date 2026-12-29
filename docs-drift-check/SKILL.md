---
name: docs-drift-check
description: Check documentation against the code it describes before a release or an onboarding. Find commands that no longer exist, endpoints and options that changed, and examples that would fail if someone followed them.
---

# Documentation Drift Check

Use before a release, before onboarding someone, and after a rename or a configuration change. This compares docs with the code. It does not rewrite the product's documentation strategy.

1. Pick the documents people actually follow: the README quickstart, install and deploy instructions, the API reference, the configuration table, the runbook and the onboarding guide. A document nobody follows is not the first thing to check.
2. Check every command literally: run it where that is safe, or compare it with the scripts and flags in the repository. A `npm run build` that no longer exists, a renamed flag and a moved path are all found by trying.
3. Check the API reference against the routes the code registers: method, path, parameters, request and response fields, status codes and auth. Compare with the router and the schema, not with the previous version of the doc.
4. Check configuration: every environment variable in the code appears in the doc with its default and whether it is required, and every variable in the doc still exists. A missing required variable is an onboarding failure; a documented variable that is gone is a trap.
5. Check examples against reality: a curl example with the current auth header, a sample response with the current field names, a version number that matches the release, and a link that resolves. Examples age faster than prose and are copied more often.
6. Check the structural facts against files: supported versions, prerequisites, ports, default paths, and the minimum runtime version in the manifest.
7. Check the drift reading cannot catch: a doc describing the intended design rather than the shipped behavior, a "coming soon" section that shipped last quarter, and a screenshot of a screen that changed.
8. Return `document | claim | source of truth | matches | fix`. Label each finding `confirmed`, `possible` or `not checked`. Fix the doc, and open a code issue only when the code is what is wrong.

## Worked checks

- The quickstart says `docker compose up` and the repository has a compose file plus a Makefile target, but the compose file needs a `.env` the doc never mentions. The missing prerequisite is the finding, not the command.
- The API reference documents `POST /v1/orders` with a `currency` field that the schema renamed to `currency_code` two releases ago. The doc is the only place the old name still exists.
- The configuration table lists `REDIS_URL` as optional while the code fails at startup without it. Anyone following the doc gets a crash on the first run.
- The README badge points at a workflow that was deleted and the supported-versions table lists a runtime the manifest no longer accepts. Both are checkable against the repository.
