"""Tests for message_queue_guard. Run: python3 -m pytest tests/ -q
or: python3 -m unittest discover -s tests -v (stdlib only)."""
import copy
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import message_queue_guard as g  # noqa: E402

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
SCRIPT = os.path.join(ROOT, "scripts", "message_queue_guard.py")


def healthy():
    return g.template_export(NOW)


def run(export, policy=None, waivers=None, now=NOW):
    pol, w = g.load_policy(policy)
    if waivers is not None:
        w = waivers
    return g.audit(export, pol, w, now)


def rules(report):
    return [f["rule"] for f in report["findings"]]


def severities(report, rule):
    return [f["severity"] for f in report["findings"] if f["rule"] == rule]


def q0(export):
    return export["queues"][0]


def c0(export):
    return export["consumers"][0]


def waiver(rule="dlq-alarm-missing", queue="orders", **over):
    w = {"rule": rule, "queue": queue, "approver": "lead-a",
         "requester": "eng-b", "expires_at": "2027-01-15T00:00:00Z",
         "reason": "alarm migration in progress, ticket MQ-123"}
    w.update(over)
    return w


class TestHealthyAndVerdicts(unittest.TestCase):
    def test_template_passes_clean(self):
        r = run(healthy())
        self.assertEqual(r["verdict"], "PASS")
        self.assertEqual(r["exit_code"], 0)
        self.assertEqual(r["findings"], [])

    def test_summary_denominators(self):
        r = run(healthy())
        s = r["summary"]
        self.assertEqual((s["queues"], s["consumers"], s["queue_consumer_pairs"]), (2, 2, 2))
        self.assertGreater(s["checks_run"], 40)
        self.assertEqual(s["checks_skipped_missing_data"], 0)

    def test_capacity_math(self):
        r = run(healthy())
        m = r["metrics"]["orders"]
        self.assertEqual(m["capacity_per_second"], 200.0)  # 2 inst x 10 conc x 5 batch / 0.5 p50
        self.assertEqual(m["utilization"], 0.2)
        self.assertEqual(m["lag_growth_per_hour"], 0.0)
        self.assertAlmostEqual(m["backlog_drain_hours"], 7200 / 160 / 3600)
        self.assertEqual(m["poison_budget_seconds"], 614.0)  # 5x120 + 2+4+8

    def test_warning_only_exit_2(self):
        e = healthy(); c0(e)["retry"]["jitter"] = False
        r = run(e)
        self.assertEqual((r["verdict"], r["exit_code"]), ("PASS_WITH_WARNINGS", 2))

    def test_failure_exit_3(self):
        e = healthy(); q0(e)["dlq"] = None
        r = run(e)
        self.assertEqual((r["verdict"], r["exit_code"]), ("FAIL", 3))

    def test_remediation_plan_prioritized_failures_first(self):
        e = healthy()
        q0(e)["dlq"] = None
        c0(e)["retry"]["jitter"] = False
        r = run(e)
        self.assertEqual(r["remediation_plan"][0]["severity"], "fail")
        self.assertEqual([p["priority"] for p in r["remediation_plan"]],
                         list(range(1, len(r["remediation_plan"]) + 1)))


class TestVisibilityTimeout(unittest.TestCase):
    def test_timeout_equal_p99_fails(self):
        e = healthy(); c0(e)["heartbeat"] = None
        q0(e)["visibility_timeout_seconds"] = 5  # == p99
        r = run(e)
        self.assertEqual(severities(r, "visibility-timeout-duplicate"), ["fail"])

    def test_timeout_below_p99_fails(self):
        e = healthy(); c0(e)["heartbeat"] = None
        q0(e)["visibility_timeout_seconds"] = 4
        self.assertIn("visibility-timeout-duplicate", rules(run(e)))

    def test_timeout_just_above_p99_but_below_safety_warns(self):
        e = healthy(); c0(e)["heartbeat"] = None
        q0(e)["visibility_timeout_seconds"] = 6  # > p99=5, < 1.5*5=7.5, <= max=20
        r = run(e)
        self.assertIn("visibility-timeout-tight", rules(r))
        self.assertNotIn("visibility-timeout-duplicate", rules(r))

    def test_timeout_above_max_and_safety_ok(self):
        e = healthy(); c0(e)["heartbeat"] = None
        q0(e)["visibility_timeout_seconds"] = 21
        r = run(e)
        self.assertNotIn("visibility-timeout-tight", rules(r))
        self.assertNotIn("visibility-timeout-duplicate", rules(r))

    def test_valid_heartbeat_mitigates_to_warning(self):
        e = healthy()
        q0(e)["visibility_timeout_seconds"] = 5
        c0(e)["max_in_flight"] = 20  # one wave: no prefetch wait
        c0(e)["heartbeat"] = {"enabled": True, "interval_seconds": 1}  # 1*3 <= 5
        r = run(e)
        self.assertIn("visibility-heartbeat-reliant", rules(r))
        self.assertNotIn("visibility-timeout-duplicate", rules(r))
        self.assertEqual(r["exit_code"], 2)

    def test_slow_heartbeat_does_not_mitigate(self):
        e = healthy()
        q0(e)["visibility_timeout_seconds"] = 5
        c0(e)["heartbeat"] = {"enabled": True, "interval_seconds": 2}  # 2*3 > 5
        r = run(e)
        self.assertIn("visibility-timeout-duplicate", rules(r))
        self.assertIn("heartbeat-interval", rules(r))

    def test_heartbeat_interval_at_timeout_fails(self):
        e = healthy()
        c0(e)["heartbeat"] = {"enabled": True, "interval_seconds": 120}
        self.assertEqual(severities(run(e), "heartbeat-interval"), ["fail"])

    def test_heartbeat_interval_third_boundary_ok(self):
        e = healthy()
        c0(e)["heartbeat"] = {"enabled": True, "interval_seconds": 40}  # 40*3 == 120
        self.assertNotIn("heartbeat-interval", rules(run(e)))

    def test_heartbeat_enabled_without_interval_fails(self):
        e = healthy()
        c0(e)["heartbeat"] = {"enabled": True, "interval_seconds": None}
        self.assertEqual(severities(run(e), "heartbeat-interval"), ["fail"])

    def test_inconsistent_percentiles(self):
        e = healthy(); c0(e)["processing_time_seconds"]["p95"] = 0.1
        self.assertIn("inconsistent-percentiles", rules(run(e)))


class TestDlqAndPoison(unittest.TestCase):
    def test_no_dlq_prod_fails(self):
        e = healthy(); q0(e)["dlq"] = None
        self.assertEqual(severities(run(e), "no-dlq"), ["fail"])

    def test_no_dlq_dev_warns(self):
        e = healthy(); e["environment"] = "dev"; q0(e)["dlq"] = None
        self.assertEqual(severities(run(e), "no-dlq"), ["warning"])

    def test_dlq_retention_shorter_fails(self):
        e = healthy(); q0(e)["dlq"]["retention_seconds"] = 1000
        self.assertIn("dlq-retention-shorter", rules(run(e)))

    def test_dlq_retention_equal_ok(self):
        e = healthy()
        q0(e)["dlq"]["retention_seconds"] = q0(e)["message_retention_seconds"]
        self.assertNotIn("dlq-retention-shorter", rules(run(e)))

    def test_dlq_alarm_missing_prod_fails(self):
        e = healthy(); q0(e)["dlq"]["alarm"] = {"enabled": False, "threshold_messages": None}
        self.assertEqual(severities(run(e), "dlq-alarm-missing"), ["fail"])

    def test_dlq_alarm_threshold_high_warns(self):
        e = healthy(); q0(e)["dlq"]["alarm"]["threshold_messages"] = 500
        self.assertIn("dlq-alarm-threshold-high", rules(run(e)))

    def test_dlq_alarm_threshold_at_policy_max_ok(self):
        e = healthy(); q0(e)["dlq"]["alarm"]["threshold_messages"] = 100
        self.assertNotIn("dlq-alarm-threshold-high", rules(run(e)))

    def test_unbounded_receives_fails(self):
        e = healthy(); q0(e)["max_receive_count"] = None
        self.assertIn("unbounded-receives", rules(run(e)))

    def test_max_receive_too_low_warns(self):
        e = healthy(); q0(e)["max_receive_count"] = 1
        self.assertIn("max-receive-too-low", rules(run(e)))

    def test_poison_budget_exceeds_retention(self):
        e = healthy()
        q0(e)["max_receive_count"] = 100
        q0(e)["message_retention_seconds"] = 3600
        q0(e)["dlq"]["retention_seconds"] = 3600
        q0(e)["max_consumer_downtime_seconds"] = 60
        r = run(e)  # 100*120 + 14 >> 3600
        self.assertIn("poison-budget-exceeds-retention", rules(r))

    def test_poison_budget_boundary_equal_retention_fails(self):
        e = healthy()
        q0(e)["max_receive_count"] = 5
        q0(e)["message_retention_seconds"] = 614  # exactly the budget
        q0(e)["dlq"]["retention_seconds"] = 614
        q0(e)["max_consumer_downtime_seconds"] = 60
        self.assertIn("poison-budget-exceeds-retention", rules(run(e)))

    def test_redrive_unlimited_fails(self):
        e = healthy(); q0(e)["dlq"]["redrive"]["max_messages_per_second"] = None
        self.assertIn("dlq-redrive-unlimited", rules(run(e)))

    def test_redrive_zero_rate_is_not_unlimited(self):
        # 0/s redrives nothing; it is an inconsistency warning, not unlimited.
        e = healthy(); q0(e)["dlq"]["redrive"]["max_messages_per_second"] = 0
        r = run(e)
        self.assertNotIn("dlq-redrive-unlimited", rules(r))
        self.assertEqual(severities(r, "dlq-redrive-zero-rate"), ["warning"])

    def test_redrive_exceeds_spare_capacity(self):
        e = healthy()  # spare = 200-40 = 160
        q0(e)["dlq"]["redrive"]["max_messages_per_second"] = 161
        self.assertIn("dlq-redrive-exceeds-spare-capacity", rules(run(e)))

    def test_redrive_at_spare_capacity_ok(self):
        e = healthy(); q0(e)["dlq"]["redrive"]["max_messages_per_second"] = 160
        self.assertNotIn("dlq-redrive-exceeds-spare-capacity", rules(run(e)))

    def test_redrive_no_fix_confirmation_warns(self):
        e = healthy(); q0(e)["dlq"]["redrive"]["requires_fix_confirmation"] = False
        self.assertIn("dlq-redrive-no-fix-confirmation", rules(run(e)))

    def test_redrive_disabled_no_findings(self):
        e = healthy()
        q0(e)["dlq"]["redrive"] = {"enabled": False, "max_messages_per_second": None,
                                   "requires_fix_confirmation": False}
        r = run(e)
        self.assertNotIn("dlq-redrive-unlimited", rules(r))
        self.assertNotIn("dlq-redrive-no-fix-confirmation", rules(r))


