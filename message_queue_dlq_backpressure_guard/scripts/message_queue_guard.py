#!/usr/bin/env python3
"""Message Queue DLQ & Backpressure Guard.

Offline, read-only, stdlib-only audit of a normalized JSON export describing
message queues and their consumers (SQS / Kafka / RabbitMQ / Pub/Sub agnostic).
It gates a deploy or config change on deterministic math: visibility/ack
timeout vs processing-time percentiles, poison-message budget vs retention,
retry/backoff shape, arrival rate vs honest consumer capacity (batch counted
only when declared parallel; skew-aware service time),
lag growth and drain time, autoscaling ceilings, FIFO head-of-line ceilings,
dedup windows, message size, retention vs downtime, and encryption flags.

Exit codes for ``check`` / ``plan``:
    0  PASS
    2  PASS_WITH_WARNINGS (including any waived finding -- never clean PASS)
    3  FAIL
    1  input / usage error (hostile or malformed JSON, bad policy, bad CLI)

The tool never connects to a broker, never sends a message, and never writes
a file. See docs/protocol.md for the export schema.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone

VERSION = "2.1.1"
MAX_INPUT_BYTES = 5 * 1024 * 1024
MAX_DEPTH = 100
MAX_INT_DIGITS = 19
# Plausibility caps: values beyond these are input errors (exit 1), so no
# derived quantity can overflow to Infinity or hang the audit. Caps are far
# above any real broker configuration.
MAX_QUEUES = 10000
MAX_CONSUMERS = 10000
MAX_WAIVERS = 1000
MAX_NAME_CHARS = 256
MAX_RATE_PER_SECOND = 1e9
MAX_DURATION_SECONDS = 100 * 365.25 * 86400  # 100 years
MAX_PROCESSING_SECONDS = 7 * 86400
MIN_PROCESSING_SECONDS = 1e-6
MAX_COUNT = 1000000            # concurrency / batch / instances / partitions
MAX_IN_FLIGHT = 1000000000
MAX_BACKLOG = 10 ** 15
MAX_MESSAGE_BYTES = 10 ** 15
MAX_ATTEMPTS = 1000000
MAX_RECEIVE_COUNT = 10000000
RETRY_DELAY_SATURATION = 4e15  # total-retry-delay saturates here (>> any retention)
FUTURE_SKEW_SECONDS = 300      # generated_at may be at most 5 minutes ahead

# --------------------------------------------------------------------------
# Rule registry: id -> (title, remediation, hard_floor)
# hard_floor rules can never be waived.
# --------------------------------------------------------------------------
RULES = {
    "stale-export": ("Export is stale",
                     "Re-export queue/consumer config and metrics, then re-run.", False),
    "future-export": ("Export timestamp is in the future",
                      "Fix clock skew / generated_at; a future export cannot be trusted.", False),
    "unknown-field": ("Unknown field in export (fail closed)",
                      "Remove the field or upgrade the guard; unknown fields are never ignored.", True),
    "missing-field": ("Required field missing (fail closed)",
                      "Add the field to the export; missing data never silently passes.", True),
    "no-queues": ("Export contains no queues",
                  "Export at least one queue; an empty audit proves nothing.", True),
    "duplicate-queue-name": ("Duplicate queue name",
                             "Queue names must be unique in the export.", True),
    "duplicate-consumer-name": ("Duplicate consumer name",
                                "Consumer names must be unique in the export.", True),
    "consumer-unknown-queue": ("Consumer references an unknown queue",
                               "Fix the consumer.queue reference or export that queue.", True),
    "queue-no-consumer": ("Queue has no consumer",
                          "Attach a consumer or remove the queue; messages will only age out.", False),
    "inconsistent-percentiles": ("Processing-time percentiles are not monotonic",
                                 "Fix metrics: p50 <= p95 <= p99 <= max must hold.", False),
    "visibility-timeout-duplicate": (
        "Visibility/ack timeout <= p99 processing time (duplicate delivery)",
        "Raise visibility_timeout_seconds above p99 (ideally >= safety factor x p99), "
        "speed up processing, or add a valid heartbeat/lease extension.", True),
    "visibility-timeout-tight": (
        "Visibility/ack timeout is tight vs processing percentiles",
        "Raise the timeout toward the safety factor x p99, or add heartbeat extension.", False),
    "visibility-heartbeat-reliant": (
        "Timeout <= p99 but a valid heartbeat mitigates it",
        "Keep heartbeat interval well under the timeout and alarm on heartbeat failures; "
        "duplicates return the moment heartbeats stop.", False),
    "heartbeat-interval": ("Heartbeat interval too close to the visibility timeout",
                           "Heartbeat at most every timeout/3 so two missed beats still extend in time.", False),
    "no-dlq": ("Queue has no dead-letter queue",
               "Attach a DLQ so poison messages are quarantined instead of looping or vanishing.", True),
    "unbounded-receives": ("max_receive_count is null/unbounded; poison never reaches the DLQ",
                           "Set a finite max_receive_count so poison messages are quarantined.", False),
    "max-receive-too-low": ("max_receive_count leaves no retry headroom",
                            "Allow at least 3 receives so transient failures can recover before the DLQ.", False),
    "poison-budget-exceeds-retention": (
        "Poison-message budget exceeds retention (expires before reaching the DLQ)",
        "Lower max_receive_count x (timeout + retry delay) below retention, or raise retention.", False),
    "dlq-retention-shorter": ("DLQ retention is shorter than source retention",
                              "Set DLQ retention >= source retention so quarantined messages survive triage.", False),
    "dlq-alarm-missing": ("DLQ has no enabled alarm",
                          "Alarm on DLQ depth >= 1 (or a small threshold) so poison is noticed.", False),
    "dlq-alarm-threshold-high": ("DLQ alarm threshold is too high",
                                 "Lower the DLQ alarm threshold; poison should page early, not in bulk.", False),
    "dlq-redrive-unlimited": ("DLQ redrive has no rate limit",
                              "Cap redrive messages/second below spare consumer capacity.", False),
    "dlq-redrive-no-fix-confirmation": ("DLQ redrive does not require fix confirmation",
                                        "Require an operator to confirm the poison cause is fixed before redrive.", False),
    "dlq-redrive-exceeds-spare-capacity": (
        "DLQ redrive rate exceeds spare consumer capacity",
        "Lower the redrive rate below capacity minus arrival rate, or scale consumers first.", False),
    "retry-no-backoff": ("Retries have no backoff",
                         "Use exponential backoff so a failing dependency is not hammered.", False),
    "retry-no-jitter": ("Retry backoff has no jitter (thundering herd)",
                        "Enable full/equal jitter so consumers do not retry in lockstep.", False),
    "retry-fixed-backoff": ("Retry backoff is fixed, not exponential",
                            "Prefer exponential backoff with jitter for dependency outages.", False),
    "retry-delay-exceeds-retention": ("Total retry delay exceeds message retention",
                                      "Cap total retry delay well below retention or raise retention.", False),
    "retry-amplification": ("Retry-amplified load exceeds consumer capacity/headroom",
                            "Lower max_attempts, add backoff, cut failure rate, or add capacity.", False),
    "capacity-below-arrival": ("Consumer capacity is below sustained arrival rate (lag grows forever)",
                               "Add concurrency/instances, cut processing time, or shed load; "
                               "lag grows by (arrival-capacity) every second until then.", True),
    "utilization-headroom": ("Utilization leaves too little headroom",
                             "Keep sustained utilization below 1 - min_headroom_ratio for bursts/deploys.", False),
    "peak-capacity": ("Peak arrival rate exceeds consumer capacity",
                      "Size for peak or prove the backlog drains inside the drain budget.", False),
    "backlog-drain-too-slow": ("Backlog drain time exceeds the drain budget (or never drains)",
                               "Add capacity or cut backlog; drain time = backlog/(capacity-arrival).", False),
    "autoscaling-ceiling": ("Autoscaling max ceiling is below required capacity",
                            "Raise max_instances so ceiling capacity covers arrival plus headroom.", False),
    "autoscaling-disabled-high-utilization": (
        "Autoscaling disabled while utilization is high",
        "Enable autoscaling or over-provision fixed capacity for bursts.", False),
    "batch-whole-redelivery": ("Batch consumption without partial-batch failure reporting",
                               "Report per-item failures; otherwise one bad message redelivers the whole batch.", False),
    "prefetch-exceeds-downstream": ("Prefetch / max in-flight exceeds downstream capacity",
                                    "Cap max_in_flight at downstream concurrency to avoid overload collapse.", False),
    "prefetch-shared-downstream": (
        "Combined max in-flight across consumer fleets exceeds shared downstream capacity",
        "downstream_max_concurrency is the total shared downstream capacity, not a "
        "per-fleet allocation: cap the sum of max_in_flight across all fleets on the "
        "queue at that total (declare the same total on each consumer).", False),
    "prefetch-visibility-risk": ("Prefetched messages wait longer than the visibility timeout",
                                 "Lower max_in_flight or raise the timeout; queued-in-consumer time counts.", False),
    "ordering-not-fifo": ("Ordering required but queue is not FIFO",
                          "Use a FIFO/ordered queue (or partitioned log with key ordering).", True),
    "fifo-head-of-line-ceiling": ("FIFO partition ceiling is below / near arrival rate",
                                  "Add partitions/message groups or cut processing time; "
                                  "per-partition ceiling is 1/p50.", False),
    "dedup-window-short": ("Dedup window is shorter than the producer retry window",
                           "Extend dedup_window_seconds beyond the longest producer retry horizon.", False),
    "dedup-missing": ("FIFO queue has no dedup window configured",
                      "Configure deduplication or prove producer-side idempotency keys.", False),
    "idempotency-missing": ("At-least-once delivery without consumer idempotency",
                            "Make the consumer idempotent (dedupe key + store) before handling duplicates.", False),
    "exactly-once-unproven": ("Exactly-once claimed without dedup + idempotency evidence",
                              "Provide dedup window and consumer idempotency, or declare at-least-once.", False),
    "message-size-exceeds-limit": ("Producer max message size exceeds the queue limit",
                                   "Shrink messages, raise the queue limit, or use claim-check (pointer) pattern.", False),
    "message-size-near-limit": ("Producer max message size is near the queue limit",
                                "Leave size headroom for envelope/header growth.", False),
    "retention-below-downtime": ("Retention is below max consumer downtime / SLO",
                                 "Raise retention above the longest plausible consumer outage.", False),
    "retention-tight-vs-downtime": ("Retention barely covers max consumer downtime",
                                   "Aim for retention >= 2x max downtime for deploy + incident overlap.", False),
    "encryption-at-rest-off": ("Encryption at rest is off",
                               "Enable encryption at rest for queue and DLQ storage.", True),
    "encryption-in-transit-off": ("Encryption in transit is off",
                                  "Require TLS for producers and consumers.", True),
    "policy-weakening": ("Policy tries to weaken a hard floor",
                         "Policy may tighten but never loosen past the built-in hard floors.", True),
    "waiver-invalid": ("Waiver is invalid and was not applied",
                       "Fix scope/approver/expiry/reason; approver must differ from requester.", True),
    "waiver-unused": ("Waiver matches no finding",
                      "Remove stale waivers so the policy file stays auditable.", True),
    "environment-mismatch": ("Export environment does not match the policy pin",
                             "Re-export from the pinned environment, or fix "
                             "policy.expected_environment; environment is otherwise "
                             "self-declared by the export.", True),
    "dlq-alarm-threshold-missing": ("DLQ alarm enabled but threshold is null",
                                    "Set threshold_messages (ideally 1); an alarm with "
                                    "no threshold never fires.", False),
    "dlq-name-same-as-queue": ("DLQ name collides with a queue name",
                               "Give the DLQ its own name; a DLQ that is also a "
                               "source queue loops poison back into production.", False),
    "dlq-redrive-zero-rate": ("DLQ redrive enabled with a zero rate",
                              "Set a positive max_messages_per_second or disable "
                              "redrive; 0/s redrives nothing.", False),
    "retry-delay-cap-below-initial": ("Retry max_delay is below initial_delay",
                                      "Set max_delay_seconds >= initial_delay_seconds; "
                                      "the cap silently overrides the declared backoff.", False),
    "retry-delay-too-long": ("Total retry delay exceeds the time-to-DLQ budget",
                             "Cut max_attempts/delays; a message retrying for days "
                             "is indistinguishable from a lost one.", False),
    "retry-attempts-excessive": ("Retry max_attempts is excessive",
                                 "Cap attempts (single digits for most systems); "
                                 "hundreds of retries amplify outages.", False),
    "fifo-parallel-batch-ordering": ("FIFO queue with parallel in-batch processing",
                                     "Process FIFO batches sequentially (or batch_size 1); "
                                     "parallel in-batch handling breaks ordering.", False),
    "fifo-parallelism-exceeds-partitions": (
        "Consumer parallelism exceeds FIFO partitions",
        "Parallel slots beyond the partition count cannot run concurrently on an "
        "ordered stream; add partitions or cut concurrency/instances.", False),
    "processing-time-skew": ("Processing-time distribution is heavily skewed",
                             "Capacity uses a mean lower bound, not p50, when the tail "
                             "dominates, and an extreme max/p99 tail warns even when "
                             "percentiles look flat; fix the tail or add capacity.", False),
    "autoscaling-inconsistent": ("Autoscaling min/current/max are inconsistent",
                                 "Require min_instances <= current_instances <= "
                                 "max_instances.", False),
    "missing-evidence": ("Critical evidence missing from the export",
                         "Export the field; checks that depend on it were skipped, "
                         "so the verdict cannot be a clean PASS.", False),
    "peak-below-arrival": ("Peak arrival rate is below sustained arrival rate",
                           "Fix the metrics: peak must be >= sustained arrival.", False),
    "poison-budget-too-long": ("Time for poison to reach the DLQ exceeds the budget",
                               "Lower max_receive_count x timeout + retry delay below "
                               "policy.max_time_to_dlq_hours.", False),
    "idempotency-key-source-missing": ("Idempotency enabled without a key source",
                                       "Name the dedupe key (e.g. message_id); enabled "
                                       "idempotency with no key dedupes nothing.", False),
}

# Rules whose findings are scoped to one consumer: a waiver for one of these
# must name that consumer (consumer: null never blanket-waives a fleet).
CONSUMER_LEVEL_RULES = {
    "inconsistent-percentiles", "visibility-timeout-duplicate",
    "visibility-timeout-tight", "visibility-heartbeat-reliant",
    "heartbeat-interval", "retry-no-backoff", "retry-no-jitter",
    "retry-fixed-backoff", "retry-delay-exceeds-retention",
    "retry-delay-cap-below-initial", "retry-delay-too-long",
    "retry-attempts-excessive", "retry-amplification",
    "batch-whole-redelivery", "prefetch-exceeds-downstream",
    "prefetch-visibility-risk", "idempotency-missing",
    "idempotency-key-source-missing",
    "autoscaling-disabled-high-utilization", "autoscaling-inconsistent",
    "processing-time-skew", "fifo-parallel-batch-ordering",
}
# Waivable rules with no queue scope: the waiver queue must be null.
GLOBAL_WAIVABLE_RULES = {"stale-export", "future-export"}
# autoscaling-ceiling and prefetch-shared-downstream are queue-level rules:
# both compare a summed fleet total against one queue-wide budget, so their
# waivers scope to the queue with consumer: null.

HARD_FLOOR_RULES = {rid for rid, (_, _, hard) in RULES.items() if hard}

# Policy defaults and the hard floors policy cannot weaken past.
POLICY_DEFAULTS = {
    "max_export_age_hours": 24,
    "min_headroom_ratio": 0.3,
    "visibility_safety_factor": 1.5,
    "max_drain_hours": 4,
    "dlq_alarm_max_threshold_messages": 100,
    "max_waiver_days": 90,
    "require_dlq": True,
    "require_encryption": True,
    "max_time_to_dlq_hours": 168,
    "expected_environment": None,
}
# key -> (kind, floor predicate description, clamp value when weakened)
POLICY_FLOORS = {
    "max_export_age_hours": ("max", 168),          # cannot accept exports older than 7 days
    "min_headroom_ratio": ("min", 0.1),            # at least 10% headroom, always
    "visibility_safety_factor": ("min", 1.0),
    "max_drain_hours": ("max", 72),
    "dlq_alarm_max_threshold_messages": ("max", 1000),
    "max_waiver_days": ("max", 90),
    "max_time_to_dlq_hours": ("max", 2160),  # poison must quarantine within 90 days
}
# Absolute plausibility caps for policy numbers (input error beyond these).
POLICY_CAPS = {
    "max_export_age_hours": 87600,
    "visibility_safety_factor": 1000,
    "max_drain_hours": 87600,
    "dlq_alarm_max_threshold_messages": 1000000000,
    "max_waiver_days": 3650,
    "max_time_to_dlq_hours": 87600,
}

TOP_FIELDS = {"schema_version", "generated_at", "environment", "queues", "consumers"}
QUEUE_REQUIRED = {
    "name", "fifo", "ordering_required", "visibility_timeout_seconds",
    "message_retention_seconds", "max_message_size_bytes",
    "producer_max_message_size_bytes", "max_receive_count", "dlq",
    "encryption_at_rest", "encryption_in_transit", "delivery_guarantee",
    "arrival_rate_per_second",
}
QUEUE_OPTIONAL = {
    "provider", "partitions", "dedup_window_seconds",
    "producer_retry_window_seconds", "peak_arrival_rate_per_second",
    "backlog_messages", "max_consumer_downtime_seconds",
}
DLQ_FIELDS = {"name", "retention_seconds", "alarm", "redrive"}
ALARM_FIELDS = {"enabled", "threshold_messages"}
REDRIVE_FIELDS = {"enabled", "max_messages_per_second", "requires_fix_confirmation"}
CONSUMER_REQUIRED = {
    "name", "queue", "concurrency", "batch_size", "partial_batch_failure",
    "processing_time_seconds", "heartbeat", "max_in_flight", "retry",
    "idempotency", "autoscaling",
}
CONSUMER_OPTIONAL = {"downstream_max_concurrency", "failure_rate", "batch_processing"}
PROCESSING_FIELDS = {"p50", "p95", "p99", "max"}
HEARTBEAT_FIELDS = {"enabled", "interval_seconds"}
RETRY_FIELDS = {"max_attempts", "backoff", "initial_delay_seconds",
                "max_delay_seconds", "jitter"}
IDEMPOTENCY_FIELDS = {"enabled", "key_source"}
AUTOSCALING_FIELDS = {"enabled", "min_instances", "max_instances", "current_instances"}
POLICY_FIELDS = set(POLICY_DEFAULTS) | {"waivers"}
WAIVER_FIELDS = {"rule", "queue", "consumer", "approver", "requester",
                 "expires_at", "reason"}

ENVIRONMENTS = {"prod", "staging", "dev", "test"}
PROVIDERS = {"sqs", "kafka", "rabbitmq", "pubsub", "other"}
DELIVERY_GUARANTEES = {"at_least_once", "at_most_once", "exactly_once"}
BACKOFFS = {"none", "fixed", "exponential"}
BATCH_PROCESSING = {"parallel", "sequential"}


class InputError(Exception):
    """Clean input/usage error -> exit 1, never a traceback."""


# --------------------------------------------------------------------------
# Hostile-input-safe JSON loading
# --------------------------------------------------------------------------
def _check_depth(text: str) -> None:
    depth = 0
    in_str = False
    escaped = False
    for ch in text:
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                raise InputError(f"JSON nesting deeper than {MAX_DEPTH} levels")
        elif ch in "]}":
            depth -= 1


def _reject_constant(value):  # NaN / Infinity / -Infinity
    raise InputError(f"non-finite JSON constant {value!r} is not allowed")


def _parse_int(text: str) -> int:
    digits = text.lstrip("-")
    if len(digits) > MAX_INT_DIGITS:
        raise InputError("integer literal too large")
    return int(text)


def _parse_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise InputError("non-finite number is not allowed")
    return value


def _no_dup_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise InputError(f"duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def _check_surrogates(node, path="$") -> None:
    if isinstance(node, str):
        try:
            node.encode("utf-8")
        except UnicodeEncodeError:
            raise InputError(f"lone surrogate in string at {path}")
    elif isinstance(node, dict):
        for key, value in node.items():
            _check_surrogates(key, path)
            _check_surrogates(value, f"{path}.{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            _check_surrogates(value, f"{path}[{i}]")


def load_json_bytes(raw: bytes, label: str):
    if len(raw) > MAX_INPUT_BYTES:
        raise InputError(f"{label} exceeds {MAX_INPUT_BYTES} bytes")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError(f"{label} is not valid UTF-8")
    _check_depth(text)
    try:
        data = json.loads(
            text,
            parse_constant=_reject_constant,
            parse_int=_parse_int,
            parse_float=_parse_float,
            object_pairs_hook=_no_dup_keys,
        )
    except InputError:
        raise
    except (ValueError, RecursionError) as exc:
        raise InputError(f"{label} is not valid JSON: {exc}")
    _check_surrogates(data)
    return data


def load_json_file(path: str, label: str):
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_INPUT_BYTES + 1)
    except OSError as exc:
        raise InputError(f"cannot read {label} {path!r}: {exc.strerror or exc}")
    return load_json_bytes(raw, label)


_TIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?"
    r"(Z|z|[+-]\d{2}:?\d{2})$")


def parse_time(value, label: str) -> datetime:
    """Strict ISO-8601 with a time and an explicit UTC offset.

    Date-only and naive (offset-less) timestamps are rejected rather than
    silently assumed UTC: a wrong timezone assumption corrupts staleness
    and waiver-expiry decisions.
    """
    if not isinstance(value, str) or not _TIME_RE.match(value.strip()):
        raise InputError(
            f"{label} must be an ISO-8601 timestamp with time and UTC offset "
            f"(e.g. 2026-12-20T12:00:00Z), got {value!r}")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        raise InputError(f"{label} is not a valid ISO-8601 timestamp: {value!r}")
    return dt.astimezone(timezone.utc)


# --------------------------------------------------------------------------
# Type helpers (bool is not a number here)
# --------------------------------------------------------------------------
def is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def fmt(x) -> str:
    if x is None:
        return "n/a"
    if isinstance(x, float):
        if not math.isfinite(x):
            return "inf" if x > 0 else "-inf" if x < 0 else "nan"
        if x == int(x) and abs(x) < 1e15:
            return str(int(x))
        return f"{x:.4g}"
    return str(x)


def _finite(value):
    """Return value if it is a finite number, else None (strict-JSON safe)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    return value if math.isfinite(value) else None


