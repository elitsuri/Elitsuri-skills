# Protocol: state machine, fencing, backoff, retention

## States and transitions

```text
                 claim (new key)
        ─────────────────────────────► processing
                                          │   │
                       complete (token) ──┘   └── fail (token)
                                          ▼            │
                                         done          ▼
                                              attempts < max?
                                               │           │
                                              yes          no
                                               ▼           ▼
                                            failed       dead
                                               │
                              claim when due ──┘ (attempts + 1)
        processing + lease expired ──claim──► processing
                              (attempts + 1, generation + 1, new token)
        processing + lease expired ──sweep──► failed (due now) or dead
```

Terminal states are `done` and `dead`. A delivery for a `done` entry is
`DUPLICATE_DONE` (skip, ack success). A delivery for a `dead` entry is
`DEAD` (block, human review). Neither ever reprocesses automatically.

## Decisions and exit codes

| Decision | Exit | Receiver action |
| --- | --- | --- |
| `CLAIMED`, `RETRY_CLAIMED` | 0 | Run the side effect, then complete/fail with the token |
| `DUPLICATE_DONE` | 2 | Ack 200, do nothing |
| `IN_PROGRESS` | 2 | Ack 200 (or 409 if the provider retries usefully), do nothing |
| `NOT_DUE` | 2 | Ack 200; the retry schedule owns the next attempt |
| `STALE_SEQUENCE` | 2 | Ack 200; a newer sequence already claimed; never apply |
| `CONFLICT` | 3 | Alert a human; never process; do not ack as handled |
| `DEAD` | 3 | Alert a human; manual review from `export-dead` |
| `SIGNATURE_REJECTED` | 3 | Reject (401/403); alert on spikes |
| `ERROR` | 1 | Fail closed; process nothing; fix the gate |

## Identity: source + key + payload hash

An entry is identified by `HMAC-SHA256(ledger_salt, source || NUL || key)`,
truncated to 32 hex chars as the entry id, with the full salted key
hash stored for audit.
The payload hash is SHA-256 over canonical JSON (sorted keys, compact
separators, UTF-8), so key ordering and whitespace in the delivery do
not create false conflicts, while any value change does.

Key choice, in order of preference:

1. The provider's event id (`--key-field id` or a header via `--key`).
2. A business id that is unique per intended effect (invoice id +
   action), when the provider id is per-delivery rather than per-event.
3. Content hash (`--allow-content-key`) only when nothing else exists,
   accepting that legitimately identical events collapse into one.

## Leases and fencing

A claim grants a lease (`--lease-seconds`, default 300) and a random
claim token; only the token's hash is stored. `complete` and `fail`
require the current token. When a lease expires, the next claim (or a
sweep) takes over: attempts and generation increment and a new token is
issued, which fences the previous worker out — its completion is
rejected even if it wakes up later.

Fencing protects bookkeeping, not a side effect already performed. Size
the lease above worst-case processing time, and pass the entry id to
downstream systems as their idempotency key so a crash between effect
and `complete` is still safe on retry.

## Backoff

On `fail`, the retry delay is
`min(cap + base, min(cap, base * 2^(attempt-1)) + jitter)` seconds,
where jitter is derived deterministically from the entry id
(`0..base`). Defaults: base 60, cap 3600. Deterministic jitter spreads
retries across entries without making schedules unreproducible in tests
or post-mortems. When attempts reach `--max-attempts`, the entry goes
`dead` instead of scheduling another retry.

## Signature verification

HMAC-SHA256 over the raw request bytes, or over `timestamp + "." + raw`
for providers that sign that way. Signatures may be hex (optionally
`sha256=`-prefixed) or base64. Comparison is constant-time. When a
timestamp is supplied, it must be within `--tolerance-seconds`
(default 300) of now in either direction; outside that window the
delivery is rejected as a replay even if the signature matches. The
secret is read only from the environment variable named by
`--secret-env`, never from argv, files, or the ledger.

Verify on raw bytes before JSON parsing. If the platform (Make, n8n, a
framework) only exposes parsed JSON, signature verification must happen
at the edge that still has the raw body; see the wiring checklist.

## Ordering guard

With `--entity-field` and `--sequence-field`, the ledger tracks the
highest sequence claimed per (source, entity). A new event at or below
that mark is `STALE_SEQUENCE` and creates no entry. The sequence is
reserved at claim time, before processing completes, so concurrent
deliveries cannot both pass. A retry of an older event after a newer
sequence was claimed is allowed (it was already accepted once) but
returns a `warning`; check whether applying it would regress state.
Sequences must be integers; providers that version with timestamps can
map them to epoch integers.

## Retry ownership: pick one driver

After `fail`, exactly one mechanism must drive the next attempt:

- **Provider-driven:** answer the delivery with HTTP 5xx so the
  provider retries on its schedule. The guard answers `NOT_DUE` until
  backoff elapses, then `RETRY_CLAIMED`.
- **Scheduler-driven:** answer 200, run `list-due` on a schedule, and
  replay due entries from the provider dashboard.

Acking 200 with no scheduler, or 5xx plus a scheduler, both break the
retry loop (lost retries or double-driving). `sweep` only converts
expired leases to retryable; `list-due` is what surfaces work.

## Throughput boundary

Every claim rewrites the whole JSON ledger under lock: O(entries) per
delivery. That is fine for thousands of entries and low-to-moderate
rates, and keeps the ledger diffable. Past roughly ten thousand
entries or sustained multi-delivery-per-second traffic, move to the
database design below and prune `done` entries on retention schedule.
`dead` entries leave only via audited `requeue-dead`; `failed` entries
resolve by retry or exhaustion.

## Retention sizing

`done` entries are the dedupe memory. Prune them only after the longest
window in which the provider might redeliver or an attacker might
replay: provider retry schedules (often hours to days), plus dispute and
audit needs. 30 days is a floor for low-value events; 90 days suits
billing. `prune-done` refuses to run without `--yes` for exactly this
reason. `dead` and `failed` entries are never pruned by this tool.

## Concurrency and scaling boundary

On one host, an advisory file lock serializes claim/complete/fail and
writes are atomic (temp + fsync + rename). A corrupt ledger fails closed
and is left untouched for forensics.

For multiple receiver hosts, keep the same rules in a shared store:

- Unique constraint on `(source, key_hash)`; insert-or-conflict is the
  claim.
- `payload_hash` comparison on conflict gives `CONFLICT` vs duplicate.
- Lease expiry + generation compare-and-swap gives fencing.
- Status, attempts, next_retry_at columns carry the state machine.

Do not put the JSON ledger on a network filesystem and rely on its
locking across hosts.

## Privacy

The ledger contains hashes, timestamps, counts, source/event labels,
and a sanitized error string (bearer tokens, key-shaped strings,
`key=value` secrets, emails, and long hex are redacted; 240 chars max).
Key hashes are salted per ledger, defeating precomputed lookup, but a
leaked ledger can still confirm guesses for low-entropy ids: treat it
as internal, back it up, redact before external sharing. Payloads stay
in the provider dashboard, which is also where manual replays start.