class TestRetryPolicy(unittest.TestCase):
    def test_no_backoff_fails(self):
        e = healthy(); c0(e)["retry"]["backoff"] = "none"
        self.assertIn("retry-no-backoff", rules(run(e)))

    def test_zero_initial_delay_is_no_backoff(self):
        e = healthy(); c0(e)["retry"]["initial_delay_seconds"] = 0
        self.assertIn("retry-no-backoff", rules(run(e)))

    def test_single_attempt_no_backoff_needed(self):
        e = healthy()
        c0(e)["retry"] = {"max_attempts": 1, "backoff": "none",
                          "initial_delay_seconds": 0, "max_delay_seconds": 0,
                          "jitter": False}
        r = run(e)
        self.assertNotIn("retry-no-backoff", rules(r))
        self.assertNotIn("retry-no-jitter", rules(r))

    def test_no_jitter_warns(self):
        e = healthy(); c0(e)["retry"]["jitter"] = False
        self.assertIn("retry-no-jitter", rules(run(e)))

    def test_fixed_backoff_warns(self):
        e = healthy(); c0(e)["retry"]["backoff"] = "fixed"
        self.assertIn("retry-fixed-backoff", rules(run(e)))

    def test_total_retry_delay_math(self):
        retry = {"max_attempts": 5, "backoff": "exponential",
                 "initial_delay_seconds": 10, "max_delay_seconds": 25}
        self.assertEqual(g.total_retry_delay(retry), 10 + 20 + 25 + 25)
        retry["backoff"] = "fixed"
        self.assertEqual(g.total_retry_delay(retry), 40)

    def test_retry_delay_exceeds_retention(self):
        e = healthy()
        c0(e)["retry"] = {"max_attempts": 10, "backoff": "exponential",
                          "initial_delay_seconds": 100000,
                          "max_delay_seconds": 1000000, "jitter": True}
        self.assertIn("retry-delay-exceeds-retention", rules(run(e)))

    def test_retry_amplification_fails(self):
        e = healthy()
        c0(e)["failure_rate"] = 1.0
        c0(e)["retry"]["max_attempts"] = 10  # 40*(1+9)=400 > 200
        self.assertEqual(severities(run(e), "retry-amplification"), ["fail"])

    def test_retry_amplification_eats_headroom_warns(self):
        e = healthy()
        c0(e)["failure_rate"] = 0.5
        c0(e)["retry"]["max_attempts"] = 6  # 40*3.5=140 == 200*0.7 boundary -> not >
        c0(e)["retry"]["max_attempts"] = 7  # 40*4=160 > 140, < 200
        self.assertEqual(severities(run(e), "retry-amplification"), ["warning"])


class TestBackpressure(unittest.TestCase):
    def test_capacity_below_arrival_fails_with_lag_math(self):
        e = healthy(); q0(e)["arrival_rate_per_second"] = 250
        q0(e)["peak_arrival_rate_per_second"] = 250
        r = run(e)
        self.assertEqual(severities(r, "capacity-below-arrival"), ["fail"])
        self.assertEqual(r["metrics"]["orders"]["lag_growth_per_hour"], 50 * 3600)
        self.assertIn("backlog-drain-too-slow", rules(r))  # backlog never drains

    def test_capacity_equal_arrival_is_headroom_fail_not_below(self):
        e = healthy(); q0(e)["arrival_rate_per_second"] = 200
        q0(e)["peak_arrival_rate_per_second"] = 200
        q0(e)["backlog_messages"] = 0
        r = run(e)
        self.assertNotIn("capacity-below-arrival", rules(r))
        self.assertEqual(severities(r, "utilization-headroom"), ["fail"])  # 100%

    def test_utilization_warning_band(self):
        e = healthy(); q0(e)["arrival_rate_per_second"] = 150  # 75% > 70%
        q0(e)["peak_arrival_rate_per_second"] = 150
        self.assertEqual(severities(run(e), "utilization-headroom"), ["warning"])

    def test_utilization_at_headroom_boundary_ok(self):
        e = healthy(); q0(e)["arrival_rate_per_second"] = 140  # exactly 70%
        q0(e)["peak_arrival_rate_per_second"] = 140
        self.assertNotIn("utilization-headroom", rules(run(e)))

    def test_peak_above_capacity_fails_without_drain_proof(self):
        e = healthy(); q0(e)["peak_arrival_rate_per_second"] = 500
        q0(e)["backlog_messages"] = 10 ** 9
        self.assertEqual(severities(run(e), "peak-capacity"), ["fail"])

    def test_peak_above_capacity_warns_when_backlog_drains(self):
        e = healthy(); q0(e)["peak_arrival_rate_per_second"] = 500
        self.assertEqual(severities(run(e), "peak-capacity"), ["warning"])

    def test_backlog_drain_too_slow(self):
        e = healthy(); q0(e)["backlog_messages"] = 160 * 3600 * 5  # 5h > 4h budget
        r = run(e)
        self.assertIn("backlog-drain-too-slow", rules(r))
        self.assertAlmostEqual(r["metrics"]["orders"]["backlog_drain_hours"], 5.0)

    def test_backlog_drain_at_budget_ok(self):
        e = healthy(); q0(e)["backlog_messages"] = 160 * 3600 * 4
        self.assertNotIn("backlog-drain-too-slow", rules(run(e)))

    def test_autoscaling_ceiling_below_required(self):
        e = healthy()
        c0(e)["autoscaling"]["max_instances"] = 2  # ceiling 200 < 40/0.7? no, 57: ok
        q0(e)["arrival_rate_per_second"] = 150     # required 214 > ceiling 200
        q0(e)["peak_arrival_rate_per_second"] = 150
        self.assertIn("autoscaling-ceiling", rules(run(e)))

    def test_autoscaling_disabled_high_utilization_warns(self):
        e = healthy()
        c0(e)["autoscaling"]["enabled"] = False
        q0(e)["arrival_rate_per_second"] = 150
        q0(e)["peak_arrival_rate_per_second"] = 150
        self.assertIn("autoscaling-disabled-high-utilization", rules(run(e)))

    def test_batch_whole_redelivery_warn_and_fail(self):
        e = healthy(); c0(e)["partial_batch_failure"] = False  # batch 5
        self.assertEqual(severities(run(e), "batch-whole-redelivery"), ["warning"])
        e = healthy(); c0(e)["partial_batch_failure"] = False
        c0(e)["batch_size"] = 10
        self.assertEqual(severities(run(e), "batch-whole-redelivery"), ["fail"])

    def test_batch_one_no_partial_needed(self):
        e = healthy(); c0(e)["batch_size"] = 1; c0(e)["partial_batch_failure"] = False
        self.assertNotIn("batch-whole-redelivery", rules(run(e)))

    def test_prefetch_exceeds_downstream(self):
        e = healthy(); c0(e)["max_in_flight"] = 101
        self.assertIn("prefetch-exceeds-downstream", rules(run(e)))

    def test_prefetch_visibility_risk(self):
        e = healthy()
        c0(e)["max_in_flight"] = 500
        c0(e)["downstream_max_concurrency"] = 1000
        c0(e)["processing_time_seconds"] = {"p50": 0.5, "p95": 30, "p99": 40, "max": 50}
        # parallel slots=2x10x5=100, waves=5, wait=4*30=120 + 30 > timeout 120
        self.assertIn("prefetch-visibility-risk", rules(run(e)))

    def test_zero_arrival_ok(self):
        e = healthy(); q0(e)["arrival_rate_per_second"] = 0
        q0(e)["peak_arrival_rate_per_second"] = 0
        r = run(e)
        self.assertNotIn("capacity-below-arrival", rules(r))
        self.assertEqual(r["metrics"]["orders"]["utilization"], 0.0)

    def test_multiple_consumers_capacity_sums(self):
        e = healthy()
        extra = copy.deepcopy(c0(e)); extra["name"] = "orders-worker-2"
        e["consumers"].append(extra)
        r = run(e)
        self.assertEqual(r["metrics"]["orders"]["capacity_per_second"], 400.0)


