# Automation wiring checklist

Wire the guard in front of every side effect, in this order. Check each
box with evidence (a test delivery), not by reading the configuration.

## Capture

- [ ] The receiver captures the **raw request body bytes** before any
      JSON parsing or re-serialization. If the platform cannot expose
      raw bytes, signature verification moves to an edge function or
      reverse proxy that can; the claim step still runs in the workflow.
- [ ] Signature and timestamp headers are captured verbatim.
- [ ] The signing secret lives in the platform's secret store and is
      injected as an environment variable. It never appears in workflow
      JSON exports, logs, or the ledger.

## Verify, then claim, then act

- [ ] `verify-signature` runs first; `SIGNATURE_REJECTED` (exit 3)
      returns 401/403 and increments an alert counter.
- [ ] `claim` runs second with a stable `--source` per provider and
      `--key-field` pointing at the provider event id (not a delivery
      id). Confirm which id the provider keeps stable across retries.
- [ ] The side effect runs **only** on `CLAIMED` / `RETRY_CLAIMED`.
- [ ] The entry id is passed downstream as the downstream idempotency
      key (payment API, CRM upsert key, email dedupe header).
- [ ] Success calls `complete` with the claim token; failure calls
      `fail` with an error **class** (for example "downstream timeout"),
      never a raw response body that may contain customer data.
- [ ] `--lease-seconds` exceeds measured worst-case processing time,
      with headroom. Record the measurement next to the value.

## Decision mapping

- [ ] `DUPLICATE_DONE`, `IN_PROGRESS`, `NOT_DUE`, `STALE_SEQUENCE` ->
      HTTP 200, no action,
      log the decision and entry id.
- [ ] `CONFLICT`, `DEAD` -> alert a human with entry id and source;
      response code follows provider policy but is never a silent 200.
- [ ] Gate `ERROR` (exit 1) -> HTTP 500 so the provider retries later;
      nothing was processed. Alert if it repeats.

## Operations

- [ ] Retry ownership is chosen and documented: provider-driven (HTTP
      5xx after `fail`, provider redelivers) OR scheduler-driven (HTTP
      200 after `fail`, scheduled `list-due` + replay from the
      provider dashboard). Never both, never neither.
- [ ] `sweep` and `list-due` run on a schedule (every 5–15 minutes).
- [ ] `report --format markdown` runs daily; dead letters and conflicts
      page a human, duplicate counts are trended with denominators.
- [ ] The ledger file is on durable disk, backed up, and its directory
      is writable only by the receiver.
- [ ] `prune-done` retention is set beyond the provider's maximum
      retry/replay horizon and documented with the reason.
- [ ] Make/n8n note: keep the claim and the side effect in the same
      execution path. A parallel branch that can reach the side effect
      without a claim defeats the gate; search the workflow for every
      path to the effect node before go-live.
