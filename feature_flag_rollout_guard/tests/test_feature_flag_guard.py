import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import feature_flag_guard as g  # noqa: E402

AS_OF = date(2026, 12, 19)


def flag(**over):
    base = {
        "id": "checkout_v2", "type": "release", "environment": "prod",
        "status": "active", "owner": "checkout-team",
        "created_on": "2026-11-20", "expires_on": "2027-01-20",
        "default_value": False, "rollout_percent": 25,
        "previous_rollout_percent": 10, "target_segments": ["beta-users"],
        "dependencies": [], "kill_switch_id": "checkout_kill",
        "last_evaluated_on": "2026-12-19", "evaluations_30d": 1000,
        "criticality": "critical", "rollback_minutes": 5,
        "test_coverage": True, "description": "New checkout flow",
    }
    base.update(over)
    return base


def kill(**over):
    base = {
        "id": "checkout_kill", "type": "kill_switch", "environment": "prod",
        "status": "active", "owner": "checkout-team",
        "created_on": "2026-11-20", "next_review_on": "2027-05-20",
        "default_value": False, "rollout_percent": 0,
        "last_evaluated_on": "2026-12-19", "evaluations_30d": 1000,
        "criticality": "critical", "rollback_minutes": 2,
        "test_coverage": True, "last_tested_on": "2026-12-01",
        "description": "Emergency stop",
    }
    base.update(over)
    return base


def codes(data):
    _, _, findings, summary = g.evaluate(data, AS_OF)
    return {(f["flag"], f["code"], f["severity"]) for f in findings}, summary


def inv(*flags, policy=None):
    data = {"flags": list(flags)}
    if policy is not None:
        data["policy"] = policy
    return data


class TestHealthyAndExamples(unittest.TestCase):
    def test_healthy_pair_passes(self):
        found, summary = codes(inv(flag(), kill()))
        self.assertEqual(found, set())
        self.assertEqual(summary["verdict"], "PASS")

    def test_example_files(self):
        for name, verdict in (("inventory-healthy.json", "PASS"),
                              ("inventory-at-risk.json", "FAIL")):
            with open(os.path.join(ROOT, "examples", name)) as fh:
                data = json.load(fh)
            _, _, _, summary = g.evaluate(data, AS_OF)
            self.assertEqual(summary["verdict"], verdict, name)

    def test_at_risk_codes(self):
        with open(os.path.join(ROOT, "examples", "inventory-at-risk.json")) as fh:
            found, _ = codes(json.load(fh))
        for expected in [
            ("old_search_ranking", "flag-expired", "breaking"),
            ("old_search_ranking", "cleanup-overdue", "breaking"),
            ("old_search_ranking", "rollout-jump", "breaking"),
            ("admin_impersonation", "fail-open-permission", "breaking"),
            ("payments_kill", "kill-switch-untested", "breaking"),
            ("pricing_test_a", "exclusive-group-conflict", "breaking"),
        ]:
            self.assertIn(expected, found)