def _round(value, digits=6):
    if value is None or not isinstance(value, (int, float)) \
            or not math.isfinite(value):
        return None
    return round(value, digits)


def _sanitize(node):
    """Recursively replace non-finite floats so output is always strict JSON."""
    if isinstance(node, float):
        return node if math.isfinite(node) else None
    if isinstance(node, dict):
        return {k: _sanitize(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_sanitize(v) for v in node]
    return node


# --------------------------------------------------------------------------
# Structural validation: wrong types/ranges are input errors (exit 1);
# missing/unknown semantic fields are FAIL findings (fail closed).
# --------------------------------------------------------------------------
class Auditor:
    def __init__(self, export, policy, now):
        self.export = export
        self.policy = policy
        self.now = now
        self.findings = []
        self.checks_run = 0
        self.checks_skipped = 0

    def add(self, rule, severity, message, queue=None, consumer=None, evidence=None):
        title, remediation, _ = RULES[rule]
        self.findings.append({
            "rule": rule, "severity": severity, "title": title,
            "message": message, "queue": queue, "consumer": consumer,
            "evidence": _sanitize(evidence or {}), "remediation": remediation,
            "waived": False,
        })

    def check(self, eligible=True):
        """Count one rule evaluation; returns eligible for chaining."""
        if eligible:
            self.checks_run += 1
        else:
            self.checks_skipped += 1
        return eligible


def _require_obj(value, label):
    if not isinstance(value, dict):
        raise InputError(f"{label} must be a JSON object")
    return value


def _validate_fields(aud, obj, required, optional, where, queue=None, consumer=None):
    # Structural validation is real audit work: count every field examined.
    aud.checks_run += len(required) + len(optional) + len(
        set(obj) - required - optional)
    for field in sorted(set(obj) - required - optional):
        aud.add("unknown-field", "fail",
                f"{where} has unknown field {field!r}", queue, consumer,
                {"field": field})
    for field in sorted(required - set(obj)):
        aud.add("missing-field", "fail",
                f"{where} is missing required field {field!r}", queue, consumer,
                {"field": field})


def _num_field(obj, field, where, minimum=None, exclusive_min=False,
               allow_null=False, maximum=None):
    if field not in obj:
        return None
    v = obj[field]
    if v is None and allow_null:
        return None
    if not is_num(v):
        raise InputError(f"{where}.{field} must be a number")
    if minimum is not None:
        if exclusive_min and not v > minimum:
            raise InputError(f"{where}.{field} must be > {minimum}")
        if not exclusive_min and v < minimum:
            raise InputError(f"{where}.{field} must be >= {minimum}")
    if maximum is not None and v > maximum:
        raise InputError(f"{where}.{field} must be <= {maximum:g} "
                         f"(plausibility cap; got {fmt(v)})")
    return v


def _int_field(obj, field, where, minimum=None, allow_null=False, maximum=None):
    if field not in obj:
        return None
    v = obj[field]
    if v is None and allow_null:
        return None
    if not is_int(v):
        raise InputError(f"{where}.{field} must be an integer")
    if minimum is not None and v < minimum:
        raise InputError(f"{where}.{field} must be >= {minimum}")
    if maximum is not None and v > maximum:
        raise InputError(f"{where}.{field} must be <= {maximum} "
                         f"(plausibility cap; got {v})")
    return v


def _bool_field(obj, field, where):
    if field not in obj:
        return None
    if not isinstance(obj[field], bool):
        raise InputError(f"{where}.{field} must be a boolean")
    return obj[field]


def _str_field(obj, field, where, choices=None):
    if field not in obj:
        return None
    v = obj[field]
    if not isinstance(v, str) or not v or len(v) > MAX_NAME_CHARS:
        raise InputError(f"{where}.{field} must be a non-empty string "
                         f"of at most {MAX_NAME_CHARS} characters")
    if choices is not None and v not in choices:
        raise InputError(f"{where}.{field} must be one of {sorted(choices)}, got {v!r}")
    return v


def _check_name(value, label):
    if not isinstance(value, str) or not value or len(value) > MAX_NAME_CHARS:
        raise InputError(f"{label} needs a non-empty string name "
                         f"of at most {MAX_NAME_CHARS} characters")
    return value


def validate_export_types(export):
    """Reject wrong types anywhere, including present-but-null nested objects.

    The only legitimately nullable fields are: queue.dlq, consumer.heartbeat,
    queue.max_receive_count, queue.dedup_window_seconds,
    dlq.alarm.threshold_messages, dlq.redrive.max_messages_per_second,
    heartbeat.interval_seconds, and idempotency.key_source. Every other
    field present with value null (queues, consumers, processing_time_seconds,
    retry, idempotency, autoscaling, dlq.alarm, dlq.redrive, scalars, ...)
    is an input error: a null object must never silently skip its checks
    and earn a clean PASS. Missing keys are different -- they earn
    missing-field FAIL findings in the audit.
    """
    _require_obj(export, "export")
    if "schema_version" in export and not (
            is_int(export["schema_version"]) and export["schema_version"] == 1):
        raise InputError("schema_version must be the integer 1")
    _str_field(export, "environment", "export", ENVIRONMENTS)
    queues = export.get("queues")
    consumers = export.get("consumers")
    # Present-but-null is a type error, never "absent": only a missing key
    # earns the missing-field finding. (Same rule for every nested object
    # below except the legitimately nullable dlq and heartbeat.)
    if "queues" in export and not isinstance(queues, list):
        raise InputError("export.queues must be an array")
    if "consumers" in export and not isinstance(consumers, list):
        raise InputError("export.consumers must be an array")
    if queues is not None and len(queues) > MAX_QUEUES:
        raise InputError(f"export.queues exceeds {MAX_QUEUES} entries")
    if consumers is not None and len(consumers) > MAX_CONSUMERS:
        raise InputError(f"export.consumers exceeds {MAX_CONSUMERS} entries")
    dur = MAX_DURATION_SECONDS
    for q in queues or []:
        _require_obj(q, "queue")
        _check_name(q.get("name"), "every queue")
        w = f"queue {q['name']!r}"
        _bool_field(q, "fifo", w); _bool_field(q, "ordering_required", w)
        _bool_field(q, "encryption_at_rest", w); _bool_field(q, "encryption_in_transit", w)
        _num_field(q, "visibility_timeout_seconds", w, 0, exclusive_min=True, maximum=dur)
        _num_field(q, "message_retention_seconds", w, 0, exclusive_min=True, maximum=dur)
        _int_field(q, "max_message_size_bytes", w, 1, maximum=MAX_MESSAGE_BYTES)
        _int_field(q, "producer_max_message_size_bytes", w, 0, maximum=MAX_MESSAGE_BYTES)
        _int_field(q, "max_receive_count", w, 1, allow_null=True, maximum=MAX_RECEIVE_COUNT)
        _str_field(q, "delivery_guarantee", w, DELIVERY_GUARANTEES)
        _num_field(q, "arrival_rate_per_second", w, 0, maximum=MAX_RATE_PER_SECOND)
        _str_field(q, "provider", w, PROVIDERS)
        _int_field(q, "partitions", w, 1, maximum=MAX_COUNT)
        _num_field(q, "dedup_window_seconds", w, 0, allow_null=True, maximum=dur)
        _num_field(q, "producer_retry_window_seconds", w, 0, maximum=dur)
        _num_field(q, "peak_arrival_rate_per_second", w, 0, maximum=MAX_RATE_PER_SECOND)
        _int_field(q, "backlog_messages", w, 0, maximum=MAX_BACKLOG)
        _num_field(q, "max_consumer_downtime_seconds", w, 0, maximum=dur)
        dlq = q.get("dlq")
        if dlq is not None:
            _require_obj(dlq, f"{w}.dlq")
            _check_name(dlq.get("name"), f"{w}.dlq")
            _num_field(dlq, "retention_seconds", f"{w}.dlq", 0,
                       exclusive_min=True, maximum=dur)
            alarm = dlq.get("alarm")
            if "alarm" in dlq:
                _require_obj(alarm, f"{w}.dlq.alarm")
                _bool_field(alarm, "enabled", f"{w}.dlq.alarm")
                _int_field(alarm, "threshold_messages", f"{w}.dlq.alarm", 1,
                           allow_null=True, maximum=MAX_IN_FLIGHT)
            redrive = dlq.get("redrive")
            if "redrive" in dlq:
                _require_obj(redrive, f"{w}.dlq.redrive")
                _bool_field(redrive, "enabled", f"{w}.dlq.redrive")
                _num_field(redrive, "max_messages_per_second", f"{w}.dlq.redrive", 0,
                           allow_null=True, maximum=MAX_RATE_PER_SECOND)
                _bool_field(redrive, "requires_fix_confirmation", f"{w}.dlq.redrive")
    for c in consumers or []:
        _require_obj(c, "consumer")
        _check_name(c.get("name"), "every consumer")
        _check_name(c.get("queue"), f"consumer {c['name']!r} queue reference")
        w = f"consumer {c['name']!r}"
        _int_field(c, "concurrency", w, 1, maximum=MAX_COUNT)
        _int_field(c, "batch_size", w, 1, maximum=MAX_COUNT)
        _str_field(c, "batch_processing", w, BATCH_PROCESSING)
        _bool_field(c, "partial_batch_failure", w)
        _int_field(c, "max_in_flight", w, 1, maximum=MAX_IN_FLIGHT)
        _int_field(c, "downstream_max_concurrency", w, 1, maximum=MAX_IN_FLIGHT)
        fr = _num_field(c, "failure_rate", w, 0)
        if fr is not None and fr > 1:
            raise InputError(f"{w}.failure_rate must be <= 1")
        pt = c.get("processing_time_seconds")
        if "processing_time_seconds" in c:
            _require_obj(pt, f"{w}.processing_time_seconds")
            for k in PROCESSING_FIELDS:
                _num_field(pt, k, f"{w}.processing_time_seconds",
                           MIN_PROCESSING_SECONDS, maximum=MAX_PROCESSING_SECONDS)
        hb = c.get("heartbeat")
        if hb is not None:
            _require_obj(hb, f"{w}.heartbeat")
            _bool_field(hb, "enabled", f"{w}.heartbeat")
            _num_field(hb, "interval_seconds", f"{w}.heartbeat", 0,
                       exclusive_min=True, allow_null=True, maximum=dur)
        retry = c.get("retry")
        if "retry" in c:
            _require_obj(retry, f"{w}.retry")
            _int_field(retry, "max_attempts", f"{w}.retry", 1, maximum=MAX_ATTEMPTS)
            _str_field(retry, "backoff", f"{w}.retry", BACKOFFS)
            _num_field(retry, "initial_delay_seconds", f"{w}.retry", 0, maximum=dur)
            _num_field(retry, "max_delay_seconds", f"{w}.retry", 0, maximum=dur)
            _bool_field(retry, "jitter", f"{w}.retry")
        idem = c.get("idempotency")
        if "idempotency" in c:
            _require_obj(idem, f"{w}.idempotency")
            _bool_field(idem, "enabled", f"{w}.idempotency")
            if "key_source" in idem and idem["key_source"] is not None \
                    and (not isinstance(idem["key_source"], str)
                         or len(idem["key_source"]) > MAX_NAME_CHARS):
                raise InputError(f"{w}.idempotency.key_source must be a string or null")
        auto = c.get("autoscaling")
        if "autoscaling" in c:
            _require_obj(auto, f"{w}.autoscaling")
            _bool_field(auto, "enabled", f"{w}.autoscaling")
            _int_field(auto, "min_instances", f"{w}.autoscaling", 0, maximum=MAX_COUNT)
            _int_field(auto, "max_instances", f"{w}.autoscaling", 1, maximum=MAX_COUNT)
            _int_field(auto, "current_instances", f"{w}.autoscaling", 0, maximum=MAX_COUNT)


def load_policy(data):
    """Validate policy structure; unknown keys / wrong types are exit 1."""
    if data is None:
        return dict(POLICY_DEFAULTS), []
    _require_obj(data, "policy")
    unknown = set(data) - POLICY_FIELDS
    if unknown:
        raise InputError(f"unknown policy keys: {sorted(unknown)}")
    policy = dict(POLICY_DEFAULTS)
    for key, value in data.items():
        if key == "waivers":
            continue
        if key == "expected_environment":
            if value is not None and not (isinstance(value, str)
                                          and value in ENVIRONMENTS):
                raise InputError(
                    f"policy.expected_environment must be null or one of "
                    f"{sorted(ENVIRONMENTS)}")
            policy[key] = value
            continue
        if value is None:
            raise InputError(f"policy.{key} must not be null")
        if isinstance(POLICY_DEFAULTS[key], bool):
            if not isinstance(value, bool):
                raise InputError(f"policy.{key} must be a boolean")
        else:
            if not is_num(value) or value < 0:
                raise InputError(f"policy.{key} must be a non-negative number")
            if key == "min_headroom_ratio" and value >= 1:
                raise InputError("policy.min_headroom_ratio must be < 1")
            if key in POLICY_CAPS and value > POLICY_CAPS[key]:
                raise InputError(f"policy.{key} must be <= {POLICY_CAPS[key]:g} "
                                 f"(plausibility cap)")
        policy[key] = value
    waivers = data.get("waivers", [])
    if not isinstance(waivers, list):
        raise InputError("policy.waivers must be an array")
    if len(waivers) > MAX_WAIVERS:
        raise InputError(f"policy.waivers exceeds {MAX_WAIVERS} entries")
    for i, w in enumerate(waivers):
        _require_obj(w, f"policy.waivers[{i}]")
        unknown = set(w) - WAIVER_FIELDS
        if unknown:
            raise InputError(f"policy.waivers[{i}] unknown keys: {sorted(unknown)}")
    return policy, waivers


# --------------------------------------------------------------------------
# Deterministic math helpers
# --------------------------------------------------------------------------
def mean_lower_bound(pt):
    """Conservative lower bound on mean processing time from percentiles.

    Segment contributions use each segment's lower endpoint:
    0.45*p50 + 0.04*p95 + 0.01*p99. For a heavily skewed distribution this
    far exceeds p50, and capacity based on p50 alone would overstate
    throughput by orders of magnitude. Returns None if percentiles missing.
    """
    if not isinstance(pt, dict):
        return None
    p50, p95, p99 = pt.get("p50"), pt.get("p95"), pt.get("p99")
    if p50 is None or p95 is None or p99 is None:
        return None
    return 0.45 * p50 + 0.04 * p95 + 0.01 * p99


def effective_processing_seconds(c):
    """Per-message service time for capacity math: max(p50, mean lower bound)."""
    pt = c.get("processing_time_seconds") or {}
    p50 = pt.get("p50")
    if not p50:
        return None
    bound = mean_lower_bound(pt)
    return max(p50, bound) if bound is not None else p50


def batch_parallel(c):
    """True only when the export declares parallel in-batch processing.

    Default is sequential: a batch multiplier is never assumed, because
    most consumers process batch items one at a time per worker slot.
    """
    return c.get("batch_processing") == "parallel"


def consumer_slots(c, instances=None):
    """Parallel message slots: instances x concurrency (x batch if parallel)."""
    if not c.get("concurrency"):
        return None
    if instances is None:
        auto = c.get("autoscaling") or {}
        instances = auto.get("current_instances", 1)
    slots = instances * c["concurrency"]
    if batch_parallel(c):
        if not c.get("batch_size"):
            return None
        slots *= c["batch_size"]
    return slots


def consumer_capacity(c, instances=None):
    """Messages/second: parallel slots / effective per-message service time."""
    service = effective_processing_seconds(c)
    slots = consumer_slots(c, instances=instances)
    if not service or slots is None:
        return None
    capacity = slots / service
    return capacity if math.isfinite(capacity) else None


def fifo_ceiling(q, qconsumers):
    """Head-of-line ceiling for a FIFO queue: partitions / worst service time.

    One message in flight per ordered stream, so no number of consumer
    slots can deliver more than this. Returns None for non-FIFO queues or
    when a consumer's service time is uncomputable. partitions defaults to
    1 when absent (absence separately costs a missing-evidence warning).
    """
    if not q.get("fifo") or not qconsumers:
        return None
    services = [effective_processing_seconds(c) for c in qconsumers]
    if not all(services):
        return None
    partitions = q.get("partitions", 1)
    if not is_int(partitions) or partitions < 1:
        return None
    ceiling = partitions / max(services)
    return ceiling if math.isfinite(ceiling) else None


def total_retry_delay(retry):
    """Closed-form total backoff over max_attempts-1 retries. O(1)-ish:
    never iterates per attempt, and saturates at RETRY_DELAY_SATURATION
    (far above any retention) instead of building huge integers/floats.
    """
    attempts = retry.get("max_attempts")
    if not attempts or attempts <= 1:
        return 0.0
    n = attempts - 1
    initial = retry.get("initial_delay_seconds") or 0
    cap = retry.get("max_delay_seconds")
    backoff = retry.get("backoff")
    if backoff not in ("fixed", "exponential") or not initial:
        return 0.0
    if cap is not None and cap <= 0:
        return 0.0
    if backoff == "fixed":
        per = min(initial, cap) if cap is not None else initial
        return min(n * per, RETRY_DELAY_SATURATION)
    # exponential: delays initial * 2^i, capped at cap
    if cap is None:
        # Sum is initial * (2^n - 1). Decide saturation from the binary
        # exponent, not from n alone: a tiny initial delay (1e-20) with
        # many attempts can still sum to seconds, and saturating it would
        # fabricate retry-delay findings. frexp: initial = m * 2^exp with
        # 0.5 <= m < 1, so initial * 2^n < 2^(exp+n); past 2^52 it exceeds
        # RETRY_DELAY_SATURATION (~2^51.8) for certain, below it ldexp is
        # overflow-safe.
        _, exp = math.frexp(float(initial))
        if exp + n > 52:
            return RETRY_DELAY_SATURATION
        return min(math.ldexp(float(initial), n) - initial,
                   RETRY_DELAY_SATURATION)
    if cap <= initial:
        return min(n * cap, RETRY_DELAY_SATURATION)
    # Number of uncapped terms: initial * 2^i < cap. Doubling reaches any
    # cap in at most ~2100 steps for float inputs; n itself is never looped.
    k = 0
    delay = float(initial)
    while k < n and delay < cap:
        k += 1
        delay *= 2
    uncapped = math.ldexp(float(initial), k) - initial  # overflow-safe
    return min(uncapped + (n - k) * cap, RETRY_DELAY_SATURATION)


def heartbeat_valid(c, timeout):
    hb = c.get("heartbeat")
    if not isinstance(hb, dict) or not hb.get("enabled"):
        return False
    interval = hb.get("interval_seconds")
    return bool(interval) and interval * 3 <= timeout


# --------------------------------------------------------------------------
# The audit
# --------------------------------------------------------------------------
def audit(export, policy, waivers, now):
    validate_export_types(export)
    aud = Auditor(export, policy, now)
    env = export.get("environment")
    expected_env = policy.get("expected_environment")
    # Environment is self-declared by the export unless the policy pins it.
    # A prod pin also forces prod severities, so relabeling a prod export
    # "staging" cannot downgrade findings.
    prod = env == "prod" or expected_env == "prod"
    if expected_env is not None and aud.check(True) and env != expected_env:
        aud.add("environment-mismatch", "fail",
                f"export environment {env!r} does not match policy "
                f"expected_environment {expected_env!r}",
                evidence={"environment": env, "expected_environment": expected_env})

    # --- policy hard floors: clamp + FAIL on any weakening attempt -------
    eff = dict(policy)
    for key, (kind, floor) in POLICY_FLOORS.items():
        value = eff[key]
        weakened = (kind == "max" and value > floor) or (kind == "min" and value < floor)
        if aud.check(True) and weakened:
            aud.add("policy-weakening", "fail",
                    f"policy.{key}={fmt(value)} weakens the hard floor "
                    f"({'<=' if kind == 'max' else '>='} {fmt(floor)}); clamped to the floor",
                    evidence={"policy_key": key, "value": value, "floor": floor})
            eff[key] = floor
    for key in ("require_dlq", "require_encryption"):
        if aud.check(prod) and prod and eff[key] is False:
            aud.add("policy-weakening", "fail",
                    f"policy.{key}=false cannot disable this requirement in prod",
                    evidence={"policy_key": key})
            eff[key] = True

    # --- top-level fields / freshness ------------------------------------
    _validate_fields(aud, export, TOP_FIELDS, set(), "export")
    if "generated_at" in export:
        generated = parse_time(export["generated_at"], "export.generated_at")
        age_seconds = (now - generated).total_seconds()
        age_hours = age_seconds / 3600
        aud.check(True)
        if age_seconds < -FUTURE_SKEW_SECONDS:
            aud.add("future-export", "fail",
                    f"generated_at is {fmt(-age_hours)}h in the future "
                    f"(allowed clock skew {FUTURE_SKEW_SECONDS}s)",
                    evidence={"age_hours": round(age_hours, 3)})
        elif age_hours > eff["max_export_age_hours"]:
            aud.add("stale-export", "fail",
                    f"export is {fmt(age_hours)}h old; policy allows "
                    f"{fmt(eff['max_export_age_hours'])}h",
                    evidence={"age_hours": round(age_hours, 3),
                              "max_age_hours": eff["max_export_age_hours"]})

    queues = export.get("queues") or []
    consumers = export.get("consumers") or []
    if aud.check(True) and not queues:
        aud.add("no-queues", "fail", "export.queues is empty")

    queue_by_name = {}
    for q in queues:
        aud.check(True)  # duplicate-name validation
        if q["name"] in queue_by_name:
            aud.add("duplicate-queue-name", "fail",
                    f"queue name {q['name']!r} appears more than once", queue=q["name"])
        queue_by_name.setdefault(q["name"], q)
    seen_consumers = set()
    for c in consumers:
        aud.check(True)  # duplicate-name validation
        if c["name"] in seen_consumers:
            aud.add("duplicate-consumer-name", "fail",
                    f"consumer name {c['name']!r} appears more than once",
                    consumer=c["name"])
        seen_consumers.add(c["name"])
        if aud.check(True) and c["queue"] not in queue_by_name:
            aud.add("consumer-unknown-queue", "fail",
                    f"consumer {c['name']!r} references unknown queue {c['queue']!r}",
                    consumer=c["name"], evidence={"queue_ref": c["queue"]})

    consumers_by_queue = {}
    for c in consumers:
        consumers_by_queue.setdefault(c["queue"], []).append(c)

    metrics = {}
    for q in queues:
        _audit_queue(aud, q, consumers_by_queue.get(q["name"], []), eff, prod,
                     metrics, all_queue_names=set(queue_by_name))
    for c in consumers:
        # Consumers referencing an unknown queue are still audited for every
        # queue-independent rule; their fields never escape the audit.
        _audit_consumer(aud, c, queue_by_name.get(c["queue"]), eff, prod)

    _apply_waivers(aud, waivers, eff, now)
    return _report(aud, export, policy, eff, metrics, queues, consumers, waivers)


def _missing_evidence(aud, field, queue=None, consumer=None):
    aud.add("missing-evidence", "warning",
            f"critical evidence {field!r} is missing; dependent checks were "
            f"skipped and the verdict cannot be a clean PASS",
            queue=queue, consumer=consumer, evidence={"field": field})


def _audit_queue(aud, q, qconsumers, pol, prod, metrics, all_queue_names=()):
    name = q["name"]
    _validate_fields(aud, q, QUEUE_REQUIRED, QUEUE_OPTIONAL, f"queue {name!r}", queue=name)
    timeout = q.get("visibility_timeout_seconds")
    retention = q.get("message_retention_seconds")
    arrival = q.get("arrival_rate_per_second")
    dlq = q.get("dlq")

    if aud.check(True) and not qconsumers:
        aud.add("queue-no-consumer", "fail" if prod else "warning",
                f"queue {name!r} has no consumer in the export", queue=name)

    # critical optional evidence: absence costs the clean PASS ---------------
    for field in ("peak_arrival_rate_per_second", "backlog_messages",
                  "max_consumer_downtime_seconds"):
        if field not in q:
            _missing_evidence(aud, field, queue=name)
    if q.get("fifo") and "partitions" not in q:
        _missing_evidence(aud, "partitions", queue=name)

    peak = q.get("peak_arrival_rate_per_second")
    if aud.check(peak is not None and arrival is not None) and peak < arrival:
        aud.add("peak-below-arrival", "warning",
                f"peak arrival {fmt(peak)}/s is below sustained arrival "
                f"{fmt(arrival)}/s; the metrics are inconsistent",
                queue=name, evidence={"peak_per_second": peak,
                                      "arrival_rate_per_second": arrival})

    # capacity / backpressure ------------------------------------------------
    capacities = [consumer_capacity(c) for c in qconsumers]
    capacity = sum(capacities) \
        if qconsumers and all(c is not None for c in capacities) else None
    if capacity is not None and not math.isfinite(capacity):
        capacity = None
    # FIFO queues deliver at most partitions/service, however many consumer
    # slots exist. The capped (effective) capacity drives ALL downstream
    # math below -- utilization, lag, peak, drain, autoscaling ceiling,
    # retry amplification, and DLQ redrive spare capacity -- never the raw
    # slot total, which would claim undeliverable throughput.
    ceiling_fifo = fifo_ceiling(q, qconsumers)
    if capacity is not None and ceiling_fifo is not None:
        capacity = min(capacity, ceiling_fifo)
    m = {"arrival_rate_per_second": arrival, "capacity_per_second": None,
         "utilization": None, "lag_growth_per_hour": None,
         "backlog_drain_hours": None, "poison_budget_seconds": None}
    metrics[name] = m
    if not aud.check(capacity is not None and arrival is not None):
        # Uncomputable capacity: every dependent check is counted skipped,
        # never silently vanished from the denominators, and the queue can
        # never earn a clean PASS on unproven capacity.
        aud.checks_skipped += 2  # peak-capacity + backlog-drain
        aud.checks_skipped += 1  # autoscaling ceiling (once per queue)
        aud.checks_skipped += 2 * len(qconsumers)  # disabled-util + amplification
        if qconsumers and capacity is None:
            _missing_evidence(aud, "consumer_capacity", queue=name)
    else:
        m["capacity_per_second"] = _round(capacity)
        utilization = arrival / capacity if capacity > 0 else (
            0.0 if arrival == 0 else float("inf"))
        m["utilization"] = _round(utilization)
        lag_per_hour = max(0.0, arrival - capacity) * 3600
        m["lag_growth_per_hour"] = _round(lag_per_hour, 3)
        if capacity < arrival:
            aud.add("capacity-below-arrival", "fail",
                    f"capacity {fmt(capacity)}/s < arrival {fmt(arrival)}/s; "
                    f"lag grows {fmt(lag_per_hour)} messages/hour forever",
                    queue=name,
                    evidence={"capacity_per_second": _round(capacity),
                              "arrival_rate_per_second": arrival,
                              "lag_growth_per_hour": _round(lag_per_hour, 3)})
        elif utilization > 1 - pol["min_headroom_ratio"]:
            aud.add("utilization-headroom",
                    "fail" if utilization >= 0.95 else "warning",
                    f"utilization {fmt(utilization * 100)}% leaves less than "
                    f"{fmt(pol['min_headroom_ratio'] * 100)}% headroom",
                    queue=name, evidence={"utilization": _round(utilization)})
        if aud.check(peak is not None) and peak > capacity:
            # Peak may exceed capacity only if the stated backlog drains in budget.
            backlog = q.get("backlog_messages")
            drains = backlog is not None and capacity > arrival and \
                backlog / (capacity - arrival) / 3600 <= pol["max_drain_hours"]
            aud.add("peak-capacity", "warning" if drains else "fail",
                    f"peak arrival {fmt(peak)}/s exceeds capacity {fmt(capacity)}/s"
                    + (" but backlog drains within budget" if drains else ""),
                    queue=name, evidence={"peak_per_second": peak,
                                          "capacity_per_second": _round(capacity)})
        backlog = q.get("backlog_messages")
        if aud.check(backlog is not None):
            if capacity <= arrival:
                if backlog > 0:
                    aud.add("backlog-drain-too-slow", "fail",
                            f"backlog of {backlog} never drains: capacity "
                            f"{fmt(capacity)}/s <= arrival {fmt(arrival)}/s",
                            queue=name, evidence={"backlog_messages": backlog})
            else:
                drain_hours = backlog / (capacity - arrival) / 3600
                m["backlog_drain_hours"] = _round(drain_hours)
                if not math.isfinite(drain_hours) or \
                        drain_hours > pol["max_drain_hours"]:
                    aud.add("backlog-drain-too-slow", "fail",
                            f"backlog {backlog} drains in {fmt(drain_hours)}h; "
                            f"budget is {fmt(pol['max_drain_hours'])}h "
                            f"(spare capacity {fmt(capacity - arrival)}/s)",
                            queue=name,
                            evidence={"backlog_messages": backlog,
                                      "drain_hours": _round(drain_hours)})
        # autoscaling ceiling: summed once per queue. Fleets scale together,
        # so comparing each fleet's ceiling (plus the others frozen at
        # current size) against the full requirement false-FAILs multi-fleet
        # queues whose combined ceiling suffices. Disabled fleets contribute
        # their current capacity; the FIFO ceiling caps the total.
        fleet_ceilings = []
        ceiling_computable = True
        any_autoscaling = False
        for c, current_cap in zip(qconsumers, capacities):
            auto = c.get("autoscaling") if isinstance(c.get("autoscaling"), dict) else {}
            if auto.get("enabled"):
                any_autoscaling = True
                if auto.get("max_instances") is None:
                    ceiling_computable = False
                else:
                    fleet_cap = consumer_capacity(
                        c, instances=auto["max_instances"])
                    if fleet_cap is None:
                        ceiling_computable = False
                    else:
                        fleet_ceilings.append(fleet_cap)
            else:
                fleet_ceilings.append(current_cap)
        if any_autoscaling:
            if aud.check(ceiling_computable):
                total_ceiling = sum(fleet_ceilings)
                if ceiling_fifo is not None:
                    total_ceiling = min(total_ceiling, ceiling_fifo)
                required = arrival / (1 - pol["min_headroom_ratio"])
                if total_ceiling < required:
                    aud.add("autoscaling-ceiling", "fail",
                            f"summed autoscaling ceiling {fmt(total_ceiling)}/s "
                            f"across {len(qconsumers)} consumer fleet(s) < required "
                            f"{fmt(required)}/s (arrival + headroom)",
                            queue=name,
                            evidence={"ceiling_per_second": _round(total_ceiling),
                                      "required_per_second": _round(required),
                                      "consumer_fleets": len(qconsumers)})
        else:
            aud.checks_skipped += 1  # no autoscaling fleet: ceiling not applicable
        for c in qconsumers:
            auto = c.get("autoscaling") if isinstance(c.get("autoscaling"), dict) else {}
            if not auto.get("enabled") and aud.check(True) and \
                    utilization > 1 - pol["min_headroom_ratio"]:
                aud.add("autoscaling-disabled-high-utilization", "warning",
                        f"consumer {c['name']!r} has autoscaling disabled at "
                        f"{fmt(utilization * 100)}% utilization",
                        queue=name, consumer=c["name"])
        # retry amplification (failure-rate weighted)
        for c in qconsumers:
            retry = c.get("retry") or {}
            attempts, fr = retry.get("max_attempts"), c.get("failure_rate")
            if aud.check(attempts is not None and fr is not None) and attempts > 1:
                amplified = arrival * (1 + fr * (attempts - 1))
                if amplified > capacity:
                    aud.add("retry-amplification", "fail",
                            f"retry-amplified load {fmt(amplified)}/s exceeds capacity "
                            f"{fmt(capacity)}/s (failure_rate {fmt(fr)}, "
                            f"max_attempts {attempts})",
                            queue=name, consumer=c["name"],
                            evidence={"amplified_per_second": _round(amplified)})
                elif amplified > capacity * (1 - pol["min_headroom_ratio"]):
                    aud.add("retry-amplification", "warning",
                            f"retry-amplified load {fmt(amplified)}/s eats the headroom "
                            f"(capacity {fmt(capacity)}/s)",
                            queue=name, consumer=c["name"],
                            evidence={"amplified_per_second": _round(amplified)})

    # shared downstream: fleets on one queue call the same dependency, so
    # their in-flight totals add up against downstream_max_concurrency,
    # which declares the TOTAL shared capacity (same total on each
    # consumer), not a per-fleet allocation. Two fleets at 100 in flight
    # against a downstream of 100 are 200 concurrent calls, not 100.
    if len(qconsumers) >= 2:
        in_flights = [c.get("max_in_flight") for c in qconsumers]
        downstreams = [c.get("downstream_max_concurrency") for c in qconsumers]
        if aud.check(all(v is not None for v in in_flights + downstreams)):
            total_in_flight = sum(in_flights)
            shared = min(downstreams)
            if total_in_flight > shared:
                aud.add("prefetch-shared-downstream", "fail",
                        f"combined max_in_flight {total_in_flight} across "
                        f"{len(qconsumers)} consumer fleets exceeds shared "
                        f"downstream capacity {shared}: the fleets' in-flight "
                        f"totals add up against one dependency",
                        queue=name,
                        evidence={"combined_max_in_flight": total_in_flight,
                                  "downstream_max_concurrency": shared,
                                  "consumer_fleets": len(qconsumers)})

    # DLQ / poison budget ------------------------------------------------------
    max_receive = q.get("max_receive_count")
    worst_retry_delay = max(
        (total_retry_delay(c.get("retry") or {}) for c in qconsumers), default=0.0)
    if aud.check("dlq" in q):
        if dlq is None:
            aud.checks_skipped += 4  # retention/alarm/threshold/redrive checks
            if pol["require_dlq"]:
                aud.add("no-dlq", "fail" if prod else "warning",
                        f"queue {name!r} has no DLQ; poison messages loop or vanish",
                        queue=name)
        else:
            _validate_fields(aud, dlq, DLQ_FIELDS, set(), f"queue {name!r} dlq", queue=name)
            if aud.check(True) and (dlq.get("name") in all_queue_names
                                    or dlq.get("name") == name):
                aud.add("dlq-name-same-as-queue", "fail",
                        f"DLQ name {dlq.get('name')!r} collides with a queue name; "
                        f"poison would loop back into a source queue", queue=name,
                        evidence={"dlq_name": dlq.get("name")})
            dlq_retention = dlq.get("retention_seconds")
            if aud.check(dlq_retention is not None and retention is not None) \
                    and dlq_retention < retention:
                aud.add("dlq-retention-shorter", "fail",
                        f"DLQ retention {fmt(dlq_retention)}s < source retention "
                        f"{fmt(retention)}s", queue=name,
                        evidence={"dlq_retention_seconds": dlq_retention,
                                  "source_retention_seconds": retention})
            alarm = dlq.get("alarm")
            if isinstance(alarm, dict):
                _validate_fields(aud, alarm, ALARM_FIELDS, set(),
                                 f"queue {name!r} dlq.alarm", queue=name)
            if aud.check(True) and not (isinstance(alarm, dict) and alarm.get("enabled")):
                aud.checks_skipped += 1  # threshold check
                aud.add("dlq-alarm-missing", "fail" if prod else "warning",
                        f"DLQ for {name!r} has no enabled alarm", queue=name)
            elif isinstance(alarm, dict):
                threshold = alarm.get("threshold_messages")
                if aud.check(True) and threshold is None:
                    aud.add("dlq-alarm-threshold-missing",
                            "fail" if prod else "warning",
                            f"DLQ alarm for {name!r} is enabled but "
                            f"threshold_messages is null; it can never fire",
                            queue=name)
                elif threshold is not None and \
                        threshold > pol["dlq_alarm_max_threshold_messages"]:
                    aud.add("dlq-alarm-threshold-high", "warning",
                            f"DLQ alarm threshold {threshold} > policy max "
                            f"{fmt(pol['dlq_alarm_max_threshold_messages'])}",
                            queue=name, evidence={"threshold_messages": threshold})
            redrive = dlq.get("redrive")
            if isinstance(redrive, dict):
                _validate_fields(aud, redrive, REDRIVE_FIELDS, set(),
                                 f"queue {name!r} dlq.redrive", queue=name)
                if redrive.get("enabled"):
                    rate = redrive.get("max_messages_per_second")
                    if aud.check(True) and rate is None:
                        aud.add("dlq-redrive-unlimited", "fail",
                                "DLQ redrive is enabled with no rate limit; a poison "
                                "flood can re-enter at full speed", queue=name)
                    elif rate == 0:
                        aud.add("dlq-redrive-zero-rate", "warning",
                                "DLQ redrive is enabled with max_messages_per_second=0; "
                                "nothing will ever redrive (0 is not unlimited)",
                                queue=name)
                    elif aud.check(capacity is not None and arrival is not None) \
                            and rate > max(0.0, capacity - arrival):
                        aud.add("dlq-redrive-exceeds-spare-capacity", "fail",
                                f"redrive rate {fmt(rate)}/s exceeds spare capacity "
                                f"{fmt(max(0.0, capacity - arrival))}/s",
                                queue=name, evidence={"redrive_per_second": rate})
                    if aud.check(True) and not redrive.get("requires_fix_confirmation"):
                        aud.add("dlq-redrive-no-fix-confirmation", "warning",
                                "DLQ redrive does not require confirming the poison "
                                "cause is fixed first", queue=name)
                else:
                    aud.checks_run += 2  # redrive evaluated: disabled
            else:
                aud.checks_skipped += 2
    if aud.check("max_receive_count" in q):
        if max_receive is None:
            if dlq is not None:
                aud.add("unbounded-receives", "fail",
                        "max_receive_count is null: poison messages never reach the DLQ",
                        queue=name)
        elif max_receive < 3:
            aud.add("max-receive-too-low", "warning",
                    f"max_receive_count={max_receive} sends transient failures to the "
                    f"DLQ almost immediately", queue=name)
    if aud.check(max_receive is not None and timeout is not None):
        budget = max_receive * timeout + worst_retry_delay
        m["poison_budget_seconds"] = _round(budget, 3)
        if aud.check(retention is not None) and budget >= retention:
            aud.add("poison-budget-exceeds-retention", "fail",
                    f"poison budget {fmt(budget)}s (max_receive {max_receive} x timeout "
                    f"{fmt(timeout)}s + retry delay {fmt(worst_retry_delay)}s) >= retention "
                    f"{fmt(retention)}s: the message expires before it can reach the DLQ",
                    queue=name, evidence={"poison_budget_seconds": _round(budget, 3),
                                          "retention_seconds": retention})
        if aud.check(True) and budget > pol["max_time_to_dlq_hours"] * 3600:
            aud.add("poison-budget-too-long", "fail",
                    f"time-to-DLQ {fmt(budget / 3600)}h exceeds the "
                    f"{fmt(pol['max_time_to_dlq_hours'])}h budget "
                    f"(max_receive {max_receive} x timeout {fmt(timeout)}s + retry "
                    f"delay {fmt(worst_retry_delay)}s), however long retention is",
                    queue=name, evidence={"poison_budget_seconds": _round(budget, 3),
                                          "max_time_to_dlq_hours":
                                              pol["max_time_to_dlq_hours"]})

    # ordering / FIFO ------------------------------------------------------------
    if aud.check(q.get("ordering_required") is not None and q.get("fifo") is not None):
        if q["ordering_required"] and not q["fifo"]:
            aud.add("ordering-not-fifo", "fail",
                    f"queue {name!r} requires ordering but is not FIFO", queue=name)
    if q.get("fifo"):
        partitions = q.get("partitions", 1)
        services = [effective_processing_seconds(c) for c in qconsumers]
        if aud.check(arrival is not None and services and all(services)):
            worst = max(services)
            ceiling = partitions / worst  # head-of-line: 1 in flight per partition
            if arrival > ceiling:
                aud.add("fifo-head-of-line-ceiling", "fail",
                        f"FIFO ceiling {fmt(ceiling)}/s ({partitions} partition(s) / "
                        f"effective service {fmt(worst)}s) < arrival {fmt(arrival)}/s; "
                        f"adding consumers cannot help a single ordered stream",
                        queue=name, evidence={"ceiling_per_second": _round(ceiling),
                                              "partitions": partitions})
            elif arrival > ceiling * (1 - pol["min_headroom_ratio"]):
                aud.add("fifo-head-of-line-ceiling", "warning",
                        f"arrival {fmt(arrival)}/s is within headroom of the FIFO "
                        f"ceiling {fmt(ceiling)}/s ({partitions} partition(s))",
                        queue=name, evidence={"ceiling_per_second": _round(ceiling)})
        slots = [consumer_slots(c) for c in qconsumers]
        if aud.check(bool(slots) and all(s is not None for s in slots)):
            total_slots = sum(slots)
            if total_slots > partitions:
                aud.add("fifo-parallelism-exceeds-partitions", "warning",
                        f"consumer parallelism {total_slots} slots exceeds "
                        f"{partitions} FIFO partition(s); extra slots cannot run "
                        f"concurrently on an ordered stream",
                        queue=name, evidence={"parallel_slots": total_slots,
                                              "partitions": partitions,
                                              "consumers": len(qconsumers)})
        for c in qconsumers:
            if aud.check(True) and batch_parallel(c) and (c.get("batch_size") or 1) > 1:
                aud.add("fifo-parallel-batch-ordering", "fail",
                        f"consumer {c['name']!r} processes FIFO batches in parallel "
                        f"(batch_size {c['batch_size']}); in-batch parallelism breaks "
                        f"ordering", queue=name, consumer=c["name"],
                        evidence={"batch_size": c["batch_size"]})

    # dedup vs producer retry window: checked on every queue that declares
    # either side, not only FIFO (exactly-once claims included) ----------------
    dedup = q.get("dedup_window_seconds")
    retry_window = q.get("producer_retry_window_seconds")
    exactly_once = q.get("delivery_guarantee") == "exactly_once"
    if dedup is not None or retry_window is not None or q.get("fifo") or exactly_once:
        if aud.check(True):
            if not dedup:
                if q.get("fifo") or retry_window is not None or exactly_once:
                    aud.add("dedup-missing",
                            "fail" if exactly_once else "warning",
                            f"queue {name!r} has no dedup_window_seconds"
                            + (" but producers may retry for "
                               f"{fmt(retry_window)}s" if retry_window else ""),
                            queue=name)
            elif retry_window is None:
                _missing_evidence(aud, "producer_retry_window_seconds", queue=name)
            elif dedup < retry_window:
                aud.add("dedup-window-short", "fail",
                        f"dedup window {fmt(dedup)}s < producer retry window "
                        f"{fmt(retry_window)}s: a late producer retry becomes a duplicate",
                        queue=name, evidence={"dedup_window_seconds": dedup,
                                              "producer_retry_window_seconds": retry_window})

    # size / retention vs downtime / encryption --------------------------------
    limit, producer_max = q.get("max_message_size_bytes"), q.get("producer_max_message_size_bytes")
    if aud.check(limit is not None and producer_max is not None):
        if producer_max > limit:
            aud.add("message-size-exceeds-limit", "fail",
                    f"producer max message {producer_max}B exceeds queue limit {limit}B",
                    queue=name, evidence={"producer_max_bytes": producer_max,
                                          "limit_bytes": limit})
        elif producer_max > 0.9 * limit:
            aud.add("message-size-near-limit", "warning",
                    f"producer max message {producer_max}B is over 90% of the "
                    f"{limit}B limit", queue=name)
    downtime = q.get("max_consumer_downtime_seconds")
    if aud.check(downtime is not None and retention is not None):
        if retention < downtime:
            aud.add("retention-below-downtime", "fail",
                    f"retention {fmt(retention)}s < max consumer downtime "
                    f"{fmt(downtime)}s: messages expire during the outage",
                    queue=name, evidence={"retention_seconds": retention,
                                          "max_downtime_seconds": downtime})
        elif retention < 2 * downtime:
            aud.add("retention-tight-vs-downtime", "warning",
                    f"retention {fmt(retention)}s is under 2x max downtime "
                    f"{fmt(downtime)}s", queue=name)
    for field, rule in (("encryption_at_rest", "encryption-at-rest-off"),
                        ("encryption_in_transit", "encryption-in-transit-off")):
        if aud.check(pol["require_encryption"] and q.get(field) is not None) \
                and q[field] is False:
            aud.add(rule, "fail" if prod else "warning",
                    f"queue {name!r} has {field}=false", queue=name)

    # exactly-once claim ---------------------------------------------------------
    if aud.check(q.get("delivery_guarantee") is not None) and exactly_once:
        idem_ok = bool(qconsumers) and all(
            (c.get("idempotency") or {}).get("enabled")
            and str((c.get("idempotency") or {}).get("key_source") or "").strip()
            for c in qconsumers)
        dedup_ok = bool(dedup) and (retry_window is None or dedup >= retry_window)
        if not (dedup_ok and idem_ok):
            aud.add("exactly-once-unproven", "fail",
                    "exactly_once claimed but dedup window (covering the producer "
                    "retry window) and/or consumer idempotency with a key source "
                    "evidence is missing", queue=name)


def _audit_consumer(aud, c, q, pol, prod):
    """Audit one consumer. q is None for a ghost consumer (unknown queue):
    every queue-independent rule still runs; queue-dependent checks are
    counted as skipped."""
    name = c["name"]
    qname = q["name"] if q is not None else c["queue"]
    _validate_fields(aud, c, CONSUMER_REQUIRED, CONSUMER_OPTIONAL,
                     f"consumer {name!r}", queue=qname, consumer=name)
    timeout = q.get("visibility_timeout_seconds") if q else None
    retention = q.get("message_retention_seconds") if q else None
    guarantee = q.get("delivery_guarantee") if q else None
    pt = c.get("processing_time_seconds")
    if isinstance(pt, dict):
        _validate_fields(aud, pt, PROCESSING_FIELDS, set(),
                         f"consumer {name!r} processing_time_seconds",
                         queue=qname, consumer=name)
        vals = [pt.get(k) for k in ("p50", "p95", "p99", "max")]
        if aud.check(all(v is not None for v in vals)) and vals != sorted(vals):
            aud.add("inconsistent-percentiles", "fail",
                    f"processing percentiles p50/p95/p99/max = {vals} are not monotonic",
                    queue=qname, consumer=name,
                    evidence={"p50": vals[0], "p95": vals[1], "p99": vals[2], "max": vals[3]})
        bound = mean_lower_bound(pt)
        # Two skew shapes: a percentile mean bound far above p50 (capacity
        # math already uses the bound), and an extreme max tail hiding
        # behind flat percentiles (p50=p95=p99=1s, max=100s) -- the mean
        # bound cannot see the top <1%, but those messages still occupy
        # slots, blow visibility budgets, and stall ordered streams.
        p99, pmax = pt.get("p99"), pt.get("max")
        mean_skew = bound is not None and pt.get("p50") and bound > 2 * pt["p50"]
        tail_skew = p99 and pmax is not None and pmax >= 10 * p99
        if aud.check(bound is not None and pt.get("p50")) and (mean_skew or tail_skew):
            reasons = []
            if mean_skew:
                reasons.append(
                    f"mean processing time is at least {fmt(bound)}s "
                    f"(percentile lower bound) vs p50 {fmt(pt['p50'])}s; capacity "
                    f"math uses the mean bound, not p50")
            if tail_skew:
                reasons.append(
                    f"max processing time {fmt(pmax)}s is {fmt(pmax / p99)}x p99 "
                    f"{fmt(p99)}s; the extreme tail is invisible to percentile "
                    f"capacity math")
            aud.add("processing-time-skew", "warning",
                    "; ".join(reasons),
                    queue=qname, consumer=name,
                    evidence={"mean_lower_bound_seconds": _round(bound),
                              "p50_seconds": pt["p50"],
                              "p99_seconds": p99, "max_seconds": pmax,
                              "max_to_p99_ratio": _round(pmax / p99)
                              if tail_skew else None})
    else:
        aud.checks_skipped += 2  # percentiles + skew

    # critical optional evidence ---------------------------------------------
    retry_obj = c.get("retry") if isinstance(c.get("retry"), dict) else {}
    if "downstream_max_concurrency" not in c:
        _missing_evidence(aud, "downstream_max_concurrency",
                          queue=qname, consumer=name)
    if "failure_rate" not in c and (retry_obj.get("max_attempts") or 1) > 1:
        _missing_evidence(aud, "failure_rate", queue=qname, consumer=name)

    # visibility timeout vs percentiles ---------------------------------------
    hb = c.get("heartbeat")
    if isinstance(hb, dict):
        _validate_fields(aud, hb, HEARTBEAT_FIELDS, set(),
                         f"consumer {name!r} heartbeat", queue=qname, consumer=name)
        if hb.get("enabled"):
            interval = hb.get("interval_seconds")
            if aud.check(timeout is not None) and (not interval or interval * 3 > timeout):
                aud.add("heartbeat-interval",
                        "fail" if not interval or interval >= timeout else "warning",
                        f"heartbeat interval {fmt(interval)}s vs visibility timeout "
                        f"{fmt(timeout)}s: heartbeat at most every timeout/3",
                        queue=qname, consumer=name,
                        evidence={"interval_seconds": interval,
                                  "visibility_timeout_seconds": timeout})
    if aud.check(isinstance(pt, dict) and pt.get("p99") is not None and timeout is not None):
        p99, pmax = pt["p99"], pt.get("max")
        if timeout <= p99:
            if heartbeat_valid(c, timeout):
                aud.add("visibility-heartbeat-reliant", "warning",
                        f"timeout {fmt(timeout)}s <= p99 {fmt(p99)}s; only the heartbeat "
                        f"(every {fmt(hb.get('interval_seconds'))}s) prevents duplicates",
                        queue=qname, consumer=name,
                        evidence={"timeout_seconds": timeout, "p99_seconds": p99})
            else:
                aud.add("visibility-timeout-duplicate", "fail",
                        f"visibility timeout {fmt(timeout)}s <= p99 processing "
                        f"{fmt(p99)}s: at least 1% of messages are redelivered while "
                        f"still being processed (duplicates, possible double side effects)",
                        queue=qname, consumer=name,
                        evidence={"timeout_seconds": timeout, "p99_seconds": p99,
                                  "p95_seconds": pt.get("p95"), "max_seconds": pmax})
        elif timeout < pol["visibility_safety_factor"] * p99 or \
                (pmax is not None and timeout <= pmax):
            aud.add("visibility-timeout-tight", "warning",
                    f"visibility timeout {fmt(timeout)}s vs p99 {fmt(p99)}s / max "
                    f"{fmt(pmax)}s: below the {fmt(pol['visibility_safety_factor'])}x "
                    f"safety factor or under observed max",
                    queue=qname, consumer=name,
                    evidence={"timeout_seconds": timeout, "p99_seconds": p99,
                              "max_seconds": pmax})

    # retry policy --------------------------------------------------------------
    retry = c.get("retry")
    if isinstance(retry, dict):
        _validate_fields(aud, retry, RETRY_FIELDS, set(),
                         f"consumer {name!r} retry", queue=qname, consumer=name)
        attempts = retry.get("max_attempts")
        if aud.check(attempts is not None) and attempts > 20:
            aud.add("retry-attempts-excessive",
                    "fail" if attempts > 100 else "warning",
                    f"max_attempts={attempts}: excessive retries amplify outages "
                    f"and delay poison quarantine",
                    queue=qname, consumer=name, evidence={"max_attempts": attempts})
        if aud.check(attempts is not None) and attempts > 1:
            backoff = retry.get("backoff")
            initial = retry.get("initial_delay_seconds")
            cap = retry.get("max_delay_seconds")
            # Effective first delay after the cap: initial=10, max_delay=0 is
            # zero backoff whatever the declared shape says.
            effective_first = min(initial, cap) \
                if initial is not None and cap is not None else initial
            if backoff == "none" or not effective_first:
                aud.add("retry-no-backoff", "fail",
                        f"max_attempts={attempts} with backoff={backoff!r}, initial "
                        f"delay {fmt(initial)}s and max delay {fmt(cap)}s gives an "
                        f"effective first retry delay of {fmt(effective_first or 0)}s; "
                        f"that hammers a failing dependency",
                        queue=qname, consumer=name,
                        evidence={"effective_first_delay_seconds": effective_first or 0})
            else:
                if aud.check(cap is not None and initial is not None) and cap < initial:
                    aud.add("retry-delay-cap-below-initial", "warning",
                            f"max_delay_seconds {fmt(cap)}s is below "
                            f"initial_delay_seconds {fmt(initial)}s; the cap "
                            f"silently overrides the declared backoff",
                            queue=qname, consumer=name)
                if backoff == "fixed":
                    aud.add("retry-fixed-backoff", "warning",
                            "fixed retry backoff; exponential with jitter rides out "
                            "dependency outages better", queue=qname, consumer=name)
                if aud.check(retry.get("jitter") is not None) and not retry["jitter"]:
                    aud.add("retry-no-jitter", "warning",
                            "retry backoff without jitter: consumers retry in lockstep "
                            "(thundering herd)", queue=qname, consumer=name)
            delay = total_retry_delay(retry)
            if aud.check(retention is not None) and delay >= retention:
                aud.add("retry-delay-exceeds-retention", "fail",
                        f"total retry delay {fmt(delay)}s >= retention "
                        f"{fmt(retention)}s", queue=qname, consumer=name,
                        evidence={"total_retry_delay_seconds": _round(delay, 3)})
            if aud.check(True) and delay > pol["max_time_to_dlq_hours"] * 3600:
                aud.add("retry-delay-too-long", "fail",
                        f"total retry delay {fmt(delay / 3600)}h exceeds the "
                        f"{fmt(pol['max_time_to_dlq_hours'])}h time-to-DLQ budget",
                        queue=qname, consumer=name,
                        evidence={"total_retry_delay_seconds": _round(delay, 3)})

    # batch / prefetch ------------------------------------------------------------
    batch = c.get("batch_size")
    if aud.check(batch is not None and c.get("partial_batch_failure") is not None):
        if batch > 1 and not c["partial_batch_failure"]:
            aud.add("batch-whole-redelivery",
                    "fail" if batch >= 10 else "warning",
                    f"batch_size={batch} without partial-batch failure reporting: one "
                    f"bad message redelivers all {batch} (duplicates + poison blocks batch)",
                    queue=qname, consumer=name, evidence={"batch_size": batch})
    in_flight = c.get("max_in_flight")
    downstream = c.get("downstream_max_concurrency")
    if aud.check(in_flight is not None and downstream is not None) \
            and in_flight > downstream:
        aud.add("prefetch-exceeds-downstream", "fail",
                f"max_in_flight {in_flight} > downstream capacity {downstream}: "
                f"the queue drains into an overloaded dependency",
                queue=qname, consumer=name,
                evidence={"max_in_flight": in_flight, "downstream_max_concurrency": downstream})
    slots = consumer_slots(c)
    if aud.check(in_flight is not None and bool(slots) and isinstance(pt, dict)
                 and pt.get("p95") is not None and timeout is not None):
        # Messages beyond the parallel slot count wait inside the consumer;
        # the last prefetched message starts after ceil(in_flight/slots) waves.
        waves = math.ceil(in_flight / slots)
        wait = (waves - 1) * pt["p95"]
        if wait + pt["p95"] > timeout and waves > 1:
            aud.add("prefetch-visibility-risk", "fail",
                    f"max_in_flight {in_flight} over {slots} slots = {waves} waves; "
                    f"last message waits ~{fmt(wait)}s + p95 {fmt(pt['p95'])}s > "
                    f"visibility timeout {fmt(timeout)}s",
                    queue=qname, consumer=name,
                    evidence={"max_in_flight": in_flight, "slots": slots,
                              "estimated_wait_seconds": _round(wait, 3)})

    # idempotency -------------------------------------------------------------------
    idem = c.get("idempotency")
    if isinstance(idem, dict):
        _validate_fields(aud, idem, {"enabled"}, {"key_source"},
                         f"consumer {name!r} idempotency", queue=qname, consumer=name)
        if aud.check(True) and idem.get("enabled") and \
                not str(idem.get("key_source") or "").strip():
            aud.add("idempotency-key-source-missing",
                    "fail" if guarantee == "exactly_once" else "warning",
                    "idempotency is enabled but key_source is empty/missing; "
                    "there is no dedupe key to dedupe on",
                    queue=qname, consumer=name)
    if aud.check(guarantee is not None) and guarantee == "at_least_once":
        if not (isinstance(idem, dict) and idem.get("enabled")):
            aud.add("idempotency-missing", "fail" if prod else "warning",
                    "at-least-once delivery but consumer idempotency is not enabled; "
                    "every duplicate is a repeated side effect",
                    queue=qname, consumer=name)

    # autoscaling consistency ---------------------------------------------------------
    auto_obj = c.get("autoscaling")
    if isinstance(auto_obj, dict):
        _validate_fields(aud, auto_obj, AUTOSCALING_FIELDS, set(),
                         f"consumer {name!r} autoscaling", queue=qname, consumer=name)
        mn = auto_obj.get("min_instances")
        mx = auto_obj.get("max_instances")
        cur = auto_obj.get("current_instances")
        if aud.check(None not in (mn, mx, cur)) and not (mn <= cur <= mx):
            aud.add("autoscaling-inconsistent",
                    "fail" if auto_obj.get("enabled") else "warning",
                    f"autoscaling min={mn}, current={cur}, max={mx} violates "
                    f"min <= current <= max; capacity math cannot be trusted",
                    queue=qname, consumer=name,
                    evidence={"min_instances": mn, "current_instances": cur,
                              "max_instances": mx})
    else:
        aud.checks_skipped += 1


# --------------------------------------------------------------------------
# Waivers: audited, expiring, never for hard floors, never clean PASS
# --------------------------------------------------------------------------
def _normalize_identity(value):
    """Normalize a waiver approver/requester for self-approval comparison.

    NFKC-folded, stripped, case-folded, and stripped of Unicode format
    characters (category Cf: zero-width space/joiner/non-joiner, BOM, word
    joiner, soft hyphen, ...) so "lead-a\\u200b" cannot approve "lead-a".
    Returns "" for non-strings and for names made only of such characters.
    """
    if not isinstance(value, str):
        return ""
    folded = unicodedata.normalize("NFKC", value)
    visible = "".join(ch for ch in folded
                      if unicodedata.category(ch) != "Cf")
    return visible.strip().casefold()


def _waiver_scope_repr(value):
    """Repr a waiver rule/queue for a finding message, safely.

    Strings keep their repr (masking pseudonymizes known queue names and
    redacts unknown rule names). A non-string value is hostile input: its
    repr would embed arbitrary nested keys/values (e.g. a dict queue
    {"secret": "hunter2"}) that masking cannot know to redact, so only
    its type is named, never its contents.
    """
    if isinstance(value, str) or value is None:
        return repr(value)
    return f"<non-string {type(value).__name__}>"


def _apply_waivers(aud, waivers, pol, now):
    # Only findings that existed before waiver processing can be waived:
    # waiver-invalid / waiver-unused can never waive themselves or each other.
    # Index them by exact scope so matching is O(findings + waivers)
    # instead of O(waivers x findings) at fleet scale.
    by_scope = {}
    for f in aud.findings:
        by_scope.setdefault((f["rule"], f["queue"], f["consumer"]),
                            []).append(f)
    used = set()
    for i, w in enumerate(waivers):
        label = f"waivers[{i}]"
        if not isinstance(w, dict):
            aud.add("waiver-invalid", "fail",
                    f"{label} is not a JSON object; not applied")
            continue
        problems = []
        rule, queue, consumer = w.get("rule"), w.get("queue"), w.get("consumer")
        approver, requester = w.get("approver"), w.get("requester")
        reason = w.get("reason")
        # Hostile types (list/dict rule) must be a clean waiver-invalid,
        # never an unhashable-membership TypeError traceback.
        if not isinstance(rule, str) or rule not in RULES:
            problems.append(f"unknown rule {_waiver_scope_repr(rule)}")
        elif rule in HARD_FLOOR_RULES:
            problems.append(f"rule {rule!r} is a hard floor and cannot be waived")
        if isinstance(rule, str) and rule in GLOBAL_WAIVABLE_RULES:
            if queue is not None:
                problems.append(f"rule {rule!r} is global; queue must be null")
            if consumer is not None:
                problems.append(f"rule {rule!r} is global; consumer must be null")
        else:
            if not isinstance(queue, str) or not queue.strip():
                problems.append("queue scope is required")
            if isinstance(rule, str) and rule in CONSUMER_LEVEL_RULES and \
                    (not isinstance(consumer, str) or not consumer.strip()):
                problems.append(
                    f"rule {rule!r} is consumer-level; consumer scope is required "
                    f"(consumer: null never blanket-waives every consumer)")
            if consumer is not None and not isinstance(consumer, str):
                problems.append("consumer scope must be a string or null")
        approver_id = _normalize_identity(approver)
        requester_id = _normalize_identity(requester)
        if not approver_id or not requester_id:
            problems.append("approver and requester are required")
        elif approver_id == requester_id:
            problems.append("approver must differ from requester (no self-approval)")
        if not isinstance(reason, str) or len(reason.strip()) < 10:
            problems.append("a reason of at least 10 characters is required")
        elif len(reason) > 2000:
            problems.append("reason exceeds 2000 characters")
        expires = None
        try:
            expires = parse_time(w.get("expires_at"), f"{label}.expires_at")
        except InputError:
            problems.append("expires_at must be an ISO-8601 timestamp with UTC offset")
        if expires is not None:
            if expires <= now:
                problems.append("waiver is expired")
            elif expires - now > timedelta(days=pol["max_waiver_days"]):
                problems.append(
                    f"waiver expiry exceeds the {fmt(pol['max_waiver_days'])}-day cap")
        if problems:
            aud.add("waiver-invalid", "fail",
                    f"{label} (rule={_waiver_scope_repr(rule)}, "
                    f"queue={_waiver_scope_repr(queue)}) not applied: "
                    + "; ".join(problems),
                    queue=queue if isinstance(queue, str) else None,
                    consumer=consumer if isinstance(consumer, str) else None,
                    evidence={"waiver_rule": rule if isinstance(rule, str) else None})
            continue
        matched = False
        # Scope must match exactly: a queue-scoped waiver never waives a
        # consumer-scoped finding of the same rule, or vice versa. The
        # (rule, queue, consumer) index bucket is exactly that scope.
        for f in by_scope.get((rule, queue, consumer), ()):
            if not f["waived"]:
                f["waived"] = True
                f["waiver"] = {"approver": approver, "requester": requester,
                               "expires_at": w["expires_at"], "reason": reason}
                matched = True
        if matched:
            used.add(i)
        else:
            aud.add("waiver-unused", "warning",
                    f"{label} (rule={_waiver_scope_repr(rule)}, "
                    f"queue={_waiver_scope_repr(queue)}) matches no finding",
                    queue=queue if isinstance(queue, str) else None,
                    consumer=consumer if isinstance(consumer, str) else None,
                    evidence={"waiver_rule": rule})
    return used


# --------------------------------------------------------------------------
# Report, fingerprint, masking, rendering
# --------------------------------------------------------------------------
def _normalize(node):
    if isinstance(node, dict):
        return {k: _normalize(node[k]) for k in sorted(node)}
    if isinstance(node, list):
        return [_normalize(v) for v in node]
    if isinstance(node, float) and node == int(node) and abs(node) < 1e15:
        return int(node)
    return node


def fingerprint(export, policy, waivers=None, effective_policy=None):
    """Canonical, order-insensitive fingerprint of export + policy + waivers.

    generated_at is excluded: re-exporting the same configuration later is
    the same configuration. Waivers are included: they change the verdict,
    so they must change the fingerprint. Both the raw policy and the
    effective (hard-floor-clamped) policy are hashed: hashing only the
    clamped policy would collide a weakening attempt (min_headroom 0.05,
    FAIL) with the compliant floor value (0.1, PASS).
    """
    exp = json.loads(json.dumps(export))
    if isinstance(exp, dict):
        exp.pop("generated_at", None)
        for key in ("queues", "consumers"):
            if isinstance(exp.get(key), list):
                exp[key] = sorted(
                    exp[key],
                    key=lambda o: str(o.get("name", ""))
                    if isinstance(o, dict) else "")
    waiver_list = sorted(
        (waivers or []),
        key=lambda w: json.dumps(_normalize(w), sort_keys=True,
                                 ensure_ascii=False, default=str))
    payload = {"export": exp, "policy": policy, "waivers": waiver_list}
    if effective_policy is not None:
        payload["effective_policy"] = effective_policy
    canonical = json.dumps(
        _normalize(payload),
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _report(aud, export, raw_policy, eff_policy, metrics, queues, consumers,
            waivers=None):
    findings = sorted(aud.findings,
                      key=lambda f: ({"fail": 0, "warning": 1}[f["severity"]],
                                     f["rule"], f["queue"] or "", f["consumer"] or ""))
    active_fail = [f for f in findings if f["severity"] == "fail" and not f["waived"]]
    active_warn = [f for f in findings if f["severity"] == "warning" and not f["waived"]]
    waived = [f for f in findings if f["waived"]]
    if active_fail:
        verdict, exit_code = "FAIL", 3
    elif active_warn or waived:
        verdict, exit_code = "PASS_WITH_WARNINGS", 2
    else:
        verdict, exit_code = "PASS", 0
    plan = []
    seen = set()
    for f in findings:
        if f["waived"]:
            continue
        key = (f["rule"], f["queue"], f["consumer"])
        if key in seen:
            continue
        seen.add(key)
        plan.append({"priority": len(plan) + 1, "rule": f["rule"],
                     "severity": f["severity"], "queue": f["queue"],
                     "consumer": f["consumer"], "action": f["remediation"]})
    queue_name_set = {q["name"] for q in queues}
    return {
        "tool": "message-queue-dlq-backpressure-guard",
        "version": VERSION,
        "verdict": verdict,
        "exit_code": exit_code,
        "environment": export.get("environment"),
        "fingerprint": fingerprint(export, raw_policy, waivers,
                                   effective_policy=eff_policy),
        "summary": {
            "queues": len(queues),
            "consumers": len(consumers),
            # Hoisted set: rebuilding it per consumer is quadratic at scale.
            "queue_consumer_pairs": sum(
                1 for c in consumers if c["queue"] in queue_name_set),
            "checks_run": aud.checks_run,
            "checks_skipped_missing_data": aud.checks_skipped,
            "findings": len(findings),
            "failures": len(active_fail),
            "warnings": len(active_warn),
            "waived": len(waived),
        },
        "metrics": _sanitize(metrics),
        "findings": findings,
        "remediation_plan": plan,
    }


# Report fields whose values are tool vocabulary, never user names: masking
# must not corrupt them even when a queue is literally named "fail".
# Report fields whose values are tool vocabulary, never user names: masking
# must not corrupt them even when a queue is literally named "fail".
# title/remediation/action are fixed rule text; field/policy_key/
# waiver_rule/expected_environment carry vocabulary (unknown-field and
# unknown waiver-rule values are redacted structurally before the walk).
_MASK_SKIP_KEYS = {"severity", "rule", "verdict", "environment", "tool",
                   "version", "exit_code", "waived", "masked", "priority",
                   "expires_at", "title", "remediation", "action",
                   "field", "policy_key", "waiver_rule",
                   "expected_environment"}


def _name_variants(name):
    """Raw name plus the escaped forms it takes inside finding messages.

    Messages embed names with !r, so a name containing a backslash, newline
    or tab appears repr-escaped ('a\\nb' as literal characters), and JSON
    escaping differs again. Masking only the raw form would leak those
    names intact inside the escaped text.
    """
    variants = {name, repr(name)[1:-1],
                json.dumps(name, ensure_ascii=False)[1:-1],
                json.dumps(name, ensure_ascii=True)[1:-1]}
    return {v for v in variants if v}


def mask_report(report, export):
    """Structurally pseudonymize a report for sharing.

    Queue/consumer/DLQ names (from the export and from finding scopes,
    including waiver scopes for queues not in the export) become
    queue-001/consumer-001/dlq-001 -- in raw, repr-escaped and JSON-escaped
    forms; unknown-field names and unknown waiver-rule names are redacted;
    waiver approver/requester become person-001... and waiver reasons are
    redacted wholesale; the fingerprint is replaced with "masked" (its
    value would let a holder confirm a guessed configuration).
    Replacement is structural -- field-aware with token boundaries --
    never a blind substring swap over serialized JSON, so a queue
    named "fail" cannot corrupt severities.
    Text masking is a single combined-regex pass per string (never one
    regex per name per string, which is quadratic at fleet scale).
    """
    import copy as _copy
    report = _copy.deepcopy(report)
    # Redact user-controlled vocabulary that is not a queue/consumer/DLQ
    # name before the walk: unknown field names and unknown waiver rules
    # appear verbatim in messages and evidence.
    for f in report.get("findings") or []:
        if not isinstance(f, dict):
            continue
        evidence = f.get("evidence") if isinstance(f.get("evidence"), dict) else {}
        if f.get("rule") == "unknown-field" and isinstance(evidence.get("field"), str):
            secret = evidence["field"]
            if isinstance(f.get("message"), str):
                f["message"] = f["message"].replace(
                    repr(secret), "'masked-field'").replace(secret, "masked-field")
            evidence["field"] = "masked-field"
        if f.get("rule") in ("waiver-invalid", "waiver-unused"):
            waiver_rule = evidence.get("waiver_rule")
            if isinstance(waiver_rule, str) and waiver_rule not in RULES:
                if isinstance(f.get("message"), str):
                    f["message"] = f["message"].replace(
                        repr(waiver_rule), "'masked-rule'").replace(
                        waiver_rule, "masked-rule")
                evidence["waiver_rule"] = "masked-rule"
    names = {"queue": set(), "consumer": set(), "dlq": set()}
    for q in export.get("queues") or []:
        if not isinstance(q, dict):
            continue
        if isinstance(q.get("name"), str):
            names["queue"].add(q["name"])
        if isinstance(q.get("dlq"), dict) and isinstance(q["dlq"].get("name"), str):
            names["dlq"].add(q["dlq"]["name"])
    for c in export.get("consumers") or []:
        if not isinstance(c, dict):
            continue
        if isinstance(c.get("name"), str):
            names["consumer"].add(c["name"])
        if isinstance(c.get("queue"), str):
            names["queue"].add(c["queue"])
    for f in report.get("findings") or []:
        if not isinstance(f, dict):
            continue
        if isinstance(f.get("queue"), str):
            names["queue"].add(f["queue"])
        if isinstance(f.get("consumer"), str):
            names["consumer"].add(f["consumer"])
    mapping = {}
    for kind in ("queue", "consumer", "dlq"):
        for i, name in enumerate(sorted(names[kind]), 1):
            # A name shared across kinds keeps its first (queue) pseudonym.
            mapping.setdefault(name, f"{kind}-{i:03d}")
    # Escaped variants map to the same pseudonym; a raw name always wins
    # over another name's escaped variant if they collide.
    variant_mapping = dict(mapping)
    for name, pseudonym in mapping.items():
        for variant in _name_variants(name):
            variant_mapping.setdefault(variant, pseudonym)
    people = {}

    def person(value):
        if value not in people:
            people[value] = f"person-{len(people) + 1:03d}"
        return people[value]

    if variant_mapping:
        combined = re.compile(
            r"(?<![A-Za-z0-9_-])(?:"
            + "|".join(re.escape(v) for v in
                       sorted(variant_mapping, key=len, reverse=True))
            + r")(?![A-Za-z0-9_-])")

        def mask_text(text):
            return combined.sub(lambda m: variant_mapping[m.group(0)], text)
    else:
        def mask_text(text):
            return text

    def walk(node, key=None):
        if key in _MASK_SKIP_KEYS:
            return node
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                # Dict keys are tool vocabulary except metrics queue names,
                # which are exact mapping hits; never regex-scan keys.
                new_key = mapping[k] if k in mapping else k
                if k in ("approver", "requester") and isinstance(v, str):
                    out[new_key] = person(v)
                elif k == "reason" and isinstance(v, str):
                    out[new_key] = "[masked reason]"
                elif k == "fingerprint":
                    out[new_key] = "masked"
                else:
                    out[new_key] = walk(v, key=k)
            return out
        if isinstance(node, list):
            return [walk(v) for v in node]
        if isinstance(node, str):
            # Exact hit first, lazily: evaluating mask_text as a dict.get
            # default would regex-scan every string even on exact hits.
            if node in mapping:
                return mapping[node]
            return mask_text(node)
        return node

    masked = walk(report)
    masked["masked"] = True
    return masked


def _md_escape(text):
    """Escape user-controlled text for Markdown (pipes/newlines/backticks)."""
    text = str(text).replace("\\", "\\\\")
    text = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return text.replace("|", "\\|").replace("`", "\\`")


def render_markdown(report):
    lines = [f"# Message Queue DLQ & Backpressure Guard — {report['verdict']}",
             "",
             f"- Environment: `{report.get('environment')}`",
             f"- Fingerprint: `{report['fingerprint']}`",
             f"- Queues/consumers: {report['summary']['queues']}/"
             f"{report['summary']['consumers']}  |  checks run: "
             f"{report['summary']['checks_run']} (skipped, missing data: "
             f"{report['summary']['checks_skipped_missing_data']})",
             f"- Failures: {report['summary']['failures']}  |  warnings: "
             f"{report['summary']['warnings']}  |  waived: {report['summary']['waived']}",
             ""]
    if report["metrics"]:
        lines += ["## Per-queue math", "",
                  "| Queue | Arrival/s | Capacity/s | Utilization | Lag growth/h | "
                  "Drain (h) | Poison budget (s) |",
                  "|---|---|---|---|---|---|---|"]
        for name in sorted(report["metrics"]):
            m = report["metrics"][name]
            util = f"{m['utilization'] * 100:.1f}%" if m["utilization"] is not None else "n/a"
            lines.append(
                f"| {_md_escape(name)} | {fmt(m['arrival_rate_per_second'])} | "
                f"{fmt(m['capacity_per_second'])} | {util} | "
                f"{fmt(m['lag_growth_per_hour'])} | {fmt(m['backlog_drain_hours'])} | "
                f"{fmt(m['poison_budget_seconds'])} |")
        lines.append("")
    if report["findings"]:
        lines += ["## Findings", ""]
        for f in report["findings"]:
            scope = f["queue"] or "-"
            if f["consumer"]:
                scope += f" / {f['consumer']}"
            tag = "WAIVED" if f["waived"] else f["severity"].upper()
            lines.append(f"- **[{tag}] {f['rule']}** ({_md_escape(scope)}): "
                         f"{_md_escape(f['message'])}")
            lines.append(f"  - Fix: {_md_escape(f['remediation'])}")
        lines.append("")
    if report["remediation_plan"]:
        lines += ["## Prioritized remediation plan", ""]
        for step in report["remediation_plan"]:
            scope = step["queue"] or "-"
            if step["consumer"]:
                scope += f" / {step['consumer']}"
            lines.append(f"{step['priority']}. [{step['severity']}] "
                          f"{step['rule']} ({_md_escape(scope)}): "
                          f"{_md_escape(step['action'])}")
        lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Self-consistent example (template) -- must PASS check
# --------------------------------------------------------------------------
def template_export(now):
    stamp = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "schema_version": 1,
        "generated_at": stamp,
        "environment": "prod",
        "queues": [
            {
                "name": "orders", "provider": "sqs", "fifo": False,
                "ordering_required": False,
                "visibility_timeout_seconds": 120,
                "message_retention_seconds": 1209600,
                "max_message_size_bytes": 262144,
                "producer_max_message_size_bytes": 65536,
                "max_receive_count": 5,
                "dlq": {"name": "orders-dlq", "retention_seconds": 1209600,
                        "alarm": {"enabled": True, "threshold_messages": 1},
                        "redrive": {"enabled": True, "max_messages_per_second": 5,
                                    "requires_fix_confirmation": True}},
                "encryption_at_rest": True, "encryption_in_transit": True,
                "delivery_guarantee": "at_least_once",
                "arrival_rate_per_second": 40,
                "peak_arrival_rate_per_second": 55,
                "backlog_messages": 7200,
                "max_consumer_downtime_seconds": 86400,
            },
            {
                "name": "payments-fifo", "provider": "sqs", "fifo": True,
                "ordering_required": True, "partitions": 20,
                "visibility_timeout_seconds": 90,
                "message_retention_seconds": 604800,
                "max_message_size_bytes": 262144,
                "producer_max_message_size_bytes": 32768,
                "max_receive_count": 4,
                "dlq": {"name": "payments-dlq", "retention_seconds": 604800,
                        "alarm": {"enabled": True, "threshold_messages": 1},
                        "redrive": {"enabled": True, "max_messages_per_second": 2,
                                    "requires_fix_confirmation": True}},
                "encryption_at_rest": True, "encryption_in_transit": True,
                "delivery_guarantee": "at_least_once",
                "arrival_rate_per_second": 10,
                "peak_arrival_rate_per_second": 14,
                "backlog_messages": 600,
                "max_consumer_downtime_seconds": 43200,
                "dedup_window_seconds": 3600,
                "producer_retry_window_seconds": 900,
            },
        ],
        "consumers": [
            {
                "name": "orders-worker", "queue": "orders",
                "concurrency": 10, "batch_size": 5, "batch_processing": "parallel",
                "partial_batch_failure": True,
                "processing_time_seconds": {"p50": 0.5, "p95": 2, "p99": 5, "max": 20},
                "heartbeat": {"enabled": True, "interval_seconds": 30},
                "max_in_flight": 50, "downstream_max_concurrency": 100,
                "failure_rate": 0.02,
                "retry": {"max_attempts": 4, "backoff": "exponential",
                          "initial_delay_seconds": 2, "max_delay_seconds": 60,
                          "jitter": True},
                "idempotency": {"enabled": True, "key_source": "message_id"},
                "autoscaling": {"enabled": True, "min_instances": 2,
                                "max_instances": 10, "current_instances": 2},
            },
            {
                "name": "payments-worker", "queue": "payments-fifo",
                "concurrency": 5, "batch_size": 1, "batch_processing": "sequential",
                "partial_batch_failure": True,
                "processing_time_seconds": {"p50": 0.4, "p95": 1.5, "p99": 4, "max": 10},
                "heartbeat": None,
                "max_in_flight": 10, "downstream_max_concurrency": 50,
                "failure_rate": 0.01,
                "retry": {"max_attempts": 3, "backoff": "exponential",
                          "initial_delay_seconds": 1, "max_delay_seconds": 30,
                          "jitter": True},
                "idempotency": {"enabled": True, "key_source": "payment_id"},
                "autoscaling": {"enabled": True, "min_instances": 1,
                                "max_instances": 6, "current_instances": 2},
            },
        ],
    }


def template_policy():
    policy = dict(POLICY_DEFAULTS)
    # Pin the environment: without a pin it is self-declared by the export.
    policy["expected_environment"] = "prod"
    policy["waivers"] = []
    return policy


# --------------------------------------------------------------------------
# CLI (usage errors exit 1, never argparse's default 2)
# --------------------------------------------------------------------------
class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"error: {message}", file=sys.stderr)
        raise SystemExit(1)


