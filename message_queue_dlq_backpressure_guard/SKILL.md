---
name: message-queue-dlq-backpressure-guard
description: Gate a message-queue deploy or config change offline by auditing a normalized JSON export of queues and consumers (SQS/Kafka/RabbitMQ/Pub/Sub-agnostic) with deterministic math, fail-closed — visibility/ack timeout vs processing-time p50/p95/p99/max (timeout <= p99 means duplicate delivery; heartbeat mitigates only with interval <= timeout/3), poison-message budget (max receives x timeout + retry delay vs retention and an absolute time-to-DLQ cap, message expiring before the DLQ), missing DLQ, DLQ name collisions, DLQ retention/alarm threshold/redrive rate-limit and fix-confirmation, effective retry backoff (cap-aware) with jitter, excessive attempts and failure-rate amplification, arrival rate vs honest consumer capacity (instances x concurrency, batch counted only when batch_processing is parallel, service time max(p50, percentile mean lower bound) so skew cannot overstate throughput, FIFO capacity capped at partitions/service for all downstream math) with headroom, lag growth per hour, backlog drain time, autoscaling ceilings summed across fleets and min/current/max consistency, whole-batch redelivery, prefetch vs downstream capacity (aggregated across fleets sharing one downstream) and prefetch visibility risk, FIFO ordering (parallel in-batch processing breaks it), parallelism vs partitions and head-of-line ceilings, extreme max/p99 tail skew, present-but-null nested objects rejected fail-closed (only dlq/heartbeat and named scalars are nullable), dedup window vs producer retry window on any queue, idempotency key source for at-least-once, message size vs queue limit, retention vs max consumer downtime, encryption flags (never waivable), stale/future exports, a policy expected_environment pin (environment is otherwise self-declared), missing critical evidence costing the clean PASS, unknown/missing fields, plausibility caps so hostile magnitudes are clean input errors (never a hang, traceback or Infinity), policy hard floors the policy cannot weaken, audited expiring waivers scoped to queue and (for consumer-level rules) consumer that never yield a clean PASS, honest denominators including structural validation and skipped checks, a canonical CI fingerprint (generated_at excluded, waivers and raw+effective policy included so weakening cannot collide with compliance), a structurally masked shareable report (names incl. repr-escaped forms, unknown-field/waiver-rule names, waiver people/reasons, fingerprint replaced with "masked"; single-pass at fleet scale), and a prioritized remediation plan. Offline, read-only, no API keys, no network.
version: 2.1.1
---

# Message Queue DLQ & Backpressure Guard

Use this skill before shipping a queue/consumer config change (or on a
schedule against a fresh export): given a normalized JSON export of queues
and consumers, it decides whether the setup survives production failure
modes — poison messages, duplicate delivery, retry storms, lag that grows
forever, redrive floods — using arithmetic, not lint. It never connects to
a broker, never sends a message, and never writes a file. The export schema
is defined in `docs/protocol.md`; `template` emits a healthy example that
passes `check`.

## The hard gate: what is never done

- **No verdict on hostile or malformed input.** `check`/`plan` exit `0` is
  PASS, `2` is PASS_WITH_WARNINGS (including any waived finding — never a
  clean PASS), `3` is FAIL, `1` means the gate itself failed: invalid JSON,
  duplicate keys, NaN/Infinity, huge integers, nesting over 100 levels, lone
  surrogates, invalid UTF-8, input over 5 MB, wrong types/ranges (including
  hostile list/dict values in policy and waiver fields), unknown
  policy keys, `null` policy values, and CLI usage errors (never argparse's
  default `2`) — all as a clean error with no traceback. A nested object
  present but `null` (`retry`, `processing_time_seconds`, `autoscaling`,
  `idempotency`, `dlq.alarm`, `dlq.redrive`, top-level `queues`/`consumers`)
  is a type error, never a skipped check: only `dlq`, `heartbeat`, and the
  named nullable scalars (`max_receive_count`, `dedup_window_seconds`,
  alarm threshold, redrive rate, heartbeat interval, idempotency
  `key_source`) may be `null`, and uncomputable capacity always costs the
  clean PASS. Plausibility caps
  (rates, durations, counts, attempts, processing times, name lengths, queue/
  consumer counts) make extreme magnitudes clean input errors, retry-delay
  math is closed-form with saturation, and output is always strict JSON
  (never `Infinity`/`NaN`). `schema_version` must be the integer `1`
  (`true` is rejected); timestamps must carry a time and UTC offset
  (date-only/naive values are rejected, never assumed UTC).
- **Unknown/missing data fails closed.** An unknown field anywhere, or a
  missing required field, is a FAIL finding, never silently ignored.
  Structural validation counts in `checks_run`; dependent checks that cannot
  run (uncomputable capacity, ghost consumers referencing unknown queues —
  whose queue-independent fields are still audited) count in
  `checks_skipped_missing_data`. Missing *critical evidence* (peak rate,
  backlog, max downtime, FIFO partitions, failure rate when retries exist,
  downstream concurrency, producer retry window beside a dedup window) is a
  `missing-evidence` warning: a thin export cannot earn a clean PASS.
