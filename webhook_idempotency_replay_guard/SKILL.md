---
name: webhook-idempotency-replay-guard
description: Stop duplicate, replayed, stale out-of-order, and conflicting webhook deliveries from double-charging, double-emailing, or double-writing — HMAC signature and replay-window verification, a hashes-only idempotency ledger with leases and fencing tokens, payload-conflict blocking, deterministic retry backoff, dead-letter export, and honest duplicate/conflict reporting. Offline, no API keys, no network.
version: 1.0.0
---

# Webhook Idempotency & Replay Guard

Use this skill whenever a webhook, automation trigger, or event consumer
performs a side effect that must happen **exactly once**: charging a card,
sending an email, creating a CRM record, issuing an invoice, granting
access. Providers retry. Networks duplicate. Attackers replay. The
receiver that assumes "one delivery = one event" eventually bills someone
twice.

This skill puts a deterministic gate in front of the side effect. Every
delivery is verified, claimed, and only then processed. The ledger stores
hashes and metadata only — never the payload, never the raw idempotency
key, never a secret.

## The hard gate: what is never done

- **No side effect before a claim.** Processing starts only on exit code
  `0` with decision `CLAIMED` or `RETRY_CLAIMED`. Exit `2` means skip
  (duplicate, in progress, retry not due). Exit `3` means block and
  escalate (payload conflict, dead letter, bad signature). Exit `1`
  means the gate itself failed: fail closed, process nothing.
- **Verify before you trust.** When the provider signs deliveries, run
  `verify-signature` on the **raw request bytes** before parsing or
  claiming. Re-serializing JSON before verifying breaks signatures and
  opens tampering gaps. A timestamp outside tolerance is a replay, even
  with a valid signature.
- **Same key, different payload is an attack or a bug — never a retry.**
  `CONFLICT` blocks permanently until a human looks. It is never
  overwritten, never auto-resolved, never "last write wins".
- **A stale worker never finishes.** Claims carry a lease and a fencing
  token. If the lease expires and another worker takes over, the old
  worker's token is fenced out: its `complete`/`fail` is rejected, so it
  cannot mark work done that it no longer owns.
- **Missing key is not a reason to guess.** Prefer the provider's event
  id (`--key-field`). Content-derived keys (`--allow-content-key`) are a
  last resort that must be opted into explicitly, because two
  legitimately identical events then look like duplicates.
- **Retention outlives the replay horizon.** Pruning `done` entries
  reopens the duplicate window for those keys. Prune only when retention
  exceeds the provider's maximum retry/replay window (30–90 days is a
  sane floor for billing), and only with `--yes`.
- **Dead letters are reviewed, not silently dropped or auto-replayed.**
  `export-dead` gives metadata for a human decision; `requeue-dead`
  (with `--yes` and an audited `--reason`) is the only way back, and
  replay still comes from the provider dashboard, never from stored
  payloads — there are none.
- **Stale events never overwrite newer state.** With `--entity-field`
  and `--sequence-field`, a new event whose sequence is not greater
  than the highest already claimed for that entity is
  `STALE_SEQUENCE` (exit 2): ack it, never apply it.
- **A missing ledger is an error, not a fresh start.** `claim` fails
  closed if the ledger does not exist, so a typo'd path or unmounted
  volume cannot silently erase dedupe memory. Run `init` first, or
  pass `--create` explicitly for first use.

## The flow

```text
delivery arrives
  -> verify-signature   (raw bytes, secret from env, replay window)
  -> claim              (source + idempotency key + payload hash)
       CLAIMED / RETRY_CLAIMED  -> do the side effect
            success -> complete --claim-token <token>
            failure -> fail --claim-token <token> --error "<class>"
       DUPLICATE_DONE / IN_PROGRESS / NOT_DUE / STALE_SEQUENCE
                                              -> ack 200, do nothing
       CONFLICT / DEAD / SIGNATURE_REJECTED   -> ack or 4xx per provider
                                                 policy, alert a human
  -> sweep              (scheduled: expired leases become retryable)
  -> report             (scheduled: duplicates, conflicts, dead letters)
```

Ack duplicates with success so the provider stops retrying; the duplicate
was already handled. Never ack a conflict as success without alerting:
someone is reusing keys.

## Commands

All commands print JSON (except `report --format markdown`) and follow
the exit-code contract above. `--now` injects a clock for testing.

