# Protocol: normalized queue/consumer export

The guard audits one JSON document. It is broker-agnostic: map SQS, Kafka,
RabbitMQ, Pub/Sub, etc. onto this schema in your exporter (a few dozen lines
against your IaC state or broker admin API). Unknown fields FAIL the audit
(fail closed) and missing required fields FAIL it too, with dependent checks
counted as skipped in the report summary.

## Export

```jsonc
{
  "schema_version": 1,                    // required, must be 1
  "generated_at": "2026-12-20T12:00:00Z", // required, ISO-8601 with time + UTC offset
                                          // (date-only/naive rejected); >5min future FAILs
  "environment": "prod",                  // required: prod|staging|dev|test.
                                          // Self-declared unless policy pins
                                          // expected_environment (pin it in CI)
  "queues": [ /* Queue, at least one */ ],
  "consumers": [ /* Consumer */ ]
}
```

### Queue

| Field | Type | Req | Meaning |
|---|---|---|---|
| `name` | string | ✓ | Unique queue name. |
| `provider` | `sqs\|kafka\|rabbitmq\|pubsub\|other` | | Informational. |
| `fifo` | bool | ✓ | Ordered/FIFO semantics (SQS FIFO, single-partition log, …). |
| `ordering_required` | bool | ✓ | Business logic requires ordering. |
| `partitions` | int ≥ 1 | | Parallel ordered streams (message groups / partitions). Default 1. |
| `visibility_timeout_seconds` | number > 0 | ✓ | Visibility/ack/lease timeout. |
| `message_retention_seconds` | number > 0 | ✓ | How long an unconsumed message survives. |
| `max_message_size_bytes` | int ≥ 1 | ✓ | Queue-side size limit. |
| `producer_max_message_size_bytes` | int ≥ 0 | ✓ | Largest message producers actually send. |
| `max_receive_count` | int ≥ 1 or `null` | ✓ | Receives before DLQ. `null` = unbounded (poison never quarantines). |
| `dlq` | object or `null` | ✓ | Dead-letter queue, see below. `null` FAILs in prod. |
| `encryption_at_rest` | bool | ✓ | |
| `encryption_in_transit` | bool | ✓ | |
| `delivery_guarantee` | `at_least_once\|at_most_once\|exactly_once` | ✓ | Claimed guarantee; claims need evidence. |
| `arrival_rate_per_second` | number ≥ 0 | ✓ | Sustained arrival rate. |
| `peak_arrival_rate_per_second` | number ≥ 0 | | Peak arrival rate (must be ≥ sustained). Missing = `missing-evidence` warning. |
| `backlog_messages` | int ≥ 0 | | Current/stated backlog for drain math. Missing = `missing-evidence` warning. |
| `max_consumer_downtime_seconds` | number ≥ 0 | | Longest plausible consumer outage / SLO. Missing = `missing-evidence` warning. |
| `dedup_window_seconds` | number ≥ 0 or `null` | | Broker dedup window. Checked against the producer retry window on **any** queue declaring either side, not only FIFO. |
| `producer_retry_window_seconds` | number ≥ 0 | | Longest horizon over which a producer may retry a send. |

`dlq`: `{name, retention_seconds, alarm:{enabled, threshold_messages},
redrive:{enabled, max_messages_per_second (null = unlimited, 0 = redrives
nothing), requires_fix_confirmation}}` — all fields required when `dlq` is
present, and `alarm`/`redrive` present but `null` is a type error (exit 1),
never a skipped check. The only legitimately nullable fields in the whole
export are `dlq`, `heartbeat`, `max_receive_count`, `dedup_window_seconds`,
`alarm.threshold_messages`, `redrive.max_messages_per_second`,
`heartbeat.interval_seconds`, and `idempotency.key_source`; every other
present-but-`null` field (including top-level `queues`/`consumers` and the
consumer objects `processing_time_seconds`, `retry`, `idempotency`,
`autoscaling`) is an input error. Missing keys are different: they earn
`missing-field` FAIL findings. The DLQ name must not collide with any queue name; an enabled
alarm with `threshold_messages: null` FAILs in prod.

Plausibility caps (input error, exit 1, beyond these): rates ≤ 1e9/s,
durations ≤ 100 years, processing percentiles within [1µs, 7d],
concurrency/batch/instances/partitions ≤ 1e6, `max_attempts` ≤ 1e6,
`max_receive_count` ≤ 1e7, backlog ≤ 1e15, names ≤ 256 chars, ≤ 10000
queues/consumers. Hostile magnitudes are clean errors — never a hang,
traceback, or `Infinity` in the output (always strict JSON).