- **Timeout vs percentiles is arithmetic.** Visibility/ack timeout
  `<= p99` processing time FAILs (at least 1% of messages redeliver while
  still processing). A heartbeat/lease extension mitigates to a warning
  only when `interval * 3 <= timeout`; a slower heartbeat does not mitigate
  and is itself flagged. Timeout below `visibility_safety_factor x p99`
  (default 1.5x) or at/below observed `max` warns. Non-monotonic
  percentiles FAIL.
- **Poison must reach the DLQ before it expires.** No DLQ in prod FAILs
  (hard floor). `max_receive_count: null` with a DLQ FAILs (poison never
  quarantines). Poison budget `max_receive x timeout + total retry delay
  >= retention` FAILs — the message expires first — and a time-to-DLQ over
  `max_time_to_dlq_hours` (default 168h) FAILs however long retention is.
  A DLQ named like a queue FAILs. DLQ retention shorter than source
  retention FAILs; missing DLQ alarm, or an enabled alarm with a `null`
  threshold, FAILs in prod; a high alarm threshold warns. Redrive with a
  `null` rate FAILs (unlimited); a `0` rate warns (redrives nothing — it is
  not unlimited); a rate above spare capacity (`capacity - arrival`) FAILs;
  redrive without fix-confirmation warns.
- **Capacity is computed, not asserted — and never overstated.** Per
  consumer: `instances x concurrency / effective service time`, where the
  batch size multiplies slots **only** when `batch_processing: "parallel"`
  is declared (default `sequential`: most consumers process batch items one
  at a time), and effective service time is
  `max(p50, 0.45*p50 + 0.04*p95 + 0.01*p99)` — a mean lower bound, so a
  skewed tail (p50 0.01s, p99 60s) cannot inflate throughput; heavy skew
  warns, as does an extreme max tail behind flat percentiles
  (`max >= 10x p99`). Summed per queue, and on FIFO queues capped at
  `partitions / effective service time` for **all** downstream math
  (utilization, lag, peak, drain, autoscaling ceiling, retry
  amplification, redrive spare capacity, reported metrics): 100 slots on a
  1-partition stream deliver 1 message per service time, not 100. Capacity below sustained arrival FAILs
  (hard floor) with lag growth `(arrival - capacity) x 3600`
  messages/hour. Utilization above `1 - min_headroom_ratio` warns (FAILs
  at >= 95%). Peak below sustained arrival warns (inconsistent metrics);
  peak above capacity FAILs unless the stated backlog drains within
  `max_drain_hours`; drain time is `backlog / (capacity - arrival)` and
  "never" when capacity <= arrival. The autoscaling ceiling is the
  **summed** ceiling across all fleets on the queue (disabled fleets count
  at current size, FIFO cap applies), compared once per queue against
  `arrival / (1 - headroom)`; below it FAILs, and `min <= current <= max`
  violations FAIL. Retry-amplified load `arrival x (1 + failure_rate x (attempts-1))`
  is checked against capacity and headroom.
- **Retries must back off with jitter.** The *effective* first delay is
  `min(initial_delay, max_delay)`: `backoff: none`, zero initial delay, or
  `max_delay_seconds: 0` with `max_attempts > 1` FAILs; `max_delay` below
  `initial_delay` warns. Fixed backoff and missing jitter warn (thundering
  herd); total retry delay at/above retention or over the time-to-DLQ
  budget FAILs; `max_attempts` over 20 warns, over 100 FAILs.
- **Batch and prefetch traps.** `batch_size > 1` without partial-batch
  failure reporting warns (FAILs at batch >= 10): one bad message
  redelivers the whole batch. `max_in_flight` above downstream concurrency
  FAILs; `downstream_max_concurrency` is the **total shared** downstream
  capacity (declare the same total on each consumer), so the combined
  `max_in_flight` across fleets on a queue above it also FAILs
  (`prefetch-shared-downstream`). Prefetch waves
  (`ceil(in_flight / slots)` x p95) that push the last message past the
  visibility timeout FAIL.
- **Ordering is a throughput ceiling.** `ordering_required` on a non-FIFO
  queue FAILs (hard floor). Parallel in-batch processing on a FIFO queue
  FAILs (it breaks ordering); total parallel slots beyond the partition
  count warn (extra slots cannot run on an ordered stream, however many
  consumer fleets exist). FIFO ceiling is `partitions / effective service
  time` (head-of-line: one in flight per partition); arrival above it
  FAILs no matter how many consumers exist, and the ceiling caps the
  effective capacity used everywhere else (see capacity above). Dedup vs producer retry window
  is checked on **every** queue declaring either side, not only FIFO:
  dedup shorter than the retry window FAILs, missing dedup warns (FAILs
  under an `exactly_once` claim). At-least-once without consumer
  idempotency FAILs in prod; idempotency enabled with an empty/missing
  `key_source` warns (FAILs for `exactly_once`); an `exactly_once` claim
  without dedup covering the retry window + idempotency with a key source
  FAILs.