class TestValidationFailsClosed(unittest.TestCase):
    def assert_gate_error(self, data):
        with self.assertRaises(g.GateError):
            g.evaluate(data, AS_OF)

    def test_unknown_top_key(self):
        self.assert_gate_error({"flags": [], "extra": 1})

    def test_unknown_flag_key(self):
        self.assert_gate_error(inv(flag(surprise=True), kill()))

    def test_missing_required_key(self):
        f = flag()
        del f["owner"]
        self.assert_gate_error(inv(f, kill()))

    def test_duplicate_id(self):
        self.assert_gate_error(inv(flag(), flag(), kill()))

    def test_bool_is_not_percent(self):
        self.assert_gate_error(inv(flag(rollout_percent=True), kill()))

    def test_percent_out_of_range(self):
        self.assert_gate_error(inv(flag(rollout_percent=101), kill()))

    def test_bad_id(self):
        self.assert_gate_error(inv(flag(id="Checkout V2"), kill()))

    def test_future_created(self):
        self.assert_gate_error(inv(flag(created_on="2027-01-01"), kill()))

    def test_expiry_before_creation(self):
        self.assert_gate_error(inv(flag(expires_on="2026-01-01"), kill()))

    def test_release_requires_expiry(self):
        f = flag()
        del f["expires_on"]
        self.assert_gate_error(inv(f, kill()))

    def test_ops_requires_review_date(self):
        f = flag(type="ops")
        del f["expires_on"]
        self.assert_gate_error(inv(f, kill()))

    def test_duplicate_segments(self):
        self.assert_gate_error(inv(flag(target_segments=["a", "a"]), kill()))

    def test_self_dependency(self):
        self.assert_gate_error(inv(flag(dependencies=["checkout_v2"]), kill()))

    def test_self_kill_switch(self):
        self.assert_gate_error(inv(flag(kill_switch_id="checkout_v2"), kill()))

    def test_unknown_policy_key(self):
        self.assert_gate_error(inv(flag(), kill(), policy={"nope": 1}))

    def test_bad_policy_type(self):
        self.assert_gate_error(inv(flag(), kill(), policy={"require_owner": "yes"}))

    def test_duplicate_json_key_rejected(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write('{"flags": [], "flags": []}')
            path = fh.name
        try:
            with self.assertRaises(g.GateError):
                g.load_inventory(path)
        finally:
            os.unlink(path)

    def test_nan_rejected(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write('{"flags": [{"rollout_percent": NaN}]}')
            path = fh.name
        try:
            with self.assertRaises(g.GateError):
                g.load_inventory(path)
        finally:
            os.unlink(path)


class TestFindings(unittest.TestCase):
    def test_expired_and_expiring(self):
        found, _ = codes(inv(flag(expires_on="2026-12-01"), kill()))
        self.assertIn(("checkout_v2", "flag-expired", "breaking"), found)
        found, _ = codes(inv(flag(expires_on="2026-12-25"), kill()))
        self.assertIn(("checkout_v2", "flag-expiring", "warning"), found)

    def test_stale_by_type_budget(self):
        found, _ = codes(inv(flag(created_on="2026-06-01",
                                  expires_on="2027-06-01"), kill()))
        self.assertIn(("checkout_v2", "stale-flag", "breaking"), found)

    def test_ownerless_critical_breaks_medium_warns(self):
        found, _ = codes(inv(flag(owner=None), kill()))
        self.assertIn(("checkout_v2", "ownerless-flag", "breaking"), found)
        found, _ = codes(inv(flag(owner=None, criticality="medium"), kill()))
        self.assertIn(("checkout_v2", "ownerless-flag", "warning"), found)

    def test_cleanup_overdue_at_full_rollout(self):
        found, _ = codes(inv(flag(created_on="2026-10-01",
                                  rollout_percent=100,
                                  previous_rollout_percent=100), kill()))
        self.assertIn(("checkout_v2", "cleanup-overdue", "breaking"), found)
        # Exact clock via full_rollout_since.
        found, _ = codes(inv(flag(created_on="2026-10-01",
                                  rollout_percent=100,
                                  previous_rollout_percent=75,
                                  full_rollout_since="2026-11-01"), kill()))
        self.assertIn(("checkout_v2", "cleanup-overdue", "breaking"), found)
        # Just finished a gradual rollout: warning, not breaking.
        found, _ = codes(inv(flag(created_on="2026-09-01",
                                  rollout_percent=100,
                                  previous_rollout_percent=75), kill()))
        self.assertNotIn(("checkout_v2", "cleanup-overdue", "breaking"), found)
        self.assertIn(("checkout_v2", "cleanup-due-soon", "warning"), found)

    def test_rollout_jump_severity_by_criticality(self):
        found, _ = codes(inv(flag(rollout_percent=90,
                                  previous_rollout_percent=10), kill()))
        self.assertIn(("checkout_v2", "rollout-jump", "breaking"), found)
        found, _ = codes(inv(flag(rollout_percent=90,
                                  previous_rollout_percent=10,
                                  criticality="low"), kill()))
        self.assertIn(("checkout_v2", "rollout-jump", "warning"), found)

    def test_rollout_decrease_is_not_a_jump(self):
        found, _ = codes(inv(flag(rollout_percent=5,
                                  previous_rollout_percent=80), kill()))
        self.assertNotIn(("checkout_v2", "rollout-jump", "breaking"), found)
        self.assertNotIn(("checkout_v2", "rollout-jump", "warning"), found)

    def test_fail_open_permission(self):
        perm = flag(id="admin_perm", type="permission", default_value=True,
                    criticality="high")
        del perm["expires_on"]
        perm["next_review_on"] = "2027-03-01"
        found, _ = codes(inv(perm, kill()))
        self.assertIn(("admin_perm", "fail-open-permission", "breaking"), found)

    def test_fallback_exposes_all(self):
        found, _ = codes(inv(flag(default_value=True), kill()))
        self.assertIn(("checkout_v2", "fallback-exposes-all", "breaking"), found)
        found, _ = codes(inv(flag(default_value=True, criticality="medium"),
                             kill()))
        self.assertIn(("checkout_v2", "fallback-exposes-all", "warning"), found)
        ops = flag(id="rate_limit_ops", type="ops", default_value=True,
                   rollout_percent=0, previous_rollout_percent=0)
        del ops["expires_on"]
        ops["next_review_on"] = "2027-05-20"
        found, _ = codes(inv(ops, kill()))
        self.assertIn(("rate_limit_ops", "fallback-exposes-all", "breaking"),
                      found)

    def test_missing_kill_switch_critical(self):
        found, _ = codes(inv(flag(kill_switch_id=None)))
        self.assertIn(("checkout_v2", "missing-kill-switch", "breaking"), found)

    def test_kill_switch_reference_problems(self):
        found, _ = codes(inv(flag(kill_switch_id="ghost_kill")))
        self.assertIn(("checkout_v2", "kill-switch-missing", "breaking"), found)
        other = flag(id="other_flag", criticality="low", kill_switch_id=None)
        found, _ = codes(inv(flag(kill_switch_id="other_flag"), other))
        self.assertIn(("checkout_v2", "kill-switch-wrong-type", "breaking"), found)
        found, _ = codes(inv(flag(), kill(status="retiring",
                                          rollout_percent=0)))
        self.assertIn(("checkout_v2", "kill-switch-not-active", "breaking"), found)
        found, _ = codes(inv(flag(), kill(environment="staging")))
        self.assertIn(("checkout_v2", "kill-switch-environment-mismatch",
                       "breaking"), found)

    def test_kill_switch_untested_and_stale_test(self):
        k = kill()
        del k["last_tested_on"]
        found, _ = codes(inv(flag(), k))
        self.assertIn(("checkout_kill", "kill-switch-untested", "breaking"), found)
        found, _ = codes(inv(flag(), kill(last_tested_on="2026-08-01",
                                          created_on="2026-07-01")))
        self.assertIn(("checkout_kill", "kill-switch-untested", "breaking"), found)

    def test_evaluation_stale_and_no_evaluations(self):
        found, _ = codes(inv(flag(created_on="2026-09-01",
                                  last_evaluated_on="2026-10-01",
                                  evaluations_30d=0), kill()))
        self.assertIn(("checkout_v2", "evaluation-stale", "breaking"), found)
        self.assertIn(("checkout_v2", "no-evaluations", "warning"), found)

    def test_kill_switch_exempt_from_evaluation_staleness(self):
        k = kill(last_evaluated_on="2026-11-20", evaluations_30d=0)
        found, _ = codes(inv(flag(), k))
        self.assertFalse(any(c == "evaluation-stale" and f == "checkout_kill"
                             for f, c, _ in found))

    def test_dependency_problems(self):
        found, _ = codes(inv(flag(dependencies=["ghost"]), kill()))
        self.assertIn(("checkout_v2", "dependency-missing", "breaking"), found)
        dep = flag(id="base_flag", status="retired", rollout_percent=0,
                   criticality="low", kill_switch_id=None)
        found, _ = codes(inv(flag(dependencies=["base_flag"]), dep, kill()))
        self.assertIn(("checkout_v2", "dependency-retired", "breaking"), found)

    def test_dependency_behind_rollout(self):
        dep = flag(id="base_flag", rollout_percent=10,
                   previous_rollout_percent=10, criticality="low",
                   kill_switch_id=None)
        found, _ = codes(inv(flag(dependencies=["base_flag"],
                                  rollout_percent=80,
                                  previous_rollout_percent=80), dep, kill()))
        self.assertIn(("checkout_v2", "dependency-behind-rollout",
                       "breaking"), found)

    def test_dependency_cycle(self):
        a = flag(id="flag_a", dependencies=["flag_b"], criticality="low",
                 kill_switch_id=None)
        b = flag(id="flag_b", dependencies=["flag_a"], criticality="low",
                 kill_switch_id=None)
        found, _ = codes(inv(a, b))
        self.assertTrue(any(c == "dependency-cycle" for _, c, _ in found))

    def test_exclusive_group_overlap_and_disjoint(self):
        def exp(fid, segments):
            return flag(id=fid, type="experiment", criticality="medium",
                        kill_switch_id=None, exclusive_group="pricing",
                        target_segments=segments, rollout_percent=30,
                        previous_rollout_percent=30)
        found, _ = codes(inv(exp("exp_a", ["new"]), exp("exp_b", ["new"])))
        self.assertTrue(any(c == "exclusive-group-conflict"
                            for _, c, _ in found))
        found, _ = codes(inv(exp("exp_a", ["new"]), exp("exp_b", ["old"])))
        self.assertFalse(any(c == "exclusive-group-conflict"
                             for _, c, _ in found))
        # Unsegmented means everyone: overlaps any segment.
        found, _ = codes(inv(exp("exp_a", []), exp("exp_b", ["old"])))
        self.assertTrue(any(c == "exclusive-group-conflict"
                            for _, c, _ in found))
        # Different environments never conflict.
        b = exp("exp_b", ["new"])
        b["environment"] = "staging"
        found, _ = codes(inv(exp("exp_a", ["new"]), b))
        self.assertFalse(any(c == "exclusive-group-conflict"
                             for _, c, _ in found))

    def test_retired_but_serving(self):
        found, _ = codes(inv(flag(status="retired", rollout_percent=10), kill()))
        self.assertIn(("checkout_v2", "retired-but-serving", "breaking"), found)

    def test_review_overdue(self):
        ops = flag(id="cache_ops", type="ops", criticality="medium",
                   kill_switch_id=None)
        del ops["expires_on"]
        ops["next_review_on"] = "2026-12-01"
        found, _ = codes(inv(ops))
        self.assertIn(("cache_ops", "review-overdue", "breaking"), found)

    def test_rollback_and_coverage(self):
        found, _ = codes(inv(flag(rollback_minutes=60, test_coverage=False),
                             kill()))
        self.assertIn(("checkout_v2", "rollback-too-slow", "breaking"), found)
        self.assertIn(("checkout_v2", "no-test-coverage", "breaking"), found)
        f = flag()
        del f["rollback_minutes"]
        found, _ = codes(inv(f, kill()))
        self.assertIn(("checkout_v2", "rollback-unplanned", "breaking"), found)

    def test_policy_weakening_visible(self):
        found, _ = codes(inv(flag(), kill(),
                             policy={"require_owner": False,
                                     "max_rollout_jump_percent": 90,
                                     "max_age_days": {"release": 365}}))
        weakened = [1 for _, c, _ in found if c == "policy-weakened"]
        self.assertEqual(len(weakened), 1)  # set of tuples collapses; check below
        _, _, findings, _ = g.evaluate(
            inv(flag(), kill(), policy={"require_owner": False,
                                        "max_rollout_jump_percent": 90,
                                        "max_age_days": {"release": 365}}),
            AS_OF)
        self.assertEqual(
            sum(1 for x in findings if x["code"] == "policy-weakened"), 3)

    def test_empty_inventory_warns(self):
        found, summary = codes({"flags": []})
        self.assertIn((None, "empty-inventory", "warning"), found)
        self.assertEqual(summary["stale_share_of_live"], "0/0")

    def test_summary_denominators(self):
        _, summary = codes(inv(flag(expires_on="2026-12-01"), kill(),
                               flag(id="gone", status="retired",
                                    rollout_percent=0, criticality="low",
                                    kill_switch_id=None)))
        self.assertEqual(summary["total_flags"], 3)
        self.assertEqual(summary["live_flags"], 2)
        self.assertEqual(summary["stale_share_of_live"], "1/2")

    def test_owner_email_masked_in_plan(self):
        _, flags, findings, _ = g.evaluate(
            inv(flag(owner="jane.doe@example.com", expires_on="2026-12-01"),
                kill()), AS_OF)
        rows = g.build_plan(flags, findings)
        self.assertEqual(rows[0]["owner"], "j***@example.com")

    def test_plan_orders_breaking_first(self):
        _, flags, findings, _ = g.evaluate(
            inv(flag(expires_on="2026-12-01"),
                flag(id="warn_flag", criticality="low", kill_switch_id=None,
                     owner=None)), AS_OF)
        rows = g.build_plan(flags, findings)
        self.assertEqual(rows[0]["severity"], "breaking")

    def test_fingerprint_stable_and_sensitive(self):
        data = inv(flag(), kill())
        reordered = json.loads(json.dumps(data, sort_keys=True))
        self.assertEqual(g.fingerprint(data), g.fingerprint(reordered))
        changed = copy.deepcopy(data)
        changed["flags"][0]["rollout_percent"] = 26
        self.assertNotEqual(g.fingerprint(data), g.fingerprint(changed))



class TestReviewerRegressions(unittest.TestCase):
    def test_dependency_behind_rollout_ops_and_retiring(self):
        ops = flag(id="backend_ops", type="ops", rollout_percent=0,
                   previous_rollout_percent=0, criticality="low",
                   kill_switch_id=None)
        del ops["expires_on"]
        ops["next_review_on"] = "2027-05-20"
        found, _ = codes(inv(flag(dependencies=["backend_ops"],
                                  rollout_percent=100,
                                  previous_rollout_percent=100,
                                  full_rollout_since="2026-12-10"),
                             ops, kill()))
        self.assertIn(("checkout_v2", "dependency-behind-rollout",
                       "breaking"), found)
        dep = flag(id="base_flag", status="retiring", rollout_percent=10,
                   previous_rollout_percent=10, criticality="low",
                   kill_switch_id=None)
        found, _ = codes(inv(flag(dependencies=["base_flag"],
                                  rollout_percent=100,
                                  previous_rollout_percent=100,
                                  full_rollout_since="2026-12-10"),
                             dep, kill()))
        self.assertIn(("checkout_v2", "dependency-behind-rollout",
                       "breaking"), found)

    def test_padded_and_case_variant_segments(self):
        with self.assertRaises(g.GateError):
            g.evaluate(inv(flag(target_segments=["beta", " beta"]), kill()),
                       AS_OF)
        with self.assertRaises(g.GateError):
            g.evaluate(inv(flag(exclusive_group=" pricing"), kill()), AS_OF)
        def exp(fid, segments, group):
            return flag(id=fid, type="experiment", criticality="medium",
                        kill_switch_id=None, exclusive_group=group,
                        target_segments=segments, rollout_percent=30,
                        previous_rollout_percent=30)
        found, _ = codes(inv(exp("exp_a", ["New-Users"], "Pricing"),
                             exp("exp_b", ["new-users"], "pricing")))
        self.assertTrue(any(c == "exclusive-group-conflict"
                            for _, c, _ in found))

    def test_rollout_history_missing_and_segment_expansion(self):
        f = flag(rollout_percent=100, full_rollout_since="2026-12-18")
        del f["previous_rollout_percent"]
        found, _ = codes(inv(f, kill()))
        self.assertIn(("checkout_v2", "rollout-history-missing", "warning"),
                      found)
        found, _ = codes(inv(flag(target_segments=[],
                                  previous_target_segments=["internal"]),
                             kill()))
        self.assertIn(("checkout_v2", "segment-expansion-to-everyone",
                       "breaking"), found)

    def test_plan_includes_policy_rows(self):
        _, flags, findings, _ = g.evaluate(
            inv(flag(), kill(), policy={"require_owner": False}), AS_OF)
        rows = g.build_plan(flags, findings)
        self.assertEqual([r["flag"] for r in rows], ["(policy)"])

    def test_long_dependency_chain_no_recursion(self):
        flags = []
        for i in range(3000):
            flags.append(flag(id=f"flag_{i}", criticality="low",
                              kill_switch_id=None,
                              dependencies=[f"flag_{i+1}"] if i < 2999 else []))
        _, _, findings, _ = g.evaluate({"flags": flags}, AS_OF)
        self.assertFalse(any(x["code"] == "dependency-cycle"
                             for x in findings))

    def test_absurd_end_date_warns(self):
        found, _ = codes(inv(flag(expires_on="2099-01-01"), kill()))
        self.assertIn(("checkout_v2", "end-date-beyond-age-budget",
                       "warning"), found)

    def test_young_flag_zero_evaluations_warns(self):
        found, _ = codes(inv(flag(evaluations_30d=0), kill()))
        self.assertIn(("checkout_v2", "no-evaluations", "warning"), found)

    def test_undeclared_criticality_warns(self):
        f = flag(criticality="medium", kill_switch_id=None)
        del f["criticality"]
        found, _ = codes(inv(f))
        self.assertIn(("checkout_v2", "criticality-undeclared", "warning"),
                      found)

    def test_kill_switch_not_ready_for_critical(self):
        found, _ = codes(inv(flag(), kill(owner=None, test_coverage=False,
                                          criticality="low")))
        self.assertIn(("checkout_v2", "kill-switch-not-ready", "breaking"),
                      found)

    def test_retired_cycle_ignored_and_dev_downgraded(self):
        a = flag(id="flag_a", status="retired", rollout_percent=0,
                 dependencies=["flag_b"], criticality="low",
                 kill_switch_id=None)
        b = flag(id="flag_b", status="retired", rollout_percent=0,
                 dependencies=["flag_a"], criticality="low",
                 kill_switch_id=None)
        found, _ = codes(inv(a, b))
        self.assertFalse(any(c == "dependency-cycle" for _, c, _ in found))
        dev = flag(id="dev_flag", environment="dev", criticality="low",
                   kill_switch_id=None, expires_on="2026-12-01")
        found, summary = codes(inv(dev))
        self.assertIn(("dev_flag", "flag-expired", "warning"), found)
        self.assertNotEqual(summary["verdict"], "FAIL")

    def test_fingerprint_semantic(self):
        data = inv(flag(), kill())
        shuffled = {"flags": list(reversed(data["flags"]))}
        self.assertEqual(g.fingerprint(data), g.fingerprint(shuffled))
        explicit = inv(flag(), kill(), policy={"warn_expiry_days": 14})
        self.assertEqual(g.fingerprint(data), g.fingerprint(explicit))



class TestReviewerRegressionsRound2(unittest.TestCase):
    def test_segmented_full_rollout_fallback_breaks(self):
        found, _ = codes(inv(flag(target_segments=["internal-only"],
                                  rollout_percent=100,
                                  previous_rollout_percent=100,
                                  full_rollout_since="2026-12-10",
                                  default_value=True), kill()))
        self.assertIn(("checkout_v2", "fallback-exposes-all", "breaking"),
                      found)

    def test_partial_segment_expansion(self):
        found, _ = codes(inv(flag(target_segments=["beta", "admins"],
                                  previous_target_segments=["beta"]),
                             kill()))
        self.assertIn(("checkout_v2", "segment-expansion", "breaking"), found)
        # Narrowing segments is not an expansion.
        found, _ = codes(inv(flag(target_segments=["beta"],
                                  previous_target_segments=["beta", "admins"]),
                             kill()))
        self.assertFalse(any(c.startswith("segment-expansion")
                             for _, c, _ in found))

    def test_kill_switch_engagement_is_not_a_jump(self):
        found, summary = codes(inv(flag(), kill(rollout_percent=100,
                                                previous_rollout_percent=0)))
        self.assertFalse(any(c == "rollout-jump" for _, c, _ in found))
        self.assertIn(("checkout_kill", "kill-switch-engaged", "warning"),
                      found)
        self.assertNotEqual(summary["verdict"], "FAIL")

    def test_dependency_on_kill_switch_not_behind(self):
        found, _ = codes(inv(flag(dependencies=["checkout_kill"]), kill()))
        self.assertFalse(any(c == "dependency-behind-rollout"
                             for _, c, _ in found))

    def test_exclusive_group_retiring_conflict(self):
        def exp(fid, status):
            return flag(id=fid, type="experiment", status=status,
                        criticality="medium", kill_switch_id=None,
                        exclusive_group="pricing",
                        target_segments=["new"], rollout_percent=50,
                        previous_rollout_percent=50)
        found, _ = codes(inv(exp("exp_a", "active"), exp("exp_b", "retiring")))
        self.assertTrue(any(c == "exclusive-group-conflict"
                            for _, c, _ in found))

    def test_fingerprint_null_and_case_and_order(self):
        a = inv(flag(target_segments=["Beta", "alpha"],
                     previous_target_segments=["x", "y"],
                     exclusive_group="Pricing"), kill())
        b_flag = flag(target_segments=["alpha", "beta"],
                      previous_target_segments=["y", "x"],
                      exclusive_group="pricing", description="New checkout flow")
        b = inv(b_flag, kill())
        self.assertEqual(g.fingerprint(a), g.fingerprint(b))
        c_flag = flag()
        c_flag["kill_switch_id"] = None
        d_flag = flag()
        del d_flag["kill_switch_id"]
        self.assertEqual(g.fingerprint(inv(c_flag)),
                         g.fingerprint(inv(d_flag)))

    def test_missing_kill_switch_warns_when_policy_off(self):
        found, _ = codes(inv(flag(kill_switch_id=None),
                             policy={"require_kill_switch_for_critical": False}))
        self.assertIn(("checkout_v2", "missing-kill-switch", "warning"), found)


class TestPostPassMinors(unittest.TestCase):
    def test_kill_switch_segment_widening_exempt(self):
        found, summary = codes(inv(flag(), kill(
            rollout_percent=50, previous_rollout_percent=50,
            target_segments=[], previous_target_segments=["beta"])))
        self.assertFalse(any(c.startswith("segment-expansion")
                             for _, c, _ in found))
        self.assertNotEqual(summary["verdict"], "FAIL")

    def test_history_threshold_tied_to_jump_policy(self):
        f = flag(rollout_percent=49)
        del f["previous_rollout_percent"]
        found, _ = codes(inv(f, kill()))
        self.assertIn(("checkout_v2", "rollout-history-missing", "warning"),
                      found)

    def test_unicode_normalization_folded(self):
        def exp(fid, segment):
            return flag(id=fid, type="experiment", criticality="medium",
                        kill_switch_id=None, exclusive_group="g",
                        target_segments=[segment], rollout_percent=30,
                        previous_rollout_percent=30)
        found, _ = codes(inv(exp("exp_a", "caf\u00e9"),
                             exp("exp_b", "cafe\u0301")))
        self.assertTrue(any(c == "exclusive-group-conflict"
                            for _, c, _ in found))

    def test_exclusive_group_aggregates_pairs(self):
        flags = [flag(id=f"exp_{i}", type="experiment",
                      criticality="medium", kill_switch_id=None,
                      exclusive_group="g", target_segments=[],
                      rollout_percent=10, previous_rollout_percent=10)
                 for i in range(30)]
        _, _, findings, _ = g.evaluate({"flags": flags}, AS_OF)
        conflicts = [x for x in findings
                     if x["code"] == "exclusive-group-conflict"]
        self.assertEqual(len(conflicts), 1)
        self.assertIn("435 overlapping flag pairs", conflicts[0]["message"])

class TestCli(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, os.path.join(ROOT, "scripts",
                                          "feature_flag_guard.py"), *args],
            capture_output=True, text=True)

    def test_exit_codes(self):
        healthy = os.path.join(ROOT, "examples", "inventory-healthy.json")
        at_risk = os.path.join(ROOT, "examples", "inventory-at-risk.json")
        self.assertEqual(self.run_cli("check", healthy, "--as-of",
                                      "2026-12-19").returncode, 0)
        self.assertEqual(self.run_cli("check", at_risk, "--as-of",
                                      "2026-12-19").returncode, 3)
        self.assertEqual(self.run_cli("check", "/nonexistent.json").returncode, 1)
        # Usage errors exit 1, never 2 (which means PASS_WITH_WARNINGS).
        self.assertEqual(self.run_cli("check").returncode, 1)
        self.assertEqual(self.run_cli("check", healthy,
                                      "--fail-on-warnings").returncode, 1)
        self.assertEqual(self.run_cli("fingerprint", healthy,
                                      "--json").returncode, 1)

    def test_fail_on_warning(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json",
                                         delete=False) as fh:
            json.dump(inv(flag(owner=None, criticality="low"), kill()), fh)
            path = fh.name
        try:
            self.assertEqual(self.run_cli("check", path, "--as-of",
                                          "2026-12-19").returncode, 2)
            self.assertEqual(self.run_cli("check", path, "--as-of",
                                          "2026-12-19",
                                          "--fail-on-warning").returncode, 3)
        finally:
            os.unlink(path)

    def test_json_output_and_fingerprint(self):
        healthy = os.path.join(ROOT, "examples", "inventory-healthy.json")
        out = self.run_cli("check", healthy, "--as-of", "2026-12-19", "--json")
        self.assertEqual(json.loads(out.stdout)["summary"]["verdict"], "PASS")
        out = self.run_cli("fingerprint", healthy, "--as-of", "2026-12-19")
        self.assertEqual(len(out.stdout.strip()), 64)


if __name__ == "__main__":
    unittest.main()
