---
name: log-pii-redaction-review
description: Review what an application writes to its logs before shipping a logging change or connecting a log platform. Find personal data, credentials and request payloads that would be stored, and specify redaction at the emitter.
---

# Log Personal Data Redaction Review

Use before adding logging to a feature, connecting a log platform, or widening retention. This reviews what gets written. It is not a privacy policy review and it does not decide lawfulness; it finds data that should not be in the log stream.

1. List the sinks and their properties: which logs are stored, for how long, who can query them, whether they are exported to a third party, and whether the export leaves the region. A field that is acceptable in a local debug log is a different decision in a retained, searchable platform.
2. Inventory fields, not log lines. Write down the schema each event produces: name, type, whether it is free text, and where the value comes from. Free text typed by a user, a customer name, an email address, a phone number, a national identifier, a precise address, a payment detail, a session or access token, a cookie and a raw IP address are all personal data in a log line, and so is anything that reconstructs one.
3. Look for the paths that leak a payload whole: request and response bodies, headers such as authorization and cookie, query strings carrying tokens or search terms, error objects that embed the request, ORM query logging with bound parameters, HTTP client debug logging, and crash reports. A redaction rule on named fields does nothing for a body that is logged as one string.
4. Prefer an allowlist at the emitter. Name the fields an event may contain and drop the rest, rather than blocking a list of names you thought of, because the next field added will not be on the blocklist. Keep the redaction next to the code that writes the log so it is reviewed with it, and never rely on the platform to scrub on ingest.
5. Decide redaction per field and write it down: drop, mask (keep a shape such as the last four digits or the mail domain), or pseudonymize with a keyed hash. A plain hash of an email address or a phone number is still personal data when the input space is small enough to enumerate, so treat it as personal data rather than as anonymization. Never log a credential in any form.
6. Keep the operational value while removing the data: log an event name, a non-reversible correlation id, counts, durations, status codes and the reason code. When a support case needs the actual value, that is a lookup in the system of record, not a log search.
7. Verify with a canary. Send one request that carries an invented distinctive value in every field you classified as personal, then search the sink for that value. Do the same for one field you decided to keep, so the test proves the search would have found it. Record what you searched and what came back.
8. Return `field or path | where it is written | classification | decision | evidence from the canary search`. Label each finding `confirmed`, `possible` or `not checked`. Never paste real personal data into the review; use invented values.

## Worked checks

- A structured event logs `user_id`, `email`, `plan` and `duration_ms`. The allowlist keeps `user_id`, `plan` and `duration_ms`, and drops `email`. The canary address appears zero times in the sink, while `plan` appears in the same event, which proves the search would have found a kept field.
- A single `request_body` string is logged on validation failure. Blocking a list of field names never touches it, so the whole body including a password field reaches the sink. The fix is to log the validation error codes and field paths, not the body.
- A support-friendly hash of the customer email is stored as the correlation id. With a known customer list the hash can be matched back, so it is pseudonymous personal data and stays in scope for retention and access decisions.
- A query string is logged with the full URL. A password reset link in that URL is a live credential in the log stream; mask the token segment and keep the route.