- **Size, retention, encryption, freshness, environment.** Producer max
  message size over the queue limit FAILs (warns over 90%). Retention below
  max consumer downtime FAILs (warns under 2x). Encryption at rest/in
  transit off FAILs in prod and can never be waived. A stale export (older
  than `max_export_age_hours`, default 24) or a `generated_at` more than 5
  minutes in the future FAILs. The export's `environment` is
  **self-declared** unless the policy pins `expected_environment`: a
  mismatch FAILs (hard floor), and a `prod` pin forces prod severities, so
  relabeling a prod export `staging` cannot downgrade findings. Pin it in
  CI (the templates do).
- **Policy tightens, never weakens.** Hard floors: export age <= 168h,
  headroom >= 10%, visibility safety factor >= 1.0, drain budget <= 72h,
  DLQ alarm threshold cap <= 1000, waiver lifetime <= 90 days, and
  `require_dlq`/`require_encryption` cannot be disabled in prod (a prod
  environment pin counts as prod), and `max_time_to_dlq_hours` <= 2160. A
  weakening attempt is a FAIL finding and the value is clamped to the
  floor for evaluation.
- **Waivers are audited and expiring.** A waiver needs rule + queue scope,
  approver != requester (compared NFKC-folded, stripped, case-folded, and
  stripped of zero-width/format characters, so `"lead-a "` or a
  zero-width-suffixed `"lead-a"` cannot approve `"Lead-A"`), a real reason,
  and an expiry inside the cap. Consumer-level rules (retry, visibility,
  prefetch, idempotency, autoscaling consistency, …) additionally require a
  `consumer` scope — `consumer: null` never blanket-waives a fleet.
  Queue-level rules include the summed `autoscaling-ceiling` and
  `prefetch-shared-downstream` (waive with `consumer: null`). Global rules
  (`stale-export`, `future-export`) require `queue: null` and are waivable
  that way. Invalid waivers FAIL and are not applied; unused waivers warn;
  neither can itself be waived. Hard-floor rules (`no-dlq`,
  `visibility-timeout-duplicate`, `capacity-below-arrival`,
  `ordering-not-fifo`, `encryption-*-off`, `environment-mismatch`,
  `unknown-field`, `missing-field`, structural duplicates,
  `policy-weakening`, `waiver-invalid`, `waiver-unused`) can never be
  waived. Any waived finding caps the verdict at PASS_WITH_WARNINGS.
- **Shareable evidence.** `--masked` structurally pseudonymizes
  queue/consumer/DLQ names (`queue-001`, …) in raw, repr-escaped and
  JSON-escaped forms (a name with a backslash/newline/tab cannot leak
  through `!r` message embedding), redacts unknown-field and unknown
  waiver-rule names, pseudonymizes waiver approver/requester
  (`person-001`, …) and waiver reasons (redacted), and replaces the
  fingerprint with "masked" (its value would let a holder confirm a
  guessed configuration); field-aware single-pass masking never corrupts
  severities and stays fast
  at 1,000-queue scale, and masked input errors withhold name-bearing
  detail. The fingerprint is a canonical, order-insensitive SHA-256 of
  export + raw policy + effective (clamped) policy + waivers for CI
  pinning — `generated_at` is excluded (re-exporting the same config is
  the same config), waivers are included (they change the verdict), and a
  policy-weakening attempt cannot collide with the compliant floor value. Output is JSON
  or Markdown (`--format md`, user names escaped against pipe/newline
  injection), always with per-queue math (arrival, capacity, utilization,
  lag/hour, drain hours, poison budget) and a prioritized remediation
  plan.

## Usage

```bash
python3 scripts/message_queue_guard.py template > export.json   # healthy example
python3 scripts/message_queue_guard.py template --policy > policy.json
python3 scripts/message_queue_guard.py check export.json --policy policy.json
python3 scripts/message_queue_guard.py check export.json --format md --masked
python3 scripts/message_queue_guard.py plan export.json          # remediation plan
python3 scripts/message_queue_guard.py explain capacity-below-arrival
```

`--now <ISO-8601>` pins "now" for deterministic CI/tests (staleness and
waiver expiry). See `examples/walkthrough.md` for a worked healthy/failing
pair and `templates/ci-workflow.yml` for a CI gate.

## Limits

The guard audits the export you give it; it cannot verify the export
matches the live broker, `environment` is self-declared unless the policy
pins `expected_environment`, and capacity math trusts the declared
percentiles and `batch_processing` mode (garbage metrics, garbage
verdict). It is read-only and offline by design: no broker APIs, no
credentials, no network.
