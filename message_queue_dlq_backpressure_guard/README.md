# Message Queue DLQ & Backpressure Guard

Offline, read-only, stdlib-only Python gate for message-queue deploys and
config changes. Feed it a normalized JSON export of your queues and consumers
(SQS/Kafka/RabbitMQ/Pub/Sub-agnostic — schema in `docs/protocol.md`) and it
fails the change on deterministic math, not vibes:

- visibility/ack timeout vs processing p99 (duplicate delivery), heartbeat margins
- poison-message budget vs retention; missing DLQ; DLQ retention/alarm/redrive
- effective (cap-aware) retry backoff/jitter, excessive attempts, failure-rate amplification
- arrival vs honest capacity (batch only when declared parallel; skew-aware service time; FIFO capped at partitions/service for all downstream math), headroom, lag growth/hour, backlog drain time, autoscaling ceilings summed across fleets + consistency
- whole-batch redelivery, prefetch vs downstream capacity (aggregated across fleets sharing one downstream) and visibility risk
- FIFO ordering vs parallelism + head-of-line ceilings, dedup windows on any queue, idempotency key source
- message size, retention vs downtime, encryption (never waivable), stale/future exports, environment pin, missing critical evidence
- policy hard floors, scoped audited expiring waivers, structurally masked reports, CI fingerprint

## Quick start

```bash
python3 scripts/message_queue_guard.py template > export.json   # healthy example
python3 scripts/message_queue_guard.py check export.json        # exit 0 PASS
python3 scripts/message_queue_guard.py check examples/failing.json \
    --now 2026-12-20T12:30:00Z --format md                      # exit 3 FAIL
python3 scripts/message_queue_guard.py plan export.json
python3 scripts/message_queue_guard.py explain capacity-below-arrival
```

Exit codes: `0` PASS · `2` PASS_WITH_WARNINGS (incl. waived) · `3` FAIL ·
`1` input/usage error (hostile JSON included, never a traceback).

## Layout

- `SKILL.md` — agent-facing instructions and the hard gate
- `docs/protocol.md` — export schema, math, policy, waivers
- `scripts/message_queue_guard.py` — the whole tool, one file, stdlib only
- `examples/` — healthy + failing exports and a walkthrough
- `templates/` — policy template and a CI workflow
- `tests/` — 200 stdlib tests: `python3 -m unittest discover -s tests`

No network, no API keys, no broker connection, no writes. MIT licensed.
