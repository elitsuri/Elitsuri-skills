# Walkthrough

Two exports, same two queues (`orders`, `payments-fifo`) and consumers. The
examples are pinned to 2026-12-20 so `--now` makes the runs deterministic
(the guard otherwise rejects stale exports, by design).

## Healthy: PASS (exit 0)

```bash
python3 scripts/message_queue_guard.py check examples/healthy.json \
    --now 2026-12-20T12:30:00Z --format md
```

```
# Message Queue DLQ & Backpressure Guard — PASS
- Queues/consumers: 2/2  |  checks run: 225 (skipped, missing data: 0)
- Failures: 0  |  warnings: 0  |  waived: 0

| Queue | Arrival/s | Capacity/s | Utilization | Lag growth/h | Drain (h) | Poison budget (s) |
| orders | 40 | 200 | 20.0% | 0 | 0.0125 | 614 |
| payments-fifo | 10 | 25 | 40.0% | 0 | 0.01111 | 363 |
```

Why it passes: `orders` capacity is `2 instances × 10 concurrency × 5 batch /
0.5s = 200/s` against 40/s arrival (20% utilization, peak 55/s also
covered, 7,200 backlog drains in ~45 seconds of spare capacity). The batch
multiplier counts only because the consumer declares
`batch_processing: "parallel"` (the default is sequential, which would give
40/s and fail), and the service time is `max(p50, percentile mean lower
bound)` so a skewed tail could not inflate it. Visibility
timeout 120s is far above p99 5s, with a 30s heartbeat as belt-and-braces.
Poison budget `5 receives × 120s + 14s retry delay = 614s` is far below
14-day retention, the DLQ retains as long as the source, alarms at depth 1,
and redrives at 5/s (spare capacity is 160/s) only after fix confirmation.
`payments-fifo` runs 20 partitions, so its head-of-line ceiling is
`20 / 0.4s = 50/s` against 10/s arrival, and its 3,600s dedup window covers
the 900s producer retry window.

## Failing: FAIL (exit 3, 19 failures + 2 warnings)

```bash
python3 scripts/message_queue_guard.py check examples/failing.json \
    --now 2026-12-20T12:30:00Z --format md
echo $?   # 3
```

The same system after a bad change set. Highlights, with the math the guard
shows:

- **capacity-below-arrival** — arrival raised to 260/s vs 200/s capacity:
  lag grows **216,000 messages/hour** forever; the 500,000 backlog never
  drains (**backlog-drain-too-slow**, **peak-capacity** at 320/s peak).
- **visibility-timeout-duplicate** — timeout cut to 4s, below p99 5s, and
  the heartbeat removed: ≥1% of messages redeliver mid-processing.
- **no-dlq** + unbounded `max_receive_count` — poison messages loop forever
  instead of quarantining.
- **retry-no-backoff** + **retry-amplification** — 8 attempts, no backoff,
  no jitter: failure-weighted load 296/s against 200/s capacity.
- **prefetch-exceeds-downstream** (500 in flight vs downstream cap 100) and
  **prefetch-visibility-risk** (5 waves over 100 parallel slots; last
  message waits ~8s + p95 against a 4s timeout).
- **idempotency-missing** on an at-least-once queue, **encryption-at-rest-off**,
  and **batch-whole-redelivery** (batch 5, no partial-batch reporting).
- **fifo-head-of-line-ceiling** — `payments-fifo` squeezed to 1 partition:
  ceiling 2.5/s vs 10/s arrival; more consumers cannot help. The ceiling
  also caps the queue's effective capacity at 2.5/s (not the raw 25/s of
  consumer slots), so the same queue additionally FAILs
  **capacity-below-arrival** (lag +27,000/hour), **peak-capacity**,
  **backlog-drain-too-slow**, **autoscaling-ceiling** (summed ceiling is
  still FIFO-capped), **retry-amplification**, and
  **dlq-redrive-exceeds-spare-capacity** (spare capacity is zero).
- **dedup-window-short** — dedup 120s vs producer retry window 900s: a late
  producer retry becomes a duplicate payment. Plus a
  **fifo-parallelism-exceeds-partitions** warning: 10 parallel slots on a
  1-partition ordered stream.

`plan` prints the same findings as a prioritized remediation list:

```bash
python3 scripts/message_queue_guard.py plan examples/failing.json \
    --now 2026-12-20T12:30:00Z
```

## Waivers and masking

A finding that is not a hard floor can be waived in the policy file with an
approver different from the requester (compared NFKC-folded, stripped,
case-folded, and zero-width-stripped) and an expiry inside 90 days;
consumer-level rules need a `consumer` scope (the summed
`autoscaling-ceiling` is queue-level), and the verdict is then capped at
PASS_WITH_WARNINGS (exit 2), never a clean PASS. Hard floors (`no-dlq`,
`visibility-timeout-duplicate`, `capacity-below-arrival`,
`encryption-*-off`, …) cannot be waived at all. Add `--masked` to
pseudonymize queue/consumer/DLQ names (including repr-escaped forms),
redact unknown-field names, pseudonymize waiver approver/requester and
reasons, and replace the fingerprint with "masked" before sharing a
report outside the team. Pin `expected_environment` in the policy — the
export's environment is otherwise self-declared. See `docs/protocol.md`
for the full schema, policy, and rule math, and `explain <rule-id>` for
any single rule.
