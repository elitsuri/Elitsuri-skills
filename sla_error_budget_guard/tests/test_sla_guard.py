import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import sla_guard as g  # noqa: E402


def svc(**over):
    base = {
        "name": "checkout-api", "owner": "payments-team", "tier": "critical",
        "slo_target_percent": 99.9, "window_days": 30, "elapsed_days": 15,
        "total_events": 2_000_000, "bad_events": 800,
        "forecast_events_per_day": 133333,
        "data_updated_at": "2026-01-15T11:30:00Z",
        "windows": [
            {"window_minutes": 5, "total_events": 460, "bad_events": 0},
            {"window_minutes": 60, "total_events": 5555, "bad_events": 3},
            {"window_minutes": 30, "total_events": 2777, "bad_events": 1},
            {"window_minutes": 360, "total_events": 33333, "bad_events": 13},
            {"window_minutes": 120, "total_events": 11111, "bad_events": 4},
            {"window_minutes": 1440, "total_events": 133333, "bad_events": 53},
            {"window_minutes": 4320, "total_events": 400000, "bad_events": 160},
        ],
        "release": {"planned": True, "risk": "medium"},
    }
    base.update(over)
    return base


def doc(services=None, **over):
    d = {"as_of": "2026-01-15T12:00:00Z",
         "services": services if services is not None else [svc()]}
    d.update(over)
    return d


def codes(result, service=None):
    return [f["code"] for f in result["findings"]
            if service is None or f["service"] == service]