```bash
# one-time
python3 scripts/webhook_guard.py init --ledger guard-ledger.json

# 1. verify (secret only ever via environment variable name)
WEBHOOK_SECRET=... python3 scripts/webhook_guard.py verify-signature \
  --payload raw-body.json --signature "$HEADER_SIGNATURE" \
  --secret-env WEBHOOK_SECRET \
  --signed-format timestamp_dot_payload --timestamp "$HEADER_TIMESTAMP"

# 2. claim before any side effect
python3 scripts/webhook_guard.py claim --ledger guard-ledger.json \
  --source billing --payload raw-body.json --key-field id \
  --event-field type --lease-seconds 300 --max-attempts 5
# -> {"decision": "CLAIMED", "entry_id": "...", "claim_token": "...", ...}

# 3a. success
python3 scripts/webhook_guard.py complete --ledger guard-ledger.json \
  --entry-id <entry_id> --claim-token <claim_token>

# 3b. failure: deterministic exponential backoff + jitter, then dead
python3 scripts/webhook_guard.py fail --ledger guard-ledger.json \
  --entry-id <entry_id> --claim-token <claim_token> \
  --error "downstream timeout" --max-attempts 5

# scheduled housekeeping and reporting
python3 scripts/webhook_guard.py sweep --ledger guard-ledger.json
python3 scripts/webhook_guard.py list-due --ledger guard-ledger.json
# entries whose retry is due or whose lease expired; replay them from
# the provider dashboard (payloads are never stored)
python3 scripts/webhook_guard.py report --ledger guard-ledger.json \
  --format markdown
python3 scripts/webhook_guard.py export-dead --ledger guard-ledger.json
python3 scripts/webhook_guard.py prune-done --ledger guard-ledger.json \
  --older-than-days 90 --yes
```

Key options:

- `--key <value>` when the key arrives in a header; `--key-field a.b.c`
  when it is inside the payload (nested paths and list indexes work);
  `--allow-content-key` only when the provider sends no id at all.
- `--source` namespaces keys per provider/system, so the same event id
  from two providers never collides.
- `--entity-field` + `--sequence-field` enable the ordering guard for
  entities with monotonic versions (invoice, order, subscription).
  Sequence is reserved at claim time; a retry of an older event after a
  newer one was claimed returns a `warning` to check before applying.
- `--key-env` / `--claim-token-env` keep keys and claim tokens out of
  process listings; prefer them over argv in production.
- The attempt budget is stored in the entry at claim time, so `fail`
  and `sweep` apply the same policy even if their flags differ.
- `--lease-seconds` must exceed worst-case processing time; too short a
  lease lets a second worker take over while the first still runs (the
  fencing token then rejects the first worker's completion, but its side
  effect may already have happened — size the lease honestly).
- `--max-attempts` and backoff (`--backoff-base`, `--backoff-cap`) bound
  retries. Jitter is deterministic per entry, so schedules are
  reproducible in tests and post-mortems.

## What the ledger holds (and never holds)

Per entry: source, event type, SHA-256 of the key, SHA-256 of the
canonical payload, status (`processing`/`done`/`failed`/`dead`),
attempts, generation, lease and retry times, duplicate/conflict hit
counts, and a sanitized last error (common secret shapes, bearer/basic
auth, card-like numbers, and emails are redacted and truncated; still
pass an error class, not a raw response body). It never holds the
payload, the raw key, customer data, or secrets. Key hashes are salted
per ledger, which defeats precomputed lookup, but a leaked ledger can
still confirm guesses for low-entropy ids — treat it as internal, back
it up, and redact before sharing outside the team.

Writes are atomic (temp file + rename + fsync) under an advisory file
lock (`fcntl` on POSIX, `msvcrt` on Windows; no lock primitive means
the gate refuses to run), so concurrent deliveries on one host
serialize instead of racing. A corrupt ledger fails closed and is
never overwritten. Each claim rewrites the ledger, so this design
suits low-to-moderate volume (thousands of entries); beyond that, move
the same state machine to a database as `docs/protocol.md` maps.

## Reporting honestly

`report` shows total deliveries seen (the real denominator), totals by
status and source, duplicate hits skipped with their rate,
conflict hits blocked, entries retried, expired leases, the oldest open
entry, and terminal success as `done / (done + dead)` with its
denominator and a 95% Wilson interval. Under 20 terminal entries it
warns that the rate is indicative, not proof. Quote the denominator
whenever you quote the rate: "3 duplicates skipped" means little without
"of 412 deliveries".

## Wiring it into real automations

- `templates/automation-wiring-checklist.md` — step-by-step wiring for
  Make/n8n/custom receivers, including where the raw body must be
  captured and how each decision maps to an HTTP response.
- `templates/incident-runbook.md` — what to do on CONFLICT, DEAD, a
  duplicate spike, or a signature-failure spike.
- `templates/acceptance-tests.md` — the duplicate/replay/conflict drills
  to run before go-live and after any receiver change.
- `docs/protocol.md` — state machine, fencing, backoff math, retention
  sizing, and the multi-host boundary of this design.
- `examples/` — a sample payload and a worked command sequence with
  expected decisions.

## Boundaries

- Single-host ledger. Multiple receiver hosts need the same state
  machine in a shared store (database unique constraint on
  source+key_hash); `docs/protocol.md` maps each rule to that design.
  Do not share the JSON file over a network filesystem and call it
  distributed locking.
- Exactly-once delivery does not exist; this gate makes processing
  effectively-once for side effects that start after a claim. A crash
  between the side effect and `complete` still needs the downstream
  system to accept its own idempotency key — pass the entry id through.
- Signature verification covers HMAC-SHA256 (hex or base64, raw or
  `timestamp.payload`; secret issued as UTF-8, hex, or base64 via
  `--secret-encoding`). Without a provider timestamp there is no
  signature-layer replay window — the tool warns, and the ledger is
  the only replay defense. Providers using asymmetric signatures need
  their SDK check first; the claim ledger still applies unchanged.