class TestOrderingDedupIdempotency(unittest.TestCase):
    def test_ordering_required_not_fifo_fails(self):
        e = healthy(); q0(e)["ordering_required"] = True
        self.assertEqual(severities(run(e), "ordering-not-fifo"), ["fail"])

    def test_fifo_single_partition_ceiling(self):
        e = healthy()
        q = e["queues"][1]; q["partitions"] = 1  # ceiling 1/0.4 = 2.5 < arrival 10
        self.assertEqual(severities(run(e), "fifo-head-of-line-ceiling"), ["fail"])

    def test_fifo_ceiling_warning_band(self):
        e = healthy()
        q = e["queues"][1]; q["partitions"] = 6  # ceiling 15; 10 > 15*0.7=10.5? no
        q["partitions"] = 5                     # ceiling 12.5; 10 > 8.75, < 12.5
        self.assertEqual(severities(run(e), "fifo-head-of-line-ceiling"), ["warning"])

    def test_dedup_window_shorter_than_producer_retry(self):
        e = healthy(); e["queues"][1]["dedup_window_seconds"] = 300
        self.assertIn("dedup-window-short", rules(run(e)))

    def test_dedup_window_equal_ok(self):
        e = healthy(); e["queues"][1]["dedup_window_seconds"] = 900
        self.assertNotIn("dedup-window-short", rules(run(e)))

    def test_dedup_missing_warns(self):
        e = healthy(); del e["queues"][1]["dedup_window_seconds"]
        self.assertIn("dedup-missing", rules(run(e)))

    def test_idempotency_missing_prod_fails(self):
        e = healthy(); c0(e)["idempotency"] = {"enabled": False}
        self.assertEqual(severities(run(e), "idempotency-missing"), ["fail"])

    def test_idempotency_missing_dev_warns(self):
        e = healthy(); e["environment"] = "dev"
        c0(e)["idempotency"] = {"enabled": False}
        self.assertEqual(severities(run(e), "idempotency-missing"), ["warning"])

    def test_exactly_once_unproven(self):
        e = healthy(); q0(e)["delivery_guarantee"] = "exactly_once"
        self.assertIn("exactly-once-unproven", rules(run(e)))

    def test_exactly_once_with_evidence_ok(self):
        e = healthy()
        q = e["queues"][1]; q["delivery_guarantee"] = "exactly_once"
        r = run(e)  # dedup window + idempotent consumer present
        self.assertNotIn("exactly-once-unproven", rules(r))

    def test_at_most_once_no_idempotency_needed(self):
        e = healthy(); q0(e)["delivery_guarantee"] = "at_most_once"
        c0(e)["idempotency"] = {"enabled": False}
        self.assertNotIn("idempotency-missing", rules(run(e)))