class BudgetMath(unittest.TestCase):
    def test_healthy_passes_clean(self):
        r = g.evaluate(doc())
        self.assertEqual(r["verdict"], "PASS")
        self.assertEqual(r["exit_code"], 0)
        s = r["services"][0]
        self.assertEqual(s["consumed_percent"], 20.0)
        self.assertEqual(s["remaining_percent"], 80.0)
        self.assertEqual(s["overall_burn_rate"], 0.4)
        self.assertEqual(s["release_decision"], "allowed")
        self.assertAlmostEqual(s["days_to_exhaustion"], 60.0, places=2)
        self.assertNotIn("projected-exhaustion", codes(r))

    def test_exhausted_fails_and_blocks(self):
        r = g.evaluate(doc([svc(bad_events=4500, windows=[])]))
        self.assertIn("budget-exhausted", codes(r))
        self.assertIn("release-blocked", codes(r))
        self.assertEqual(r["exit_code"], 3)
        self.assertAlmostEqual(r["services"][0]["consumed_percent"], 112.5, places=3)

    def test_exactly_exhausted_is_exhausted(self):
        r = g.evaluate(doc([svc(bad_events=4000, windows=[])]))
        self.assertIn("budget-exhausted", codes(r))

    def test_freeze_zone_breaking_low_zone_warning(self):
        freeze = g.evaluate(doc([svc(bad_events=3700, windows=[])]))
        self.assertIn("budget-freeze-zone", codes(freeze))
        self.assertAlmostEqual(freeze["services"][0]["remaining_percent"], 7.5, places=3)
        low = g.evaluate(doc([svc(bad_events=3200, windows=[],
                                   release={"planned": False})]))
        self.assertIn("budget-low", codes(low))
        self.assertNotIn("budget-freeze-zone", codes(low))

    def test_burn_above_one_and_projection(self):
        # 99.9% SLO, 1M events in 10 days, 1200 bad (0.12% vs 0.1% allowed,
        # burn 1.2). Expected window traffic 1M + 100k*20 = 3M, allowed
        # bad 3000, consumed 40%, remaining headroom 1800 bad events.
        # Future bad/day = 100k * 0.12% = 120, so exhaustion in 15 days,
        # inside the 20 days left; projected consumption = burn = 120%.
        r = g.evaluate(doc([svc(total_events=1_000_000, bad_events=1200,
                                elapsed_days=10, windows=[],
                                forecast_events_per_day=100000,
                                release={"planned": False})]))
        s = r["services"][0]
        self.assertEqual(s["overall_burn_rate"], 1.2)
        self.assertEqual(s["consumed_percent"], 40.0)
        self.assertEqual(s["days_to_exhaustion"], 15.0)
        self.assertEqual(s["projected_consumed_percent_at_window_end"], 120.0)
        self.assertIn("burn-rate-above-one", codes(r))
        self.assertIn("projected-exhaustion", codes(r))
        self.assertEqual(s["exhaustion_date"], "2026-01-30")

    def test_pace_ahead_of_window(self):
        # Expected window traffic 2M + 133333*25 = 5.33M, allowed bad 5333,
        # 3000 consumed = 56.25% in 5 of 30 days (16.7%): pace 3.375x.
        r = g.evaluate(doc([svc(bad_events=3000, elapsed_days=5, windows=[],
                                release={"planned": False})]))
        self.assertIn("pace-ahead-of-window", codes(r))
        self.assertAlmostEqual(r["services"][0]["pace_ratio"], 3.375, places=3)

    def test_forecast_inflation_warns(self):
        r = g.evaluate(doc([svc(forecast_events_per_day=2_000_000,
                                windows=[], release={"planned": False})]))
        self.assertIn("forecast-inflated", codes(r))
        r2 = g.evaluate(doc([svc(forecast_events_per_day=1000,
                                 windows=[], release={"planned": False})]))
        self.assertIn("forecast-deflated", codes(r2))

    def test_insufficient_data_fails_even_with_zero_bad(self):
        r = g.evaluate(doc([svc(total_events=200, bad_events=0, windows=[])]))
        self.assertIn("insufficient-data", codes(r))
        self.assertEqual(r["verdict"], "FAIL")

    def test_zero_traffic_no_division_crash(self):
        r = g.evaluate(doc([svc(total_events=0, bad_events=0, windows=[])]))
        s = r["services"][0]
        self.assertIsNone(s["consumed_percent"])
        self.assertIn("insufficient-data", codes(r))

    def test_statistically_unclear(self):
        # 9 bad of 10000 at 99.9%: point burn 0.9, Wilson upper > 1.
        r = g.evaluate(doc([svc(total_events=10000, bad_events=9,
                                elapsed_days=1, windows=[],
                                forecast_events_per_day=10000,
                                release={"planned": False})]))
        self.assertIn("statistically-unclear", codes(r))

    def test_wilson_upper_known_value(self):
        upper = g.wilson_upper(0, 1000, 1.96)
        self.assertAlmostEqual(upper, 0.003827, places=5)
        self.assertIsNone(g.wilson_upper(0, 0, 1.96))

    def test_weak_slo_target_warns(self):
        r = g.evaluate(doc([svc(slo_target_percent=98.0, bad_events=100,
                                windows=[], release={"planned": False})]))
        self.assertIn("slo-target-weak", codes(r))

    def test_stale_critical_breaking_standard_warning(self):
        stale = {"data_updated_at": "2026-01-10T12:00:00Z", "windows": []}
        crit = g.evaluate(doc([svc(**stale)]))
        self.assertEqual([f for f in crit["findings"]
                          if f["code"] == "stale-data"][0]["severity"],
                         "breaking")
        std = g.evaluate(doc([svc(tier="standard", **stale)]))
        self.assertEqual([f for f in std["findings"]
                          if f["code"] == "stale-data"][0]["severity"],
                         "warning")

    def test_forecast_derived_and_unknown(self):
        s = svc(windows=[])
        del s["forecast_events_per_day"]
        r = g.evaluate(doc([s]))
        self.assertEqual(r["services"][0]["forecast_source"],
                         "derived-from-elapsed")
        s2 = svc(windows=[], elapsed_days=0, total_events=0, bad_events=0)
        del s2["forecast_events_per_day"]
        r2 = g.evaluate(doc([s2]))
        self.assertEqual(r2["services"][0]["forecast_source"], "unknown")


