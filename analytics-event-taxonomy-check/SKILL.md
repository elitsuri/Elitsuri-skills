---
name: analytics-event-taxonomy-check
description: Review the analytics events a product emits before the dashboards depend on them. Check naming, required properties, types, personal data and who approves a new event.
---

# Analytics Event Taxonomy Check

Use before instrumenting a feature, before a funnel or dashboard is built, and when two numbers for the same thing disagree. This reviews the event contract. It does not review the analytics tool's configuration.

1. Get the catalog as the code emits it: names, properties, types and where each one fires. A catalog in a spreadsheet drifts from the code within a release.
2. Check the naming: one convention across the product (object then action, past tense, one case style), no two events for the same action, and no event that means two things depending on where it fires.
3. Check required properties: every event carries what is needed to join it to a user, a session and the object it acts on, and those are required in the schema rather than optional.
4. Check types and values: an enum rather than free text, a numeric field that is always numeric, a timestamp in one format and zone, and a boolean that is never the string "true".
5. Check for personal data in properties: an email, a phone number, a name, a raw search term, or an identifier that is personal. Analytics tools keep data for years and export it widely.
6. Check coverage: the actions that answer the product's questions have events, and events nobody queries are removed or documented as a future need.
7. Check versioning and change: how a renamed property is handled, whether old and new events coexist during a migration, and who approves a new event. An unapproved event becomes a permanent schema nobody owns.
8. Return `event | convention | required properties | types | personal data | coverage | finding`. Label each finding `confirmed`, `possible` or `not checked`. Do not send a test event into a production analytics project.

## Worked checks

- Two events fire for the same action, `checkout_started` and `begin_checkout`, from different screens, so any funnel built on one is wrong by whatever the other captures.
- The `plan` property is free text and holds `Pro`, `pro` and `PROFESSIONAL` in the same week. Every grouping by plan has to guess.
- A search event carries the raw query string, which contains email addresses people paste into search. The tool keeps it for two years and exports it to three destinations.
- A new event ships with no schema entry, so its properties are untyped and the dashboard built on it breaks when the payload changes.