def build_parser():
    parser = _Parser(prog="message_queue_guard.py",
                     description="Message Queue DLQ & Backpressure Guard "
                                 "(offline, read-only).")
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="command")

    def common(p):
        p.add_argument("export", help="queue/consumer export JSON")
        p.add_argument("--policy", help="policy JSON (defaults + hard floors apply)")
        p.add_argument("--format", choices=("json", "md"), default="json")
        p.add_argument("--masked", action="store_true",
                       help="pseudonymize queue/consumer/DLQ names in the report")
        p.add_argument("--now", help="ISO-8601 'now' override (deterministic CI/tests)")

    common(sub.add_parser("check", help="audit an export; exit 0/2/3, 1 on input error"))
    common(sub.add_parser("plan", help="prioritized remediation plan (same exit codes)"))
    tpl = sub.add_parser("template", help="print a healthy example export (passes check)")
    tpl.add_argument("--policy", action="store_true",
                     help="print the default policy template instead")
    tpl.add_argument("--now", help="ISO-8601 timestamp for generated_at")
    exp = sub.add_parser("explain", help="explain one rule id (or list all with no id)")
    exp.add_argument("rule", nargs="?")
    return parser


def _run_audit(args):
    export = load_json_file(args.export, "export")
    policy_data = load_json_file(args.policy, "policy") if args.policy else None
    policy, waivers = load_policy(policy_data)
    now = parse_time(args.now, "--now") if args.now else datetime.now(timezone.utc)
    report = audit(export, policy, waivers, now)
    if args.masked:
        report = mask_report(report, export)
    return report


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_usage(sys.stderr)
        return 1
    try:
        if args.command == "template":
            now = parse_time(args.now, "--now") if args.now else datetime.now(timezone.utc)
            payload = template_policy() if args.policy else template_export(now)
            print(json.dumps(payload, indent=2, allow_nan=False))
            return 0
        if args.command == "explain":
            if args.rule is None:
                for rid in sorted(RULES):
                    print(f"{rid}: {RULES[rid][0]}")
                return 0
            if args.rule not in RULES:
                print(f"error: unknown rule {args.rule!r}", file=sys.stderr)
                return 1
            title, remediation, hard = RULES[args.rule]
            print(f"{args.rule}\n  {title}\n  Fix: {remediation}\n"
                  f"  Hard floor (never waivable): {'yes' if hard else 'no'}")
            return 0
        report = _run_audit(args)
        if args.command == "plan":
            if args.format == "md":
                print(render_markdown(report))
            else:
                print(json.dumps({
                    "verdict": report["verdict"], "exit_code": report["exit_code"],
                    "fingerprint": report["fingerprint"],
                    "metrics": report["metrics"],
                    "remediation_plan": report["remediation_plan"],
                }, indent=2, ensure_ascii=False, allow_nan=False))
        elif args.format == "md":
            print(render_markdown(report))
        else:
            print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
        return report["exit_code"]
    except InputError as exc:
        if getattr(args, "masked", False):
            # Error text can embed queue/consumer names; masked output is
            # for sharing, so the detail stays local.
            print("error: input error (details withheld in --masked mode; "
                  "re-run without --masked locally to see them)",
                  file=sys.stderr)
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1
    except (ValueError, OverflowError, RecursionError, TypeError, KeyError) as exc:
        # Defensive: hostile magnitudes/types must never produce a traceback
        # or invalid JSON; they are input errors. (Primary defense is the
        # isinstance guards in validation; this is the last-resort net.)
        if getattr(args, "masked", False):
            print("error: input error (details withheld in --masked mode; "
                  "re-run without --masked locally to see them)",
                  file=sys.stderr)
        else:
            print(f"error: input could not be audited safely: {exc}",
                  file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 1


if __name__ == "__main__":
    sys.exit(main())