class Alerts(unittest.TestCase):
    def hot_windows(self, long_bad, short_bad):
        return [{"window_minutes": 60, "total_events": 10000,
                 "bad_events": long_bad},
                {"window_minutes": 5, "total_events": 1000,
                 "bad_events": short_bad}]

    def test_page_pair_fires_and_blocks(self):
        r = g.evaluate(doc([svc(windows=self.hot_windows(200, 25))]))
        self.assertIn("page-fast-burn", codes(r))
        self.assertIn("release-blocked", codes(r))
        self.assertEqual(r["summary"]["page_alerts"], 1)

    def test_single_hot_window_does_not_page(self):
        # Long window hot, short window calm: multi-window must not page.
        r = g.evaluate(doc([svc(windows=self.hot_windows(200, 0))]))
        self.assertNotIn("page-fast-burn", codes(r))

    def test_incomplete_pair_hot_warns(self):
        r = g.evaluate(doc([svc(windows=[
            {"window_minutes": 60, "total_events": 10000, "bad_events": 200}])]))
        self.assertIn("alert-pair-incomplete", codes(r))
        self.assertNotIn("page-fast-burn", codes(r))

    def test_critical_missing_coverage_warns(self):
        r = g.evaluate(doc([svc(windows=[])]))
        self.assertIn("alert-coverage-missing", codes(r))

    def test_standard_missing_coverage_warns_and_blocks_release(self):
        r = g.evaluate(doc([svc(tier="standard", windows=[],
                                release={"planned": False})]))
        self.assertIn("alert-coverage-missing", codes(r))
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")
        planned = g.evaluate(doc([svc(tier="standard", windows=[])]))
        self.assertIn("release-blocked", codes(planned))

    def test_ticket_pair_warns_and_blocks_high_risk_only(self):
        windows = [
            {"window_minutes": 5, "total_events": 1000, "bad_events": 2},
            {"window_minutes": 30, "total_events": 5000, "bad_events": 6},
            {"window_minutes": 60, "total_events": 10000, "bad_events": 12},
            {"window_minutes": 120, "total_events": 20000, "bad_events": 80},
            {"window_minutes": 360, "total_events": 30000, "bad_events": 100},
            {"window_minutes": 1440, "total_events": 100000, "bad_events": 400},
            {"window_minutes": 4320, "total_events": 300000, "bad_events": 500}]
        # burn 4x on both: ticket-fast fires (>=3), page pairs absent.
        high = g.evaluate(doc([svc(windows=windows,
                                   release={"planned": True, "risk": "high"})]))
        self.assertIn("ticket-fast-burn", codes(high))
        self.assertIn("release-blocked", codes(high))
        low = g.evaluate(doc([svc(windows=windows,
                                  release={"planned": True, "risk": "low"})]))
        self.assertNotIn("release-blocked", codes(low))

    def test_zero_traffic_window_blind_pair(self):
        windows = [{"window_minutes": 60, "total_events": 10000,
                    "bad_events": 200},
                   {"window_minutes": 5, "total_events": 0, "bad_events": 0}]
        r = g.evaluate(doc([svc(windows=windows)]))
        self.assertIn("alert-pair-incomplete", codes(r))
        self.assertNotIn("page-fast-burn", codes(r))
        # A near-empty short window cannot clear a hot long window, and
        # the planned critical release is blocked on blind coverage.
        tiny = [{"window_minutes": 60, "total_events": 10000,
                 "bad_events": 200},
                {"window_minutes": 5, "total_events": 1, "bad_events": 0}]
        r2 = g.evaluate(doc([svc(windows=tiny)]))
        self.assertIn("alert-pair-incomplete", codes(r2))
        self.assertIn("release-blocked", codes(r2))

    def test_nested_window_inconsistency_rejected(self):
        with self.assertRaises(g.InputError):
            g.evaluate(doc([svc(windows=[
                {"window_minutes": 60, "total_events": 10000,
                 "bad_events": 200},
                {"window_minutes": 5, "total_events": 20000,
                 "bad_events": 0}])]))
        with self.assertRaises(g.InputError):
            g.evaluate(doc([svc(windows=[
                {"window_minutes": 60, "total_events": 10000,
                 "bad_events": 10},
                {"window_minutes": 5, "total_events": 1000,
                 "bad_events": 50}])]))