### Consumer

| Field | Type | Req | Meaning |
|---|---|---|---|
| `name` | string | ✓ | Unique consumer name. |
| `queue` | string | ✓ | Name of the queue it consumes. |
| `concurrency` | int ≥ 1 | ✓ | Parallel workers per instance. |
| `batch_size` | int ≥ 1 | ✓ | Messages per batch. |
| `batch_processing` | `parallel\|sequential` | | How batch items are processed within a worker slot. **Default `sequential`** — the batch multiplier applies to capacity only when `parallel` is declared. Parallel batches on a FIFO queue FAIL (ordering). |
| `partial_batch_failure` | bool | ✓ | Per-item failure reporting (vs whole-batch redelivery). |
| `processing_time_seconds` | `{p50,p95,p99,max}` > 0 | ✓ | Observed per-message processing percentiles; must be monotonic. |
| `heartbeat` | `null` or `{enabled, interval_seconds}` | ✓ | Visibility/lease extension heartbeat. |
| `max_in_flight` | int ≥ 1 | ✓ | Prefetch / max unacked messages held by this consumer fleet. |
| `downstream_max_concurrency` | int ≥ 1 | | **Total shared** capacity of the dependency consumers call — declare the same total on each consumer, not a per-fleet allocation; combined `max_in_flight` across fleets is checked against it. Missing = `missing-evidence` warning. |
| `failure_rate` | 0–1 | | Fraction of attempts that fail (retry amplification math). Missing while `max_attempts > 1` = `missing-evidence` warning. |
| `retry` | object | ✓ | `{max_attempts, backoff: none\|fixed\|exponential, initial_delay_seconds, max_delay_seconds, jitter}` — all required. |
| `idempotency` | object | ✓ | `{enabled, key_source?}`. |
| `autoscaling` | object | ✓ | `{enabled, min_instances, max_instances, current_instances}` — all required. `current_instances` drives capacity; `max_instances` drives the ceiling check. |

## Math (deterministic, shown in every report)

- **Capacity** per consumer = `parallel slots / effective service time`,
  summed over the queue's consumers. Parallel slots =
  `current_instances × concurrency`, times `batch_size` **only** when
  `batch_processing: "parallel"` (default sequential). Effective service
  time = `max(p50, 0.45·p50 + 0.04·p95 + 0.01·p99)` — a percentile mean
  lower bound, so skewed tails cannot overstate throughput (heavy skew
  warns, as does an extreme tail `max ≥ 10×p99` behind flat percentiles).
  On FIFO queues the summed capacity is then **capped at the FIFO
  ceiling** (`partitions / worst effective service time`), and that
  effective capacity drives every downstream computation: utilization,
  lag, peak, drain, autoscaling ceiling, retry amplification, redrive
  spare capacity, and the reported metrics. Uncomputable capacity always
  costs the clean PASS (`missing-evidence`).
- **Utilization** = `arrival / capacity`; **lag growth/hour** =
  `max(0, arrival − capacity) × 3600`; **drain hours** =
  `backlog / (capacity − arrival) / 3600` ("never" if capacity ≤ arrival).
- **Poison budget** = `max_receive_count × visibility_timeout + total retry delay`
  (worst consumer), compared against retention **and** the absolute
  `max_time_to_dlq_hours` budget.
- **Retry delay**: exponential `min(cap, initial × 2^i)`, fixed `min(cap, initial)`,
  summed over `max_attempts − 1` retries in closed form (saturating only
  when the true sum is astronomically large — a tiny initial delay with
  many attempts still sums honestly, never per-attempt iteration).
  Effective first delay is `min(initial, cap)`; `max_delay: 0` is zero
  backoff.
- **Retry amplification** = `arrival × (1 + failure_rate × (max_attempts − 1))`.
- **FIFO ceiling** = `partitions / worst effective service time` (one in
  flight per ordered stream); total parallel slots beyond partitions warn.
- **Autoscaling ceiling** = sum over fleets of each fleet's capacity at
  `max_instances` (disabled fleets at current size), FIFO-capped, compared
  once per queue against `arrival / (1 − min_headroom_ratio)`.
- **Prefetch waves** = `ceil(max_in_flight / parallel slots)`;
  last message waits ≈ `(waves − 1) × p95`. Combined `max_in_flight`
  across fleets above the shared `downstream_max_concurrency` FAILs
  (`prefetch-shared-downstream`).