class TestSizeRetentionEncryptionFreshness(unittest.TestCase):
    def test_message_size_exceeds_limit(self):
        e = healthy(); q0(e)["producer_max_message_size_bytes"] = 300000
        self.assertIn("message-size-exceeds-limit", rules(run(e)))

    def test_message_size_near_limit_warns(self):
        e = healthy(); q0(e)["producer_max_message_size_bytes"] = 250000
        self.assertIn("message-size-near-limit", rules(run(e)))

    def test_retention_below_downtime(self):
        e = healthy(); q0(e)["max_consumer_downtime_seconds"] = 2000000
        self.assertIn("retention-below-downtime", rules(run(e)))

    def test_retention_tight_vs_downtime(self):
        e = healthy(); q0(e)["max_consumer_downtime_seconds"] = 1000000
        self.assertIn("retention-tight-vs-downtime", rules(run(e)))

    def test_encryption_off_prod_fails(self):
        e = healthy(); q0(e)["encryption_at_rest"] = False
        q0(e)["encryption_in_transit"] = False
        r = run(e)
        self.assertEqual(severities(r, "encryption-at-rest-off"), ["fail"])
        self.assertEqual(severities(r, "encryption-in-transit-off"), ["fail"])

    def test_encryption_off_dev_warns(self):
        e = healthy(); e["environment"] = "dev"; q0(e)["encryption_at_rest"] = False
        self.assertEqual(severities(run(e), "encryption-at-rest-off"), ["warning"])

    def test_stale_export_fails(self):
        e = healthy()
        e["generated_at"] = (NOW - timedelta(hours=25)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertIn("stale-export", rules(run(e)))

    def test_export_at_age_boundary_ok(self):
        e = healthy()
        e["generated_at"] = (NOW - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertNotIn("stale-export", rules(run(e)))

    def test_future_export_fails(self):
        e = healthy()
        e["generated_at"] = (NOW + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertIn("future-export", rules(run(e)))


class TestFailClosedStructure(unittest.TestCase):
    def test_unknown_queue_field_fails(self):
        e = healthy(); q0(e)["surprise"] = 1
        r = run(e)
        self.assertEqual(severities(r, "unknown-field"), ["fail"])
        self.assertEqual(r["exit_code"], 3)

    def test_unknown_top_field_fails(self):
        e = healthy(); e["extra"] = {}
        self.assertIn("unknown-field", rules(run(e)))

    def test_unknown_consumer_field_fails(self):
        e = healthy(); c0(e)["threads"] = 4
        self.assertIn("unknown-field", rules(run(e)))

    def test_unknown_nested_field_fails(self):
        e = healthy(); c0(e)["retry"]["strategy"] = "magic"
        self.assertIn("unknown-field", rules(run(e)))

    def test_missing_required_field_fails_and_skips(self):
        e = healthy(); del q0(e)["arrival_rate_per_second"]
        r = run(e)
        self.assertIn("missing-field", rules(r))
        self.assertGreater(r["summary"]["checks_skipped_missing_data"], 0)
        self.assertEqual(r["exit_code"], 3)

    def test_missing_consumer_field_fails(self):
        e = healthy(); del c0(e)["retry"]
        self.assertIn("missing-field", rules(run(e)))

    def test_no_queues_fails(self):
        e = healthy(); e["queues"] = []; e["consumers"] = []
        self.assertIn("no-queues", rules(run(e)))

    def test_duplicate_queue_name(self):
        e = healthy(); e["queues"].append(copy.deepcopy(q0(e)))
        self.assertIn("duplicate-queue-name", rules(run(e)))

    def test_duplicate_consumer_name(self):
        e = healthy(); e["consumers"].append(copy.deepcopy(c0(e)))
        self.assertIn("duplicate-consumer-name", rules(run(e)))

    def test_consumer_unknown_queue(self):
        e = healthy(); c0(e)["queue"] = "ghost"
        r = run(e)
        self.assertIn("consumer-unknown-queue", rules(r))
        self.assertIn("queue-no-consumer", rules(r))

    def test_queue_no_consumer_prod_fails(self):
        e = healthy(); e["consumers"] = [e["consumers"][1]]
        self.assertEqual(severities(run(e), "queue-no-consumer"), ["fail"])

    def test_wrong_types_are_input_errors(self):
        for mutate in (
            lambda e: q0(e).update(visibility_timeout_seconds="soon"),
            lambda e: q0(e).update(fifo="yes"),
            lambda e: c0(e).update(concurrency=0),
            lambda e: c0(e).update(concurrency=True),
            lambda e: q0(e).update(arrival_rate_per_second=-1),
            lambda e: q0(e).update(delivery_guarantee="sometimes"),
            lambda e: c0(e).update(failure_rate=2),
            lambda e: e.update(environment="production"),
            lambda e: e.update(schema_version=2),
            lambda e: q0(e).update(name=""),
        ):
            e = healthy(); mutate(e)
            with self.assertRaises(g.InputError):
                run(e)

    def test_bad_generated_at_is_input_error(self):
        e = healthy(); e["generated_at"] = "yesterday-ish"
        with self.assertRaises(g.InputError):
            run(e)


class TestPolicyHardFloors(unittest.TestCase):
    def test_policy_cannot_raise_export_age_past_floor(self):
        r = run(healthy(), policy={"max_export_age_hours": 10000})
        self.assertIn("policy-weakening", rules(r))
        self.assertEqual(r["exit_code"], 3)

    def test_policy_cannot_drop_headroom_below_floor(self):
        r = run(healthy(), policy={"min_headroom_ratio": 0.0})
        self.assertIn("policy-weakening", rules(r))

    def test_policy_cannot_disable_dlq_in_prod(self):
        e = healthy(); q0(e)["dlq"] = None
        r = run(e, policy={"require_dlq": False})
        self.assertIn("policy-weakening", rules(r))
        self.assertIn("no-dlq", rules(r))  # clamped: requirement still enforced

    def test_policy_cannot_disable_encryption_in_prod(self):
        r = run(healthy(), policy={"require_encryption": False})
        self.assertIn("policy-weakening", rules(r))

    def test_policy_can_disable_dlq_in_dev(self):
        e = healthy(); e["environment"] = "dev"; q0(e)["dlq"] = None
        r = run(e, policy={"require_dlq": False})
        self.assertNotIn("policy-weakening", rules(r))
        self.assertNotIn("no-dlq", rules(r))

    def test_policy_tightening_is_allowed(self):
        r = run(healthy(), policy={"min_headroom_ratio": 0.9})
        self.assertNotIn("policy-weakening", rules(r))
        self.assertIn("utilization-headroom", rules(r))  # 40% util > 10% allowed

    def test_weakened_policy_is_clamped_not_applied(self):
        e = healthy()
        e["generated_at"] = (NOW - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        r = run(e, policy={"max_export_age_hours": 10000})
        self.assertIn("stale-export", rules(r))  # clamped to 168h, still stale

    def test_unknown_policy_key_input_error(self):
        with self.assertRaises(g.InputError):
            g.load_policy({"allow_everything": True})

    def test_null_policy_value_input_error(self):
        with self.assertRaises(g.InputError):
            g.load_policy({"min_headroom_ratio": None})

    def test_wrong_policy_type_input_error(self):
        with self.assertRaises(g.InputError):
            g.load_policy({"require_dlq": "yes"})
        with self.assertRaises(g.InputError):
            g.load_policy({"min_headroom_ratio": 1.5})


class TestWaivers(unittest.TestCase):
    def _alarm_missing(self):
        e = healthy()
        q0(e)["dlq"]["alarm"] = {"enabled": False, "threshold_messages": None}
        return e

    def test_valid_waiver_downgrades_but_never_clean_pass(self):
        r = run(self._alarm_missing(), waivers=[waiver()])
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")
        self.assertEqual(r["exit_code"], 2)
        self.assertEqual(r["summary"]["waived"], 1)
        self.assertEqual(r["summary"]["failures"], 0)

    def test_self_approved_waiver_invalid(self):
        r = run(self._alarm_missing(), waivers=[waiver(approver="eng-b")])
        self.assertIn("waiver-invalid", rules(r))
        self.assertEqual(r["exit_code"], 3)

    def test_expired_waiver_invalid(self):
        r = run(self._alarm_missing(),
                waivers=[waiver(expires_at="2026-12-01T00:00:00Z")])
        self.assertIn("waiver-invalid", rules(r))

    def test_waiver_expiry_over_cap_invalid(self):
        r = run(self._alarm_missing(),
                waivers=[waiver(expires_at="2028-01-01T00:00:00Z")])
        self.assertIn("waiver-invalid", rules(r))

    def test_waiver_short_reason_invalid(self):
        r = run(self._alarm_missing(), waivers=[waiver(reason="ok")])
        self.assertIn("waiver-invalid", rules(r))

    def test_waiver_unknown_rule_invalid(self):
        r = run(self._alarm_missing(), waivers=[waiver(rule="no-such-rule")])
        self.assertIn("waiver-invalid", rules(r))

    def test_hard_floor_cannot_be_waived(self):
        e = healthy(); q0(e)["dlq"] = None
        r = run(e, waivers=[waiver(rule="no-dlq")])
        self.assertIn("waiver-invalid", rules(r))
        self.assertEqual(severities(r, "no-dlq"), ["fail"])
        self.assertEqual(r["summary"]["waived"], 0)

    def test_capacity_hard_floor_cannot_be_waived(self):
        e = healthy(); q0(e)["arrival_rate_per_second"] = 999
        r = run(e, waivers=[waiver(rule="capacity-below-arrival")])
        self.assertIn("waiver-invalid", rules(r))

    def test_waiver_scoped_to_queue(self):
        r = run(self._alarm_missing(), waivers=[waiver(queue="payments-fifo")])
        self.assertIn("waiver-unused", rules(r))
        self.assertEqual(r["exit_code"], 3)  # original failure stands

    def test_waiver_scoped_to_consumer(self):
        e = healthy(); c0(e)["retry"]["jitter"] = False
        ok = run(e, waivers=[waiver(rule="retry-no-jitter", consumer="orders-worker")])
        self.assertEqual(ok["summary"]["waived"], 1)
        bad = run(e, waivers=[waiver(rule="retry-no-jitter", consumer="payments-worker")])
        self.assertEqual(bad["summary"]["waived"], 0)
        self.assertIn("waiver-unused", rules(bad))

    def test_unused_waiver_warns(self):
        r = run(healthy(), waivers=[waiver()])
        self.assertIn("waiver-unused", rules(r))
        self.assertEqual(r["exit_code"], 2)

    def test_waiver_missing_approver_invalid(self):
        w = waiver(); del w["approver"]
        r = run(self._alarm_missing(), waivers=[w])
        self.assertIn("waiver-invalid", rules(r))


class TestFingerprintAndMasking(unittest.TestCase):
    def test_fingerprint_order_insensitive(self):
        e1 = healthy()
        e2 = healthy()
        e2["queues"] = list(reversed(e2["queues"]))
        e2["consumers"] = list(reversed(e2["consumers"]))
        self.assertEqual(run(e1)["fingerprint"], run(e2)["fingerprint"])

    def test_fingerprint_number_normalization(self):
        e1 = healthy(); e2 = healthy()
        q0(e2)["arrival_rate_per_second"] = 40.0
        self.assertEqual(run(e1)["fingerprint"], run(e2)["fingerprint"])

    def test_fingerprint_changes_with_config(self):
        e1 = healthy(); e2 = healthy()
        q0(e2)["visibility_timeout_seconds"] = 121
        self.assertNotEqual(run(e1)["fingerprint"], run(e2)["fingerprint"])

    def test_masked_report_leaks_no_names(self):
        e = healthy()
        q0(e)["name"] = "secret-orders-queue-xyz"
        q0(e)["dlq"]["name"] = "secret-orders-dlq-xyz"
        c0(e)["queue"] = "secret-orders-queue-xyz"
        c0(e)["name"] = "secret-worker-xyz"
        q0(e)["dlq"] = None  # force a finding mentioning the queue
        report = run(e)
        masked = g.mask_report(report, e)
        blob = json.dumps(masked)
        for raw in ("secret-orders-queue-xyz", "secret-worker-xyz",
                    "payments-fifo", "payments-worker"):
            self.assertNotIn(raw, blob)
        self.assertIn("queue-001", blob)
        self.assertTrue(masked["masked"])

    def test_masking_is_deterministic(self):
        e = healthy(); q0(e)["dlq"] = None
        r = run(e)
        self.assertEqual(g.mask_report(r, e), g.mask_report(r, e))

    def test_markdown_rendering(self):
        e = healthy(); q0(e)["dlq"] = None
        md = g.render_markdown(run(e))
        self.assertIn("FAIL", md)
        self.assertIn("no-dlq", md)
        self.assertIn("Prioritized remediation plan", md)
        self.assertIn("orders", md)


class TestHostileInput(unittest.TestCase):
    def assert_input_error(self, raw):
        with self.assertRaises(g.InputError):
            g.load_json_bytes(raw, "export")

    def test_nan_and_infinity_rejected(self):
        self.assert_input_error(b'{"a": NaN}')
        self.assert_input_error(b'{"a": Infinity}')
        self.assert_input_error(b'{"a": -Infinity}')
        self.assert_input_error(b'{"a": 1e999}')

    def test_duplicate_keys_rejected(self):
        self.assert_input_error(b'{"a": 1, "a": 2}')

    def test_huge_int_rejected(self):
        self.assert_input_error(b'{"a": ' + b"9" * 40 + b"}")

    def test_deep_nesting_rejected(self):
        self.assert_input_error(b"[" * 500 + b"]" * 500)

    def test_lone_surrogate_rejected(self):
        self.assert_input_error(b'{"a": "\\ud800"}')

    def test_invalid_utf8_rejected(self):
        self.assert_input_error(b'{"a": "\xff"}')

    def test_oversize_rejected(self):
        self.assert_input_error(b" " * (g.MAX_INPUT_BYTES + 1))

    def test_not_json_rejected(self):
        self.assert_input_error(b"hello")

    def test_brackets_inside_strings_not_depth(self):
        data = g.load_json_bytes(b'{"a": "' + b"[" * 200 + b'"}', "export")
        self.assertEqual(len(data["a"]), 200)


class TestReviewRound1Regressions(unittest.TestCase):
    """One regression per independent-review round-1 probe (score 7.8)."""

    # 1: hang on huge max_attempts
    def test_huge_max_attempts_rejected_fast(self):
        e = healthy(); c0(e)["retry"]["max_attempts"] = 10 ** 12
        with self.assertRaises(g.InputError):
            run(e)

    def test_many_attempts_zero_delay_no_hang(self):
        e = healthy()
        c0(e)["retry"].update(max_attempts=100000, initial_delay_seconds=0)
        r = run(e)  # closed-form: returns immediately, and fails the audit
        self.assertEqual(r["exit_code"], 3)
        self.assertIn("retry-no-backoff", rules(r))

    def test_total_retry_delay_closed_form_saturates(self):
        retry = {"max_attempts": 10 ** 6, "backoff": "exponential",
                 "initial_delay_seconds": 10, "max_delay_seconds": 60}
        self.assertEqual(g.total_retry_delay(retry), 70 + (999999 - 3) * 60)
        retry["max_delay_seconds"] = None
        self.assertEqual(g.total_retry_delay(retry), g.RETRY_DELAY_SATURATION)
        retry.update(max_attempts=100, initial_delay_seconds=1e-300,
                     max_delay_seconds=1)
        self.assertLess(g.total_retry_delay(retry), 1e-260)  # no overflow

    # 2: overflow / invalid JSON
    def test_extreme_magnitudes_are_clean_input_errors(self):
        for mutate in (
            lambda e: q0(e).update(arrival_rate_per_second=1e308),
            lambda e: c0(e).update(concurrency=9999999999999999999),
            lambda e: c0(e)["processing_time_seconds"].update(p50=1e-308),
            lambda e: q0(e).update(visibility_timeout_seconds=1e308),
            lambda e: c0(e)["retry"].update(initial_delay_seconds=1e308),
        ):
            e = healthy(); mutate(e)
            with self.assertRaises(g.InputError):
                run(e)

    def test_report_always_strict_json(self):
        e = healthy()
        q0(e)["arrival_rate_per_second"] = 199.99999999999997
        q0(e)["peak_arrival_rate_per_second"] = 200
        q0(e)["backlog_messages"] = 10 ** 15
        blob = json.dumps(run(e), allow_nan=False)  # must not raise
        self.assertNotIn("Infinity", blob)
        self.assertNotIn("NaN", blob)

    def test_fmt_never_overflows(self):
        self.assertEqual(g.fmt(float("inf")), "inf")
        self.assertEqual(g.fmt(1e308), "1e+308")

    # 3: zero effective backoff via cap
    def test_zero_effective_backoff_via_max_delay(self):
        e = healthy()
        c0(e)["retry"].update(initial_delay_seconds=10, max_delay_seconds=0,
                              jitter=True)
        self.assertEqual(severities(run(e), "retry-no-backoff"), ["fail"])

    def test_max_delay_below_initial_warns(self):
        e = healthy()
        c0(e)["retry"].update(initial_delay_seconds=10, max_delay_seconds=1)
        r = run(e)
        self.assertIn("retry-delay-cap-below-initial", rules(r))
        self.assertNotIn("retry-no-backoff", rules(r))

    # 4: DLQ alarm threshold null
    def test_dlq_alarm_enabled_threshold_null_fails(self):
        e = healthy()
        q0(e)["dlq"]["alarm"] = {"enabled": True, "threshold_messages": None}
        self.assertEqual(severities(run(e), "dlq-alarm-threshold-missing"),
                         ["fail"])

    # 5: environment pin
    def test_environment_pin_blocks_staging_relabel(self):
        e = healthy()
        e["environment"] = "staging"
        q0(e)["dlq"] = None
        q0(e)["encryption_at_rest"] = False
        q0(e)["delivery_guarantee"] = "at_most_once"
        r = run(e, policy={"expected_environment": "prod",
                           "require_dlq": False, "require_encryption": False})
        self.assertIn("environment-mismatch", rules(r))
        self.assertIn("policy-weakening", rules(r))
        self.assertEqual(severities(r, "no-dlq"), ["fail"])  # prod severity
        self.assertEqual(r["exit_code"], 3)

    def test_environment_pin_match_ok_and_bad_pin_input_error(self):
        r = run(healthy(), policy={"expected_environment": "prod"})
        self.assertEqual(r["verdict"], "PASS")
        with self.assertRaises(g.InputError):
            g.load_policy({"expected_environment": "production"})

    # 6: dedup checked beyond FIFO
    def test_exactly_once_dedup_window_checked_on_non_fifo(self):
        e = healthy()
        q0(e).update(delivery_guarantee="exactly_once",
                     dedup_window_seconds=10, producer_retry_window_seconds=900)
        r = run(e)
        self.assertIn("dedup-window-short", rules(r))
        self.assertIn("exactly-once-unproven", rules(r))

    def test_dedup_without_retry_window_is_missing_evidence(self):
        e = healthy(); q0(e)["dedup_window_seconds"] = 3600
        self.assertIn("missing-evidence", rules(run(e)))

    # 7: FIFO ordering vs parallelism
    def test_fifo_parallel_batch_breaks_ordering(self):
        e = healthy()
        q = e["queues"][1]; q["partitions"] = 1
        c = e["consumers"][1]
        c.update(concurrency=10, batch_size=5, batch_processing="parallel")
        r = run(e)
        self.assertEqual(severities(r, "fifo-parallel-batch-ordering"), ["fail"])
        self.assertIn("fifo-parallelism-exceeds-partitions", rules(r))

    def test_fifo_multiple_consumers_exceed_partitions(self):
        e = healthy()
        e["queues"][1]["partitions"] = 5
        extra = copy.deepcopy(e["consumers"][1])
        extra["name"] = "payments-worker-2"
        e["consumers"].append(extra)
        self.assertIn("fifo-parallelism-exceeds-partitions", rules(run(e)))

    def test_fifo_sequential_batch_ok(self):
        e = healthy()
        c = e["consumers"][1]
        c.update(batch_size=5, batch_processing="sequential")
        self.assertNotIn("fifo-parallel-batch-ordering", rules(run(e)))

    # 8: honest capacity (sequential default + skew mean bound)
    def test_batch_processing_defaults_to_sequential(self):
        e = healthy(); del c0(e)["batch_processing"]
        r = run(e)
        self.assertEqual(r["metrics"]["orders"]["capacity_per_second"], 40.0)
        self.assertNotEqual(r["verdict"], "PASS")

    def test_skewed_processing_uses_mean_lower_bound(self):
        e = healthy()
        c0(e)["processing_time_seconds"] = {"p50": 0.01, "p95": 30,
                                            "p99": 60, "max": 300}
        r = run(e)
        self.assertIn("processing-time-skew", rules(r))
        # mean lower bound 1.8045s, slots 100 -> ~55.4/s, not 100/0.01
        self.assertAlmostEqual(r["metrics"]["orders"]["capacity_per_second"],
                               100 / 1.8045, places=3)
        self.assertNotEqual(r["verdict"], "PASS")

    # 9: structural masking
    def test_masked_waiver_people_and_reason(self):
        e = healthy()
        q0(e)["dlq"]["alarm"] = {"enabled": False, "threshold_messages": None}
        r = run(e, waivers=[waiver(approver="secret-approver",
                                   requester="secret-requester",
                                   reason="secret reason ticket XYZ-9")])
        masked = g.mask_report(r, e)
        blob = json.dumps(masked)
        for raw in ("secret-approver", "secret-requester", "secret reason",
                    "XYZ-9", "orders"):
            self.assertNotIn(raw, blob)
        self.assertEqual(masked["fingerprint"], "masked")
        self.assertIn("person-001", blob)

    def test_masking_queue_named_fail_keeps_severity(self):
        e = healthy()
        q0(e)["name"] = "fail"; c0(e)["queue"] = "fail"; q0(e)["dlq"] = None
        masked = g.mask_report(run(e), e)
        finding = [f for f in masked["findings"] if f["rule"] == "no-dlq"][0]
        self.assertEqual(finding["severity"], "fail")
        self.assertEqual(masked["verdict"], "FAIL")
        self.assertTrue(finding["queue"].startswith("queue-"))

    # 11: waiver hardening
    def test_waiver_self_approval_normalized(self):
        e = healthy()
        q0(e)["dlq"]["alarm"] = {"enabled": False, "threshold_messages": None}
        r = run(e, waivers=[waiver(approver="lead-a ", requester="Lead-A")])
        self.assertIn("waiver-invalid", rules(r))
        self.assertEqual(r["summary"]["waived"], 0)

    def test_consumer_level_waiver_requires_consumer_scope(self):
        e = healthy()
        c0(e)["retry"]["jitter"] = False
        e["consumers"][1]["retry"]["jitter"] = False
        r = run(e, waivers=[waiver(rule="retry-no-jitter", consumer=None)])
        self.assertIn("waiver-invalid", rules(r))
        self.assertEqual(r["summary"]["waived"], 0)

    def test_waiver_scope_must_match_exactly(self):
        e = healthy()
        del c0(e)["failure_rate"]  # consumer-scoped missing-evidence
        r = run(e, waivers=[waiver(rule="missing-evidence", consumer=None)])
        self.assertEqual(r["summary"]["waived"], 0)
        r = run(e, waivers=[waiver(rule="missing-evidence",
                                   consumer="orders-worker")])
        self.assertEqual(r["summary"]["waived"], 1)

    def test_encryption_cannot_be_waived(self):
        e = healthy(); q0(e)["encryption_at_rest"] = False
        r = run(e, waivers=[waiver(rule="encryption-at-rest-off")])
        self.assertIn("waiver-invalid", rules(r))
        self.assertEqual(severities(r, "encryption-at-rest-off"), ["fail"])

    def test_waiver_unused_cannot_be_waived(self):
        r = run(healthy(), waivers=[waiver(rule="waiver-unused")])
        self.assertIn("waiver-invalid", rules(r))

    # 12: fingerprint semantics
    def test_fingerprint_ignores_generated_at_includes_waivers(self):
        e1, e2 = healthy(), healthy()
        e2["generated_at"] = "2027-06-01T00:00:00Z"
        self.assertEqual(g.fingerprint(e1, {}), g.fingerprint(e2, {}))
        self.assertNotEqual(g.fingerprint(e1, {}, []),
                            g.fingerprint(e1, {}, [waiver()]))

    # 13: autoscaling consistency
    def test_autoscaling_min_current_max_inconsistent(self):
        e = healthy()
        c0(e)["autoscaling"].update(min_instances=50, max_instances=2,
                                    current_instances=100)
        self.assertEqual(severities(run(e), "autoscaling-inconsistent"),
                         ["fail"])

    # 14: missing critical evidence costs the verdict
    def test_missing_failure_rate_with_many_attempts(self):
        e = healthy()
        del c0(e)["failure_rate"]
        c0(e)["retry"]["max_attempts"] = 1000
        r = run(e)
        self.assertIn("missing-evidence", rules(r))
        self.assertIn("retry-attempts-excessive", rules(r))
        self.assertNotEqual(r["verdict"], "PASS")

    def test_missing_peak_backlog_downtime_warn(self):
        e = healthy()
        for field in ("peak_arrival_rate_per_second", "backlog_messages",
                      "max_consumer_downtime_seconds"):
            del q0(e)[field]
        r = run(e)
        self.assertEqual(rules(r).count("missing-evidence"), 3)
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")

    # 15: DLQ name collision + idempotency key source
    def test_dlq_name_same_as_queue_fails(self):
        e = healthy(); q0(e)["dlq"]["name"] = "orders"
        self.assertEqual(severities(run(e), "dlq-name-same-as-queue"), ["fail"])

    def test_idempotency_enabled_empty_key_source(self):
        e = healthy()
        c0(e)["idempotency"] = {"enabled": True, "key_source": "  "}
        self.assertIn("idempotency-key-source-missing", rules(run(e)))

    # 16: peak consistency + absolute time-to-DLQ cap
    def test_peak_below_arrival_warns(self):
        e = healthy(); q0(e)["peak_arrival_rate_per_second"] = 10
        self.assertIn("peak-below-arrival", rules(run(e)))

    def test_poison_budget_absolute_cap(self):
        e = healthy()
        q0(e).update(max_receive_count=10 ** 6,
                     message_retention_seconds=3_000_000_000)
        q0(e)["dlq"]["retention_seconds"] = 3_000_000_000
        r = run(e)
        self.assertIn("poison-budget-too-long", rules(r))
        self.assertNotIn("poison-budget-exceeds-retention", rules(r))

    # 17: docs/code agreement
    def test_future_export_30_minutes_fails(self):
        e = healthy(); e["generated_at"] = "2026-12-20T12:30:00Z"
        r = run(e, now=NOW)  # NOW is 12:00; +30min exceeds 5min skew
        self.assertIn("future-export", rules(r))

    def test_stale_export_is_waivable_globally(self):
        e = healthy()
        e["generated_at"] = (NOW - timedelta(hours=48)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        r = run(e, waivers=[waiver(rule="stale-export", queue=None)])
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")
        self.assertEqual(r["summary"]["waived"], 1)

    def test_schema_version_bool_rejected(self):
        e = healthy(); e["schema_version"] = True
        with self.assertRaises(g.InputError):
            run(e)

    def test_naive_and_date_only_timestamps_rejected(self):
        for stamp in ("2026-12-20T12:00:00", "2026-12-20"):
            e = healthy(); e["generated_at"] = stamp
            with self.assertRaises(g.InputError):
                run(e)

    # 18: honest denominators + ghost consumers
    def test_uncomputable_capacity_counts_skipped(self):
        e = healthy(); del c0(e)["processing_time_seconds"]
        r = run(e)
        self.assertGreaterEqual(r["summary"]["checks_skipped_missing_data"], 6)
        self.assertIn("missing-field", rules(r))

    def test_validation_counted_in_checks_run(self):
        self.assertGreater(run(healthy())["summary"]["checks_run"], 150)

    def test_ghost_consumer_fields_still_audited(self):
        e = healthy()
        c0(e)["queue"] = "ghost"
        c0(e)["retry"]["jitter"] = False
        c0(e)["autoscaling"].update(min_instances=9, max_instances=2,
                                    current_instances=5)
        r = run(e)
        self.assertIn("consumer-unknown-queue", rules(r))
        self.assertIn("retry-no-jitter", rules(r))
        self.assertIn("autoscaling-inconsistent", rules(r))

    # 19: markdown injection
    def test_markdown_escapes_queue_name(self):
        e = healthy()
        evil = "evil|queue\n# injected"
        q0(e)["name"] = evil; c0(e)["queue"] = evil; q0(e)["dlq"] = None
        md = g.render_markdown(run(e))
        self.assertIn("evil\\|queue # injected", md)
        self.assertNotIn("\n# injected", md)
        for line in md.splitlines():
            self.assertFalse(line.startswith("# injected"))


class TestReviewRound1Cli(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args],
                              capture_output=True, text=True, timeout=30)

    def write_tmp(self, payload):
        fh = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        fh.write(payload if isinstance(payload, str) else json.dumps(payload))
        fh.close()
        self.addCleanup(os.unlink, fh.name)
        return fh.name

    def test_masked_input_error_leaks_no_queue_name(self):
        e = healthy()
        q0(e)["name"] = "secret-queue-xyz"; c0(e)["queue"] = "secret-queue-xyz"
        q0(e)["arrival_rate_per_second"] = "fast"  # type error naming the queue
        path = self.write_tmp(e)
        out = self.cli("check", path, "--masked",
                       "--now", NOW.strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertEqual(out.returncode, 1)
        self.assertNotIn("secret-queue-xyz", out.stderr + out.stdout)
        self.assertNotIn("Traceback", out.stderr)

    def test_masked_plan_hides_fingerprint(self):
        e = healthy(); q0(e)["dlq"] = None
        path = self.write_tmp(e)
        out = self.cli("plan", path, "--masked",
                       "--now", NOW.strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertEqual(json.loads(out.stdout)["fingerprint"], "masked")

    def test_huge_attempts_cli_no_hang_no_traceback(self):
        e = healthy(); c0(e)["retry"]["max_attempts"] = 10 ** 12
        path = self.write_tmp(e)
        out = self.cli("check", path, "--now", NOW.strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertEqual(out.returncode, 1)
        self.assertNotIn("Traceback", out.stderr)


class TestReviewRound2Regressions(unittest.TestCase):
    # CRITICAL 1: present-but-null nested objects must never clean-PASS.
    def test_nested_object_null_is_input_error(self):
        mutations = [
            ("retry", lambda e: c0(e).update(retry=None)),
            ("processing_time_seconds",
             lambda e: c0(e).update(processing_time_seconds=None)),
            ("autoscaling", lambda e: c0(e).update(autoscaling=None)),
            ("idempotency", lambda e: c0(e).update(idempotency=None)),
            ("dlq.alarm", lambda e: q0(e)["dlq"].update(alarm=None)),
            ("dlq.redrive", lambda e: q0(e)["dlq"].update(redrive=None)),
            ("consumers", lambda e: e.update(consumers=None)),
            ("queues", lambda e: e.update(queues=None)),
        ]
        for label, mutate in mutations:
            with self.subTest(field=label):
                e = healthy(); mutate(e)
                with self.assertRaises(g.InputError):
                    run(e)

    def test_legitimately_nullable_fields_still_audit(self):
        # dlq/heartbeat null and the nullable scalars are findings or fine,
        # never input errors and never a silent clean PASS where unsafe.
        e = healthy(); q0(e)["dlq"] = None
        self.assertIn("no-dlq", rules(run(e)))
        e = healthy(); c0(e)["heartbeat"] = None
        self.assertEqual(run(e)["verdict"], "PASS")
        e = healthy(); q0(e)["max_receive_count"] = None
        self.assertIn("unbounded-receives", rules(run(e)))
        e = healthy(); q0(e)["dlq"]["alarm"]["threshold_messages"] = None
        self.assertIn("dlq-alarm-threshold-missing", rules(run(e)))
        e = healthy(); q0(e)["dlq"]["redrive"]["max_messages_per_second"] = None
        self.assertIn("dlq-redrive-unlimited", rules(run(e)))
        e = healthy(); c0(e)["idempotency"]["key_source"] = None
        self.assertIn("idempotency-key-source-missing", rules(run(e)))

    def test_uncomputable_capacity_never_clean_pass(self):
        e = healthy(); del c0(e)["processing_time_seconds"]["p50"]
        r = run(e)
        self.assertNotEqual(r["verdict"], "PASS")
        self.assertIn("missing-evidence", rules(r))

    # CRITICAL 2: FIFO effective capacity caps every downstream computation.
    def test_fifo_capacity_capped_for_all_downstream_math(self):
        e = healthy()
        e["queues"] = e["queues"][1:]; e["consumers"] = e["consumers"][1:]
        q, c = e["queues"][0], e["consumers"][0]
        q.update(partitions=1, arrival_rate_per_second=0.6,
                 peak_arrival_rate_per_second=50, backlog_messages=100000,
                 visibility_timeout_seconds=120)
        q["dlq"]["redrive"]["max_messages_per_second"] = 50
        c.update(concurrency=100, batch_size=1, batch_processing="sequential",
                 max_in_flight=100, downstream_max_concurrency=1000)
        c["processing_time_seconds"] = {"p50": 1, "p95": 1, "p99": 1, "max": 1}
        c["autoscaling"] = {"enabled": True, "min_instances": 1,
                            "max_instances": 10, "current_instances": 1}
        r = run(e)
        m = r["metrics"]["payments-fifo"]
        # 100 slots x 1s service claims 100/s raw; 1 partition delivers 1/s.
        self.assertEqual(m["capacity_per_second"], 1.0)
        self.assertEqual(m["utilization"], 0.6)
        self.assertAlmostEqual(m["backlog_drain_hours"], 100000 / 0.4 / 3600, places=5)
        for rule in ("peak-capacity", "backlog-drain-too-slow",
                     "dlq-redrive-exceeds-spare-capacity"):
            self.assertEqual(severities(r, rule), ["fail"], rule)
        self.assertEqual(r["verdict"], "FAIL")

    def test_fifo_autoscaling_ceiling_also_capped(self):
        e = healthy()
        e["queues"] = e["queues"][1:]; e["consumers"] = e["consumers"][1:]
        q, c = e["queues"][0], e["consumers"][0]
        q.update(partitions=1, arrival_rate_per_second=0.9,
                 peak_arrival_rate_per_second=0.9, backlog_messages=0)
        c.update(concurrency=100, batch_size=1, batch_processing="sequential",
                 max_in_flight=100, downstream_max_concurrency=1000)
        c["processing_time_seconds"] = {"p50": 1, "p95": 1, "p99": 1, "max": 1}
        c["autoscaling"] = {"enabled": True, "min_instances": 1,
                            "max_instances": 10, "current_instances": 1}
        # Required 0.9/0.7 = 1.29/s > FIFO ceiling 1/s, however many slots.
        self.assertEqual(severities(run(e), "autoscaling-ceiling"), ["fail"])

    # MAJOR 3: hostile policy/waiver types never traceback.
    def test_hostile_policy_and_waiver_types(self):
        with self.assertRaises(g.InputError):
            g.load_policy({"expected_environment": ["prod"]})
        with self.assertRaises(g.InputError):
            g.load_policy({"expected_environment": {"env": "prod"}})
        for bad_rule in (["x"], {"x": 1}, None, 42, True):
            with self.subTest(rule=bad_rule):
                r = run(healthy(), {"waivers": [waiver(rule=bad_rule)]})
                self.assertIn("waiver-invalid", rules(r))
        r = run(healthy(), {"waivers": [{
            "rule": ["x"], "queue": ["orders"], "consumer": {},
            "approver": ["a"], "requester": None, "expires_at": [],
            "reason": 42}]})
        self.assertIn("waiver-invalid", rules(r))

    def test_hostile_types_fuzz_never_traceback(self):
        hostile = [None, True, 1.5, "x", [], {}]  # incl. unhashable list/dict

        def paths(node, path=()):
            yield path
            if isinstance(node, dict):
                for k, v in node.items():
                    yield from paths(v, path + (k,))
            elif isinstance(node, list):
                for i, v in enumerate(node):
                    yield from paths(v, path + (i,))

        def set_path(node, path, value):
            for step in path[:-1]:
                node = node[step]
            node[path[-1]] = value

        checked = 0
        for path in paths(healthy()):
            if not path:
                continue
            for value in hostile:
                e = healthy()
                set_path(e, path, copy.deepcopy(value))
                checked += 1
                try:
                    report = run(e)
                except g.InputError:
                    continue
                g.mask_report(report, e)
                g.render_markdown(report)
        policy = g.template_policy()
        policy["waivers"] = [waiver(consumer=None)]
        for path in paths(policy):
            if not path:
                continue
            for value in hostile:
                pol = copy.deepcopy(policy)
                set_path(pol, path, copy.deepcopy(value))
                checked += 1
                try:
                    report = run(healthy(), pol)
                except g.InputError:
                    continue
                g.mask_report(report, healthy())
        self.assertGreater(checked, 800)

    def test_hostile_policy_file_cli_no_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            export_path = os.path.join(tmp, "export.json")
            policy_path = os.path.join(tmp, "policy.json")
            with open(export_path, "w") as fh:
                json.dump(healthy(), fh)
            with open(policy_path, "w") as fh:
                json.dump({"expected_environment": ["prod"],
                           "waivers": [{"rule": ["x"]}]}, fh)
            out = subprocess.run(
                [sys.executable, SCRIPT, "check", export_path,
                 "--policy", policy_path,
                 "--now", NOW.strftime("%Y-%m-%dT%H:%M:%SZ")],
                capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 1)
        self.assertNotIn("Traceback", out.stderr)

    # MAJOR 4: masked mode is single-pass, not quadratic in fleet size.
    def test_masked_report_scales_to_1000_queues(self):
        e = healthy()
        queues, consumers = [], []
        for i in range(1000):
            q = copy.deepcopy(e["queues"][0])
            q["name"] = f"queue-{i:04d}"
            q["dlq"]["name"] = f"queue-{i:04d}-dlq"
            queues.append(q)
            c = copy.deepcopy(e["consumers"][0])
            c["name"] = f"worker-{i:04d}"
            c["queue"] = q["name"]
            c["retry"]["jitter"] = False  # one finding per queue
            consumers.append(c)
        e["queues"], e["consumers"] = queues, consumers
        report = run(e)
        start = time.monotonic()
        masked = g.mask_report(report, e)
        elapsed = time.monotonic() - start
        # Was ~20s (one regex per name per string); single-pass is <1s.
        # Bound is generous for slow CI but still catches the quadratic.
        self.assertLess(elapsed, 5.0)
        blob = json.dumps(masked)
        self.assertNotIn("queue-0500", blob.replace("queue-0500-dlq", ""))
        self.assertNotIn("worker-0500", blob)

    # MAJOR 5: masked leaks via repr-escaped names / unknown fields.
    def test_masked_repr_escaped_names_do_not_leak(self):
        for secret in ("sec\\ret-queue", "sec\nret-queue", "sec\tret-queue"):
            with self.subTest(secret=secret):
                e = healthy()
                q0(e)["name"] = secret
                c0(e)["queue"] = secret
                q0(e)["dlq"] = None  # finding message embeds the name via !r
                masked = g.mask_report(run(e), e)
                blob = json.dumps(masked)
                self.assertNotIn(secret, blob)
                self.assertNotIn(repr(secret)[1:-1], blob)

    def test_masked_unknown_field_and_waiver_rule_redacted(self):
        e = healthy()
        q0(e)["topsecretfield"] = 1
        masked = g.mask_report(run(e), e)
        self.assertNotIn("topsecretfield", json.dumps(masked))
        self.assertIn("masked-field", json.dumps(masked))
        r = run(healthy(), {"waivers": [waiver(rule="topsecret-rule")]})
        masked = g.mask_report(r, healthy())
        self.assertNotIn("topsecret-rule", json.dumps(masked))
        self.assertIn("masked-rule", json.dumps(masked))

    # MINOR 6: autoscaling ceilings sum across fleets, once per queue.
    def _two_fleet_export(self, max_instances):
        e = healthy()
        e["queues"] = e["queues"][:1]
        q = e["queues"][0]
        q.update(arrival_rate_per_second=100,
                 peak_arrival_rate_per_second=100, backlog_messages=0)
        c = e["consumers"][0]
        e["consumers"] = [c, copy.deepcopy(c)]
        e["consumers"][1]["name"] = "orders-worker-2"
        for cc in e["consumers"]:
            # 3 instances x 20 concurrency / 1s = 60/s current per fleet.
            cc.update(concurrency=20, batch_size=1,
                      batch_processing="sequential", max_in_flight=60,
                      downstream_max_concurrency=1000)
            cc["processing_time_seconds"] = {"p50": 1, "p95": 1, "p99": 1,
                                             "max": 1}
            cc["autoscaling"] = {"enabled": True, "min_instances": 1,
                                 "max_instances": max_instances,
                                 "current_instances": 3}
        return e

    def test_autoscaling_ceiling_summed_across_fleets(self):
        # Each fleet: 60/s current, 80/s ceiling. Required 100/0.7 = 142.9.
        # Per-fleet comparison false-FAILs both; summed 160/s suffices.
        r = run(self._two_fleet_export(max_instances=4))
        self.assertNotIn("autoscaling-ceiling", rules(r))

    def test_autoscaling_ceiling_summed_insufficient_one_finding(self):
        # Ceilings 60+60=120/s < 142.9 required: exactly one queue-scoped
        # finding, waivable with a queue-scope (consumer: null) waiver.
        e = self._two_fleet_export(max_instances=3)
        r = run(e)
        findings = [f for f in r["findings"]
                    if f["rule"] == "autoscaling-ceiling"]
        self.assertEqual(len(findings), 1)
        self.assertIsNone(findings[0]["consumer"])
        r = run(e, {"waivers": [waiver(rule="autoscaling-ceiling")]})
        self.assertEqual(r["summary"]["waived"], 1)

    # MINOR 7: extreme max tail behind flat percentiles warns.
    def test_max_tail_skew_warns(self):
        e = healthy()
        c0(e)["processing_time_seconds"] = {"p50": 1, "p95": 1, "p99": 1,
                                            "max": 100}
        q0(e)["visibility_timeout_seconds"] = 150
        r = run(e)
        self.assertEqual(severities(r, "processing-time-skew"), ["warning"])
        self.assertNotEqual(r["verdict"], "PASS")

    # MINOR 8: shared downstream aggregates across fleets.
    def test_shared_downstream_aggregates_across_fleets(self):
        e = healthy()
        extra = copy.deepcopy(c0(e))
        extra["name"] = "orders-worker-2"
        e["consumers"].append(extra)
        for cc in e["consumers"]:
            cc.update(max_in_flight=100, downstream_max_concurrency=100)
        r = run(e)
        self.assertEqual(severities(r, "prefetch-shared-downstream"), ["fail"])
        self.assertNotIn("prefetch-exceeds-downstream", rules(r))
        for cc in e["consumers"]:
            cc["max_in_flight"] = 50  # combined 100 == shared capacity
        self.assertNotIn("prefetch-shared-downstream", rules(run(e)))

    # MINOR 9: fingerprint distinguishes weakening from compliant policy.
    def test_fingerprint_distinguishes_policy_weakening(self):
        weakened = run(healthy(), {"min_headroom_ratio": 0.05})
        compliant = run(healthy(), {"min_headroom_ratio": 0.1})
        self.assertEqual(weakened["verdict"], "FAIL")
        self.assertEqual(compliant["verdict"], "PASS")
        self.assertNotEqual(weakened["fingerprint"], compliant["fingerprint"])

    # MINOR 10: zero-width/format chars cannot disguise self-approval.
    def test_waiver_identity_zero_width_normalized(self):
        for disguise in ("lead-a\u200b", "lead-a\u200c", "lead-a\u200d",
                         "lead-a\ufeff", "lead-a\u00ad", "\uff4cead-a"):
            with self.subTest(approver=disguise):
                e = healthy()
                q0(e)["dlq"]["alarm"]["enabled"] = False
                r = run(e, {"waivers": [waiver(approver=disguise,
                                               requester="lead-a")]})
                self.assertIn("waiver-invalid", rules(r))
                self.assertEqual(r["summary"]["waived"], 0)

    # MINOR 11: tiny initial delay must not saturate total retry delay.
    def test_tiny_initial_delay_does_not_saturate(self):
        delay = g.total_retry_delay({
            "max_attempts": 71, "backoff": "exponential",
            "initial_delay_seconds": 1e-20, "max_delay_seconds": None})
        self.assertAlmostEqual(delay, 1e-20 * (2 ** 70 - 1), places=6)
        # Genuinely huge totals still saturate instead of overflowing.
        self.assertEqual(g.total_retry_delay({
            "max_attempts": 100, "backoff": "exponential",
            "initial_delay_seconds": 1, "max_delay_seconds": None}),
            g.RETRY_DELAY_SATURATION)
        e = healthy()
        c0(e)["retry"].update(max_attempts=71, initial_delay_seconds=1e-20,
                              max_delay_seconds=10 ** 9)
        r = run(e)
        self.assertNotIn("retry-delay-too-long", rules(r))
        self.assertNotIn("retry-delay-exceeds-retention", rules(r))


class TestPostPassPolishRegressions(unittest.TestCase):
    """Non-blocking findings from the 2.1.0 quality-gate review (9.2/10)."""

    def _alarm_missing(self):
        e = healthy()
        q0(e)["dlq"]["alarm"] = {"enabled": False, "threshold_messages": None}
        return e

    # MEDIUM: non-string waiver rule/queue must not leak through the
    # waiver-invalid message into --masked output (masking only redacts
    # string unknown rules/fields, so hostile nested values are never
    # repr'd into the message in the first place).
    def test_non_string_waiver_queue_does_not_leak_masked(self):
        e = self._alarm_missing()
        r = run(e, waivers=[waiver(queue={"secretqueue": "hunter2"})])
        self.assertIn("waiver-invalid", rules(r))
        for blob in (json.dumps(r), json.dumps(g.mask_report(r, e)),
                     g.render_markdown(g.mask_report(r, e))):
            self.assertNotIn("secretqueue", blob)
            self.assertNotIn("hunter2", blob)
        message = [f["message"] for f in r["findings"]
                   if f["rule"] == "waiver-invalid"][0]
        self.assertIn("queue=<non-string dict>", message)

    def test_non_string_waiver_rule_does_not_leak_masked(self):
        e = self._alarm_missing()
        for hostile in (["secretrule"], {"secretrule": "hunter2"}):
            with self.subTest(rule=type(hostile).__name__):
                r = run(e, waivers=[waiver(rule=hostile)])
                self.assertIn("waiver-invalid", rules(r))
                for blob in (json.dumps(r),
                             json.dumps(g.mask_report(r, e))):
                    self.assertNotIn("secretrule", blob)
                    self.assertNotIn("hunter2", blob)

    def test_non_string_global_waiver_queue_and_consumer_do_not_leak(self):
        e = self._alarm_missing()
        cases = [
            waiver(rule="stale-export", queue={"secretqueue": "hunter2"}),
            waiver(rule="retry-no-jitter",
                   consumer={"secretconsumer": "hunter2"}),
        ]
        for w in cases:
            with self.subTest(rule=w["rule"]):
                r = run(e, waivers=[w])
                self.assertIn("waiver-invalid", rules(r))
                blob = json.dumps(g.mask_report(r, e))
                for secret in ("secretqueue", "secretconsumer", "hunter2"):
                    self.assertNotIn(secret, blob)

    # Docs/code alignment: masked fingerprint is replaced, not removed.
    def test_masked_fingerprint_is_replaced_with_masked(self):
        e = healthy()
        masked = g.mask_report(run(e), e)
        self.assertEqual(masked["fingerprint"], "masked")

    # LOW scale: waiver matching is indexed by (rule, queue, consumer),
    # with scope exactness and duplicate-waiver behavior unchanged.
    def test_waiver_matching_indexed_at_scale(self):
        pol, _ = g.load_policy(None)
        aud = g.Auditor({}, pol, NOW)
        for i in range(20000):
            aud.add("dlq-alarm-missing", "fail", "m", queue=f"queue-{i}")
        waivers = [waiver(queue=f"queue-{i}") for i in range(19000, 20000)]
        start = time.monotonic()
        used = g._apply_waivers(aud, waivers, pol, NOW)
        elapsed = time.monotonic() - start
        self.assertEqual(len(used), 1000)
        self.assertEqual(sum(1 for f in aud.findings if f["waived"]), 1000)
        self.assertLess(elapsed, 2.0)  # indexed: milliseconds, not O(W x F)

    def test_indexed_waiver_scope_exactness_and_duplicates(self):
        e = self._alarm_missing()
        c0(e)["retry"]["jitter"] = False
        # Queue-scoped waiver waives only the queue-level finding; an
        # identical second waiver then matches nothing (waiver-unused).
        r = run(e, waivers=[waiver(), waiver()])
        self.assertEqual(r["summary"]["waived"], 1)
        self.assertIn("waiver-unused", rules(r))
        self.assertIn("retry-no-jitter", rules(r))
        self.assertFalse([f for f in r["findings"]
                          if f["rule"] == "retry-no-jitter"][0]["waived"])


class TestCli(unittest.TestCase):
    def cli(self, *args, stdin_file=None):
        return subprocess.run([sys.executable, SCRIPT, *args],
                              capture_output=True, text=True, timeout=30)

    def write_tmp(self, payload):
        fh = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        fh.write(payload if isinstance(payload, str) else json.dumps(payload))
        fh.close()
        self.addCleanup(os.unlink, fh.name)
        return fh.name

    def test_template_then_check_passes(self):
        tpl = self.cli("template")
        self.assertEqual(tpl.returncode, 0)
        path = self.write_tmp(tpl.stdout)
        checked = self.cli("check", path)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertEqual(json.loads(checked.stdout)["verdict"], "PASS")

    def test_template_policy(self):
        out = self.cli("template", "--policy")
        self.assertEqual(out.returncode, 0)
        policy = json.loads(out.stdout)
        self.assertIn("min_headroom_ratio", policy)
        g.load_policy(policy)  # must validate

    def test_check_exit_codes(self):
        e = healthy(); c0(e)["retry"]["jitter"] = False
        path = self.write_tmp(e)
        now = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(self.cli("check", path, "--now", now).returncode, 2)
        e = healthy(); q0(e)["dlq"] = None
        path = self.write_tmp(e)
        self.assertEqual(self.cli("check", path, "--now", now).returncode, 3)

    def test_check_markdown_and_masked(self):
        e = healthy(); q0(e)["dlq"] = None
        path = self.write_tmp(e)
        now = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
        md = self.cli("check", path, "--now", now, "--format", "md", "--masked")
        self.assertEqual(md.returncode, 3)
        self.assertIn("queue-001", md.stdout)
        self.assertNotIn("orders", md.stdout.replace("orders-worker", ""))

    def test_plan_subcommand(self):
        e = healthy(); q0(e)["dlq"] = None
        path = self.write_tmp(e)
        now = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
        out = self.cli("plan", path, "--now", now)
        self.assertEqual(out.returncode, 3)
        plan = json.loads(out.stdout)["remediation_plan"]
        self.assertTrue(any(p["rule"] == "no-dlq" for p in plan))

    def test_explain_rule_and_list(self):
        out = self.cli("explain", "no-dlq")
        self.assertEqual(out.returncode, 0)
        self.assertIn("Hard floor", out.stdout)
        out = self.cli("explain")
        self.assertIn("capacity-below-arrival", out.stdout)
        self.assertEqual(self.cli("explain", "bogus").returncode, 1)

    def test_usage_error_exits_1_not_2(self):
        self.assertEqual(self.cli("check").returncode, 1)
        self.assertEqual(self.cli("frobnicate").returncode, 1)
        self.assertEqual(self.cli().returncode, 1)

    def test_missing_file_exits_1_no_traceback(self):
        out = self.cli("check", "/nonexistent/export.json")
        self.assertEqual(out.returncode, 1)
        self.assertNotIn("Traceback", out.stderr)

    def test_hostile_file_exits_1_no_traceback(self):
        path = self.write_tmp('{"queues": NaN}')
        out = self.cli("check", path)
        self.assertEqual(out.returncode, 1)
        self.assertNotIn("Traceback", out.stderr)

    def test_policy_file_via_cli(self):
        e = healthy()
        q0(e)["dlq"]["alarm"] = {"enabled": False, "threshold_messages": None}
        export_path = self.write_tmp(e)
        policy_path = self.write_tmp({"waivers": [waiver()]})
        now = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
        out = self.cli("check", export_path, "--policy", policy_path, "--now", now)
        self.assertEqual(out.returncode, 2)
        self.assertEqual(json.loads(out.stdout)["summary"]["waived"], 1)


if __name__ == "__main__":
    unittest.main()