class ReleaseGate(unittest.TestCase):
    def freeze_svc(self, release):
        # Late in the window: 3650 of 4000 allowed bad consumed (91.25%),
        # remaining 8.75% in the freeze zone, burn 0.98x so no projected
        # exhaustion confounds the override decision.
        return svc(bad_events=3650, total_events=3_733_333, elapsed_days=28,
                   release=release)

    def test_valid_override_allows_freeze_release(self):
        release = {"planned": True, "risk": "medium", "freeze_override": {
            "approved_by": "sre-oncall",
            "reason": "security patch cannot wait for budget recovery",
            "expires_at": "2026-01-18T12:00:00Z"}}
        r = g.evaluate(doc([self.freeze_svc(release)]))
        self.assertEqual(r["services"][0]["release_decision"],
                         "allowed-with-override")
        self.assertIn("release-override-applied", codes(r))
        self.assertNotIn("release-blocked", codes(r))

    def test_override_never_waives_exhaustion(self):
        release = {"planned": True, "risk": "low", "freeze_override": {
            "approved_by": "sre-oncall",
            "reason": "security patch cannot wait for budget recovery",
            "expires_at": "2026-01-18T12:00:00Z"}}
        r = g.evaluate(doc([svc(bad_events=5000, windows=[], release=release)]))
        self.assertIn("release-blocked", codes(r))

    def test_override_never_waives_page_alert(self):
        release = {"planned": True, "risk": "low", "freeze_override": {
            "approved_by": "sre-oncall",
            "reason": "security patch cannot wait for budget recovery",
            "expires_at": "2026-01-18T12:00:00Z"}}
        windows = [{"window_minutes": 60, "total_events": 10000,
                    "bad_events": 200},
                   {"window_minutes": 5, "total_events": 1000,
                    "bad_events": 25}]
        r = g.evaluate(doc([svc(windows=windows, release=release)]))
        self.assertIn("release-blocked", codes(r))

    def test_expired_and_self_approved_overrides_invalid(self):
        for override in (
                {"approved_by": "sre-oncall",
                 "reason": "security patch cannot wait",
                 "expires_at": "2026-01-14T12:00:00Z"},
                {"approved_by": "Payments-Team",
                 "reason": "security patch cannot wait",
                 "expires_at": "2026-01-18T12:00:00Z"},
                {"approved_by": "sre-oncall", "reason": "urgent",
                 "expires_at": "2026-01-18T12:00:00Z"},
                {"approved_by": "sre-oncall",
                 "reason": "security patch cannot wait",
                 "expires_at": "2026-03-01T12:00:00Z"}):
            r = g.evaluate(doc([self.freeze_svc(
                {"planned": True, "risk": "low",
                 "freeze_override": override})]))
            self.assertIn("release-blocked", codes(r), override)

    def test_unused_override_warns(self):
        release = {"planned": True, "risk": "low", "freeze_override": {
            "approved_by": "sre-oncall",
            "reason": "security patch cannot wait for budget recovery",
            "expires_at": "2026-01-18T12:00:00Z"}}
        r = g.evaluate(doc([svc(release=release)]))
        self.assertIn("release-override-unused", codes(r))
        self.assertEqual(r["services"][0]["release_decision"], "allowed")

    def test_high_risk_blocked_in_warn_zone(self):
        late = {"bad_events": 3200, "total_events": 3_600_000,
                "elapsed_days": 27}
        r = g.evaluate(doc([svc(**late,
                                release={"planned": True, "risk": "high"})]))
        self.assertIn("release-blocked", codes(r))
        r2 = g.evaluate(doc([svc(**late,
                                 release={"planned": True, "risk": "medium"})]))
        self.assertNotIn("release-blocked", codes(r2))


class Exclusions(unittest.TestCase):
    def test_exclusion_within_cap_warns_and_uses_effective(self):
        r = g.evaluate(doc([svc(
            bad_events=1000, windows=[],
            exclusions={"excluded_bad_events": 100,
                        "reason": "third-party DNS outage window",
                        "approved_by": "sre-oncall"})]))
        s = r["services"][0]
        self.assertEqual(s["effective_bad_events"], 900)
        self.assertEqual(s["consumed_percent"], 22.5)
        self.assertIn("exclusion-applied", codes(r))

    def test_exclusion_over_cap_breaking(self):
        r = g.evaluate(doc([svc(
            bad_events=1000, windows=[],
            exclusions={"excluded_bad_events": 500,
                        "reason": "third-party DNS outage window",
                        "approved_by": "sre-oncall"})]))
        self.assertIn("exclusion-cap-exceeded", codes(r))

    def test_owner_cannot_approve_own_exclusions(self):
        with self.assertRaises(g.InputError):
            g.evaluate(doc([svc(
                bad_events=1000,
                exclusions={"excluded_bad_events": 10,
                            "reason": "third-party DNS outage window",
                            "approved_by": "payments-team"})]))