## Policy

Optional JSON; defaults shown. Policy may tighten but never weaken past the
hard floors — a weakening attempt is a FAIL finding and the value is clamped.

| Key | Default | Hard floor |
|---|---|---|
| `max_export_age_hours` | 24 | ≤ 168 |
| `min_headroom_ratio` | 0.3 | ≥ 0.1 |
| `visibility_safety_factor` | 1.5 | ≥ 1.0 |
| `max_drain_hours` | 4 | ≤ 72 |
| `dlq_alarm_max_threshold_messages` | 100 | ≤ 1000 |
| `max_waiver_days` | 90 | ≤ 90 |
| `require_dlq` | true | cannot be false in prod (pin counts) |
| `require_encryption` | true | cannot be false in prod (pin counts) |
| `max_time_to_dlq_hours` | 168 | ≤ 2160 |
| `expected_environment` | null | pin: mismatch FAILs; `prod` pin forces prod severities |
| `waivers` | [] | see below |

Unknown policy keys, `null` values, and wrong types are input errors (exit 1).

### Waivers

```json
{"rule": "dlq-alarm-missing", "queue": "orders", "consumer": null,
 "approver": "lead-a", "requester": "eng-b",
 "expires_at": "2027-01-15T00:00:00Z",
 "reason": "alarm migration in progress, ticket MQ-123"}
```

`consumer` is required for consumer-level rules (retry, visibility,
prefetch, idempotency, autoscaling consistency, …) — `consumer: null` never
blanket-waives every consumer; it is optional for queue-level rules, which
include the summed `autoscaling-ceiling` and `prefetch-shared-downstream`.
Global rules (`stale-export`, `future-export`) require `"queue": null`.
Approver must differ from requester after NFKC-folding, stripping,
case-folding, and removing zero-width/format characters (a
zero-width-suffixed `"lead-a"` approving `"Lead-A"` is still
self-approval), reason ≥ 10 chars, expiry in the future and within
`max_waiver_days`. Hostile waiver/policy field types (list/dict rule,
queue, approver, …) are clean `waiver-invalid` findings or input errors,
never tracebacks. Hard-floor rules
can never be waived (`no-dlq`, `visibility-timeout-duplicate`,
`capacity-below-arrival`, `ordering-not-fifo`, `encryption-*-off`,
`environment-mismatch`, `unknown-field`, `missing-field`,
duplicate-name/unknown-queue structural rules, `no-queues`,
`policy-weakening`, `waiver-invalid`, `waiver-unused`). A waived finding
caps the verdict at PASS_WITH_WARNINGS (exit 2).

## Verdicts and exit codes

`0` PASS · `2` PASS_WITH_WARNINGS (incl. waived) · `3` FAIL · `1` input/usage
error. Hostile input (duplicate keys, NaN/Infinity, huge ints, deep nesting,
lone surrogates, invalid UTF-8, > 5 MB) is exit 1 with no traceback.

The report (JSON or `--format md`, user names escaped against pipe/newline
injection) carries per-queue metrics, findings with evidence and
remediation, honest denominators (`checks_run` including structural
validation, `checks_skipped_missing_data` for checks that could not run —
uncomputable capacity, ghost consumers — plus queue/consumer/pair counts),
a prioritized remediation plan, and a canonical order-insensitive SHA-256
fingerprint of export + raw policy + effective (clamped) policy + waivers
(`generated_at` excluded: re-exporting the same config is the same config;
waivers included: they change the verdict; raw policy included: a
weakening attempt must not collide with the compliant floor value).
`--masked` structurally pseudonymizes queue/consumer/DLQ names in raw,
repr-escaped and JSON-escaped forms, redacts unknown-field and unknown
waiver-rule names, pseudonymizes waiver approver/requester and reasons,
and replaces the fingerprint with "masked", for sharing — in a single
pass that stays fast at 1,000-queue scale; masked input errors withhold name-bearing
detail. `--now` pins time for deterministic CI.

## Subcommands

- `check <export> [--policy P] [--format json|md] [--masked] [--now ISO]`
- `plan <export> [...]` — metrics + prioritized remediation plan, same exit codes.
- `template [--policy] [--now ISO]` — healthy example export (passes `check`)
  or the default policy.
- `explain [rule-id]` — rule catalogue / one rule's fix and hard-floor status.