class Validation(unittest.TestCase):
    def assert_input_error(self, document):
        with self.assertRaises(g.InputError):
            g.evaluate(document)

    def test_unknown_and_missing_keys(self):
        d = doc()
        d["surprise"] = 1
        self.assert_input_error(d)
        s = svc()
        del s["owner"]
        self.assert_input_error(doc([s]))
        self.assert_input_error(doc([svc(unknown_field=1)]))

    def test_bad_counts_and_types(self):
        self.assert_input_error(doc([svc(bad_events=3_000_000)]))
        self.assert_input_error(doc([svc(total_events=True)]))
        self.assert_input_error(doc([svc(total_events=1.5)]))
        self.assert_input_error(doc([svc(slo_target_percent=100)]))
        self.assert_input_error(doc([svc(slo_target_percent=0)]))
        self.assert_input_error(doc([svc(elapsed_days=31)]))
        self.assert_input_error(doc([svc(tier="platinum")]))

    def test_duplicate_names_normalized(self):
        self.assert_input_error(doc([svc(), svc(name=" Checkout-API ")]))

    def test_email_owner_rejected(self):
        self.assert_input_error(doc([svc(owner="someone@example.com")]))

    def test_secret_like_key_rejected_anywhere(self):
        s = svc()
        s["release"] = {"planned": False, "api_key": "x"}
        self.assert_input_error(doc([s]))

    def test_window_inconsistency_and_duplicates(self):
        self.assert_input_error(doc([svc(windows=[
            {"window_minutes": 60, "total_events": 9_000_000,
             "bad_events": 0}])]))
        self.assert_input_error(doc([svc(windows=[
            {"window_minutes": 60, "total_events": 10, "bad_events": 0},
            {"window_minutes": 60, "total_events": 10, "bad_events": 0}])]))

    def test_future_data_and_naive_timestamps(self):
        self.assert_input_error(doc([svc(
            data_updated_at="2026-01-16T12:00:00Z")]))
        self.assert_input_error({"as_of": "2026-01-15T12:00:00",
                                 "services": [svc()]})

    def test_policy_validation(self):
        self.assert_input_error(doc(policy={"warn_remaining_percent": 5,
                                           "freeze_remaining_percent": 10}))
        self.assert_input_error(doc(policy={"page_burn_rate": 2,
                                           "slow_page_burn_rate": 6}))
        self.assert_input_error(doc(policy={"nope": 1}))

    def test_policy_weakening_warns(self):
        r = g.evaluate(doc(policy={"min_events_for_verdict": 10,
                                   "page_burn_rate": 30,
                                   "max_exclusion_percent_of_bad": 90}))
        weakened = [f for f in r["findings"] if f["code"] == "policy-weakened"]
        self.assertEqual(len(weakened), 3)

    def test_empty_services_and_override_without_release(self):
        self.assert_input_error(doc([]))
        self.assert_input_error(doc([svc(release={
            "planned": False,
            "freeze_override": {"approved_by": "sre-oncall",
                                "reason": "security patch cannot wait",
                                "expires_at": "2026-01-18T12:00:00Z"}})]))

    def test_load_document_rejects_dupes_and_nan(self):
        with self.assertRaises(g.InputError):
            g.load_document(b'{"as_of": "x", "as_of": "y"}')
        with self.assertRaises(g.InputError):
            g.load_document(b'{"x": NaN}')
        with self.assertRaises(g.InputError):
            g.load_document(b'not json')


class SimulateFingerprintCli(unittest.TestCase):
    def test_simulate_add_events(self):
        out = g.simulate(doc(), "checkout-api", 100000, 5000, 0, None)
        self.assertEqual(out["after"]["bad_events"], 5800)
        self.assertEqual(out["after_verdict"], "FAIL")

    def test_simulate_future_period(self):
        out = g.simulate(doc(), "checkout-api", 0, 0, 5, 0.5)
        self.assertEqual(out["simulated"]["future_total_events"], 666665)
        self.assertEqual(out["simulated"]["future_bad_events"], 3333)
        self.assertEqual(out["after_verdict"], "FAIL")

    def test_simulate_validation(self):
        with self.assertRaises(g.InputError):
            g.simulate(doc(), "checkout-api", 10, 11, 0, None)
        with self.assertRaises(g.InputError):
            g.simulate(doc(), "checkout-api", 0, 0, 99, 1.0)
        with self.assertRaises(g.InputError):
            g.simulate(doc(), "missing", 0, 0, 0, None)
        with self.assertRaises(g.InputError):
            g.simulate(doc(), "checkout-api", 0, 0, 1, None)

    def test_simulate_does_not_mutate_input(self):
        d = doc()
        snapshot = copy.deepcopy(d)
        g.simulate(d, "checkout-api", 1000, 10, 0, None)
        self.assertEqual(d, snapshot)

    def test_fingerprint_ignores_counts_catches_weakening(self):
        base = g.config_fingerprint(doc())
        moved = doc([svc(bad_events=1999, total_events=3_000_000)])
        self.assertEqual(base, g.config_fingerprint(moved))
        weakened = doc([svc(slo_target_percent=99.5)])
        self.assertNotEqual(base, g.config_fingerprint(weakened))
        policy = doc(policy={"freeze_remaining_percent": 0})
        self.assertNotEqual(base, g.config_fingerprint(policy))

    def run_cli(self, *args, stdin=None):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "sla_guard.py"), *args],
            capture_output=True, text=True, input=stdin)

    def test_cli_examples_exit_codes(self):
        ok = self.run_cli("check", "--now", "2026-01-15T12:00:00Z",
                          str(ROOT / "examples" / "slo-healthy.json"))
        self.assertEqual(ok.returncode, 0, ok.stderr)
        bad = self.run_cli("check", "--now", "2026-01-15T12:00:00Z",
                           str(ROOT / "examples" / "slo-at-risk.json"))
        self.assertEqual(bad.returncode, 3)
        self.assertIn("2 blocked", bad.stdout)

    def test_cli_json_report_explain_template(self):
        out = self.run_cli("check", "--json", "--now", "2026-01-15T12:00:00Z",
                           str(ROOT / "examples" / "slo-healthy.json"))
        parsed = json.loads(out.stdout)
        self.assertEqual(parsed["summary"]["services_checked"], 1)
        rep = self.run_cli("report", "--now", "2026-01-15T12:00:00Z",
                           str(ROOT / "examples" / "slo-at-risk.json"))
        self.assertEqual(rep.returncode, 3)
        self.assertIn("| payments-api |", rep.stdout)
        exp = self.run_cli("explain", "--now", "2026-01-15T12:00:00Z",
                           str(ROOT / "examples" / "slo-healthy.json"),
                           "checkout-api")
        self.assertEqual(exp.returncode, 0)
        self.assertIn("consumed 20.0%", exp.stdout)
        tmpl = self.run_cli("template")
        self.assertEqual(json.loads(tmpl.stdout)["services"][0]["name"],
                         "checkout-api")

    def test_cli_stdin_and_input_error_exit_1(self):
        ok = self.run_cli("check", "--now", "2026-01-15T12:00:00Z", "-",
                          stdin=json.dumps(doc()))
        self.assertEqual(ok.returncode, 0, ok.stderr)
        bad = self.run_cli("check", "-", stdin="{broken")
        self.assertEqual(bad.returncode, 1)
        missing = self.run_cli("check", str(ROOT / "nope.json"))
        self.assertEqual(missing.returncode, 1)


class ReviewRegressions(unittest.TestCase):
    def test_subthreshold_policy_weakening_all_reported(self):
        r = g.evaluate(doc(policy={
            "min_events_for_verdict": 100, "freeze_remaining_percent": 0.1,
            "warn_remaining_percent": 0.1, "max_exclusion_percent_of_bad": 50,
            "max_data_age_hours": 168, "confidence_z": 1.64,
            "min_window_events": 10}))
        weakened = [f for f in r["findings"] if f["code"] == "policy-weakened"]
        self.assertEqual(len(weakened), 7)
        self.assertEqual(r["summary"]["policy_warnings"], 7)

    def test_forecast_gaming_early_window_blocked(self):
        r = g.evaluate(doc([svc(elapsed_days=0.5, total_events=100000,
                                bad_events=500, windows=[],
                                forecast_events_per_day=10_000_000)]))
        self.assertIn("forecast-inflated", codes(r))
        self.assertIn("release-blocked", codes(r))
        # Derived forecast via understated elapsed: burn 5x projects
        # exhaustion inside the window, which blocks the release.
        s = svc(elapsed_days=0.1, total_events=100000, bad_events=500,
                windows=[])
        del s["forecast_events_per_day"]
        r2 = g.evaluate(doc([s]))
        self.assertIn("projected-exhaustion", codes(r2))
        self.assertIn("release-blocked", codes(r2))

    def test_elapsed_zero_with_events_rejected(self):
        with self.assertRaises(g.InputError):
            g.evaluate(doc([svc(elapsed_days=0)]))

    def test_override_exit_code_agrees_with_decision(self):
        release = {"planned": True, "risk": "medium", "freeze_override": {
            "approved_by": "sre-oncall",
            "reason": "security patch cannot wait for budget recovery",
            "expires_at": "2026-01-18T12:00:00Z"}}
        late = svc(bad_events=3650, total_events=3_733_333, elapsed_days=28,
                   release=release)
        r = g.evaluate(doc([late]))
        self.assertEqual(r["services"][0]["release_decision"],
                         "allowed-with-override")
        self.assertEqual(r["exit_code"], 2)  # warnings, not FAIL

    def test_exclusion_cap_and_projection_block_release(self):
        r = g.evaluate(doc([svc(
            bad_events=2000,
            exclusions={"excluded_bad_events": 1500,
                        "reason": "third-party DNS outage window",
                        "approved_by": "sre-oncall"})]))
        self.assertIn("exclusion-cap-exceeded", codes(r))
        self.assertIn("release-blocked", codes(r))
        self.assertEqual(r["summary"]["releases_allowed"], 0)

    def test_missing_freshness_blocks_planned_release(self):
        s = svc()
        del s["data_updated_at"]
        r = g.evaluate(doc([s]))
        self.assertIn("data-freshness-unknown", codes(r))
        self.assertIn("release-blocked", codes(r))

    def test_stale_export_replay_fails(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 19, tzinfo=timezone.utc)
        r = g.evaluate(doc(), now=now)
        self.assertIn("stale-export", codes(r))
        self.assertEqual(r["exit_code"], 3)
        fresh = g.evaluate(
            doc(), now=datetime(2026, 1, 15, 13, tzinfo=timezone.utc))
        self.assertNotIn("stale-export", codes(fresh))

    def test_zero_width_self_approval_rejected(self):
        with self.assertRaises(g.InputError):
            g.evaluate(doc([svc(
                bad_events=2000,
                exclusions={"excluded_bad_events": 400,
                            "reason": "third-party DNS outage window",
                            "approved_by": "payments-team\u200b"})]))
        with self.assertRaises(g.InputError):
            g.evaluate(doc([svc(owner="payments\u200b-team")]))

    def test_gibberish_reason_rejected(self):
        with self.assertRaises(g.InputError):
            g.evaluate(doc([svc(
                bad_events=2000,
                exclusions={"excluded_bad_events": 10,
                            "reason": "aaaaaaaaaa",
                            "approved_by": "sre-oncall"})]))

    def test_email_service_name_rejected_and_markdown_escaped(self):
        with self.assertRaises(g.InputError):
            g.evaluate(doc([svc(name="person@example.com")]))
        r = g.evaluate(doc([svc(name="<img src=x onerror=alert(1)>",
                                windows=[], release={"planned": False})]))
        report = g.render_markdown(r)
        self.assertNotIn("<img", report)
        self.assertIn("&lt;img", report)

    def test_simulate_unknown_forecast_refuses_future(self):
        s = svc(elapsed_days=0, total_events=0, bad_events=0, windows=[])
        del s["forecast_events_per_day"]
        with self.assertRaises(g.InputError):
            g.simulate(doc([s]), "checkout-api", 0, 0, 5, 100.0)

    def test_simulate_pinned_forecast_no_self_inflation(self):
        s = svc()
        del s["forecast_events_per_day"]  # derived 133333/day
        out = g.simulate(doc([s]), "checkout-api", 2_000_000, 6500, 0, None)
        # Forecast pinned: expected window traffic 4M + 2M added = 6M,
        # allowed 6000, bad 7300 -> exhausted, not 91% consumed.
        self.assertIn("budget-exhausted",
                      [f["code"] for f in out["after_findings"]])


class ReviewRound2Regressions(unittest.TestCase):
    def run_cli(self, *args, stdin=None):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "sla_guard.py"), *args],
            capture_output=True, text=True, input=stdin)

    def test_cli_usage_error_exits_1_not_2(self):
        self.assertEqual(self.run_cli("check", "--jsonn", "x.json").returncode, 1)
        self.assertEqual(self.run_cli("check").returncode, 1)
        self.assertEqual(self.run_cli("bogus").returncode, 1)

    def test_tiny_windows_are_implausible_not_coverage(self):
        windows = [{"window_minutes": m, "total_events": 100, "bad_events": 0}
                   for m in (5, 30, 60, 120, 360, 1440, 4320)]
        r = g.evaluate(doc([svc(windows=windows)]))
        self.assertIn("window-traffic-implausible", codes(r))
        self.assertIn("release-blocked", codes(r))
        self.assertEqual(r["verdict"], "FAIL")

    def test_good_events_nesting_rejected(self):
        windows = [{"window_minutes": m, "total_events": 2_000_000,
                    "bad_events": 0} for m in (60, 4320)]
        with self.assertRaises(g.InputError):
            g.evaluate(doc([svc(windows=windows)]))

    def test_understated_elapsed_caught_by_windows(self):
        s = svc(elapsed_days=0.1)
        del s["forecast_events_per_day"]
        r = g.evaluate(doc([s]))
        self.assertIn("window-traffic-implausible", codes(r))
        self.assertIn("release-blocked", codes(r))

    def test_double_freshness_window_closed(self):
        from datetime import datetime, timezone
        # as_of 23.9h before now, data 23.9h before as_of: 47.8h old data.
        d = doc([svc(data_updated_at="2026-01-13T12:06:00Z")])
        now = datetime(2026, 1, 16, 11, 54, tzinfo=timezone.utc)
        r = g.evaluate(d, now=now)
        self.assertIn("stale-data", codes(r))
        self.assertIn("release-blocked", codes(r))

    def test_stale_export_blocks_release_decision(self):
        from datetime import datetime, timezone
        r = g.evaluate(doc(), now=datetime(2026, 12, 19,
                                           tzinfo=timezone.utc))
        self.assertEqual(r["services"][0]["release_decision"], "blocked")
        self.assertEqual(r["summary"]["releases_allowed"], 0)
        self.assertEqual(r["services"][0]["verdict"], "FAIL")

    def test_lookalike_approvers_rejected(self):
        for approver in ("payments-team\ufe0f", "payments-team\u034f",
                         "p\u0430yments-team", "\uff50ayments-team"):
            with self.assertRaises(g.InputError, msg=approver):
                g.evaluate(doc([svc(
                    bad_events=2000,
                    exclusions={"excluded_bad_events": 100,
                                "reason": "third-party DNS outage window",
                                "approved_by": approver})]))

    def test_hot_incomplete_pair_blocks_internal_release(self):
        windows = [
            {"window_minutes": 60, "total_events": 10000, "bad_events": 200},
            {"window_minutes": 360, "total_events": 60000, "bad_events": 400},
            {"window_minutes": 4320, "total_events": 2000000,
             "bad_events": 800}]
        r = g.evaluate(doc([svc(tier="internal", windows=windows,
                                release={"planned": True, "risk": "low"})]))
        self.assertIn("alert-pair-incomplete", codes(r))
        self.assertIn("release-blocked", codes(r))

    def test_risk_null_and_nan_future_days(self):
        with self.assertRaises(g.InputError):
            g.evaluate(doc([svc(release={"planned": True, "risk": None})]))
        with self.assertRaises(g.InputError):
            g.simulate(doc(), "checkout-api", 0, 0, float("nan"), 1.0)

    def test_markdown_link_injection_escaped(self):
        r = g.evaluate(doc([svc(name="[click](https://example.com)",
                                windows=[], release={"planned": False})]))
        self.assertNotIn("[click](", g.render_markdown(r))


class ReviewRound3Regressions(unittest.TestCase):
    def test_hot_subminimum_window_blocks_internal_release(self):
        windows = [
            {"window_minutes": 5, "total_events": 99, "bad_events": 99},
            {"window_minutes": 4320, "total_events": 400000,
             "bad_events": 160}]
        r = g.evaluate(doc([svc(tier="internal", windows=windows,
                                release={"planned": True, "risk": "low"})]))
        self.assertIn("alert-pair-incomplete", codes(r))
        self.assertIn("release-blocked", codes(r))

    def test_tiny_hot_window_is_not_evidence(self):
        windows = [
            {"window_minutes": 5, "total_events": 1, "bad_events": 1},
            {"window_minutes": 60, "total_events": 5555, "bad_events": 3},
            {"window_minutes": 30, "total_events": 2777, "bad_events": 1},
            {"window_minutes": 360, "total_events": 33333, "bad_events": 13},
            {"window_minutes": 120, "total_events": 11111, "bad_events": 4},
            {"window_minutes": 1440, "total_events": 133333,
             "bad_events": 53},
            {"window_minutes": 4320, "total_events": 400000,
             "bad_events": 160}]
        r = g.evaluate(doc([svc(windows=windows)]))
        self.assertNotIn("alert-pair-incomplete", codes(r))

    def test_long_window_undercount_warns(self):
        # All windows at 11% of expected traffic: day-scale windows must
        # not pass clean.
        windows = []
        for m, total, bad in [(5, 51, 0), (30, 306, 0), (60, 611, 0),
                              (120, 1222, 0), (360, 3667, 1),
                              (1440, 14667, 6), (4320, 44000, 18)]:
            windows.append({"window_minutes": m, "total_events": total,
                            "bad_events": bad})
        r = g.evaluate(doc([svc(windows=windows)]))
        self.assertIn("window-traffic-implausible", codes(r))
        self.assertNotEqual(r["verdict"], "PASS")

    def test_markdown_formatting_escaped(self):
        r = g.evaluate(doc([svc(name="x` **FAIL** `y", windows=[],
                                release={"planned": False})]))
        report = g.render_markdown(r)
        self.assertNotIn("**FAIL**", report)

    def test_dash_underscore_approver_variants_rejected(self):
        for approver in ("payments_team", "payments\u2013team",
                         "p\u0251yments-team"):
            with self.assertRaises(g.InputError, msg=approver):
                g.evaluate(doc([svc(
                    bad_events=2000,
                    exclusions={"excluded_bad_events": 100,
                                "reason": "third-party DNS outage window",
                                "approved_by": approver})]))

    def test_min_window_events_raised_also_weakening(self):
        r = g.evaluate(doc(policy={"min_window_events": 1000000}))
        self.assertIn("policy-weakened", codes(r))

    def test_separator_variant_approver_rejected(self):
        for approver in ("payments team", "payments.team", "payments--team"):
            with self.assertRaises(g.InputError, msg=approver):
                g.evaluate(doc([svc(
                    bad_events=2000,
                    exclusions={"excluded_bad_events": 100,
                                "reason": "third-party DNS outage window",
                                "approved_by": approver})]))

    def test_simulate_rate_without_days_rejected(self):
        with self.assertRaises(g.InputError):
            g.simulate(doc(), "checkout-api", 0, 0, 0, 0.5)


if __name__ == "__main__":
    unittest.main()
