import copy
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import oncall_guard as guard  # noqa: E402


def fmt(dt):
    return dt.isoformat().replace("+00:00", "Z")


def healthy():
    base = datetime(2026, 1, 5, 8, 0, tzinfo=timezone.utc)
    members = [{"id": f"eng-{i + 1}", "timezone": "Europe/London",
                "skills": [{"name": "payments", "expires_on": "2027-01-01"}]}
               for i in range(7)]
    shifts = []
    for i in range(42):
        start = base + timedelta(hours=12 * i)
        end = start + timedelta(hours=12)
        shifts.append({"id": f"s{i:02d}p", "member_id": f"eng-{i % 7 + 1}",
                       "role": "primary", "start": fmt(start), "end": fmt(end),
                       "timezone": "Europe/London",
                       "required_skill": "payments"})
        shifts.append({"id": f"s{i:02d}s",
                       "member_id": f"eng-{(i + 3) % 7 + 1}",
                       "role": "secondary", "start": fmt(start),
                       "end": fmt(end), "timezone": "Europe/London"})
    return {"schema_version": 1,
            "service": {"id": "payments-api", "tier": "critical"},
            "generated_at": "2026-01-05T07:00:00Z",
            "as_of": "2026-01-06T08:00:00Z",
            "window_start": "2026-01-05T08:00:00Z",
            "window_end": "2026-01-26T08:00:00Z",
            "members": members, "shifts": shifts}


def evaluate(data):
    return guard.evaluate(guard.validate(copy.deepcopy(data)))


def rules(report, severity=None):
    return [f["rule"] for f in report["findings"]
            if severity is None or f["severity"] == severity]


class HealthyBaseline(unittest.TestCase):
    def test_healthy_passes_clean(self):
        report = evaluate(healthy())
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["findings"], [])

    def test_coverage_totals_have_denominators(self):
        totals = evaluate(healthy())["totals"]
        self.assertEqual(totals["primary_coverage_percent"], 100.0)
        self.assertEqual(totals["secondary_gap_minutes"], 0.0)
        self.assertEqual(totals["shifts"], 84)
        self.assertEqual(totals["eligible_members_at_as_of"], 7)

    def test_member_stats_present(self):
        stats = evaluate(healthy())["members"]["eng-1"]
        self.assertEqual(stats["primary_hours"], 72.0)
        self.assertEqual(stats["max_hours_7d"], 48.0)
        self.assertAlmostEqual(stats["load_ratio"], 0.98, places=2)

    def test_examples_on_disk(self):
        healthy_report = guard.evaluate(guard.validate(
            guard.load_json(str(ROOT / "examples" / "roster-healthy.json"))))
        self.assertEqual(healthy_report["verdict"], "PASS")
        bad = guard.evaluate(guard.validate(
            guard.load_json(str(ROOT / "examples" / "roster-unhealthy.json"))))
        self.assertEqual(bad["verdict"], "FAIL")
        for rule in ("primary-coverage-gap", "double-booked",
                     "unavailable-overlap", "missing-skill",
                     "excessive-shift-length", "small-roster"):
            self.assertIn(rule, rules(bad, "breaking"))


class CoverageAndOverlap(unittest.TestCase):
    def test_removed_primary_shift_is_a_gap(self):
        data = healthy()
        data["shifts"] = [s for s in data["shifts"] if s["id"] != "s10p"]
        report = evaluate(data)
        self.assertIn("primary-coverage-gap", rules(report, "breaking"))
        gap = next(f for f in report["findings"]
                   if f["rule"] == "primary-coverage-gap")
        self.assertEqual(gap["details"]["minutes"], 720.0)

    def test_removed_secondary_shift_is_a_gap_when_required(self):
        data = healthy()
        data["shifts"] = [s for s in data["shifts"] if s["id"] != "s10s"]
        self.assertIn("secondary-coverage-gap", rules(evaluate(data), "breaking"))

    def test_secondary_not_required_policy_warns_weakened(self):
        data = healthy()
        data["policy"] = {"require_secondary": False}
        data["shifts"] = [s for s in data["shifts"] if s["role"] == "primary"]
        report = evaluate(data)
        self.assertNotIn("secondary-coverage-gap", rules(report))
        self.assertIn("policy-weakened", rules(report, "warning"))

    def test_long_primary_overlap_breaks(self):
        data = healthy()
        extra = copy.deepcopy(data["shifts"][0])
        extra.update(id="extra-p", member_id="eng-5")
        data["shifts"].append(extra)
        self.assertIn("primary-overlap", rules(evaluate(data), "breaking"))

    def test_short_handoff_overlap_allowed(self):
        data = healthy()
        extra = copy.deepcopy(data["shifts"][0])
        extra.update(id="handoff", member_id="eng-5",
                     end="2026-01-05T08:30:00Z")
        data["shifts"].append(extra)
        self.assertNotIn("primary-overlap", rules(evaluate(data)))

    def test_double_booked_own_escalation(self):
        data = healthy()
        for s in data["shifts"]:
            if s["id"] == "s00s":
                s["member_id"] = "eng-1"
        self.assertIn("double-booked", rules(evaluate(data), "breaking"))

    def test_duplicate_exact_shift(self):
        data = healthy()
        dup = copy.deepcopy(data["shifts"][0])
        dup["id"] = "dup"
        data["shifts"].append(dup)
        self.assertIn("duplicate-shift", rules(evaluate(data), "breaking"))


class Fatigue(unittest.TestCase):
    def test_rest_below_floor_not_waivable(self):
        data = healthy()
        # eng-2 already has s01p right after s00p; give them s00p too.
        for s in data["shifts"]:
            if s["id"] == "s00p":
                s["member_id"] = "eng-2"
        data["waivers"] = [{
            "id": "w1", "rule": "rest-below-absolute-floor",
            "member_id": "eng-2", "approver_id": "eng-3",
            "reason": "cover", "expires_at": "2026-01-20T00:00:00Z"}]
        report = evaluate(data)
        self.assertIn("rest-below-absolute-floor", rules(report, "breaking"))
        self.assertIn("invalid-waiver", rules(report, "warning"))

    def test_insufficient_rest_and_waiver(self):
        data = healthy()
        # Move eng-1's secondary s04s? eng-1 secondary blocks: i+3=1 mod7.
        # Instead craft: shift s07p (eng-1) start 4h earlier is outside
        # pattern; simpler: add a short shift 9h after s00p ends.
        data["shifts"].append({
            "id": "extra", "member_id": "eng-1", "role": "secondary",
            "start": "2026-01-06T05:00:00Z", "end": "2026-01-06T06:00:00Z",
            "timezone": "Europe/London"})
        report = evaluate(data)
        self.assertIn("insufficient-rest", rules(report, "breaking"))
        data["waivers"] = [{
            "id": "w1", "rule": "insufficient-rest", "member_id": "eng-1",
            "approver_id": "eng-3", "reason": "incident cover",
            "expires_at": "2026-01-20T00:00:00Z"}]
        waived = evaluate(data)
        self.assertNotIn("insufficient-rest", rules(waived, "breaking"))
        item = next(f for f in waived["findings"]
                    if f["rule"] == "insufficient-rest")
        self.assertEqual(item["waived_by"], "w1")

    def test_self_approved_waiver_does_not_waive(self):
        data = healthy()
        data["shifts"].append({
            "id": "extra", "member_id": "eng-1", "role": "secondary",
            "start": "2026-01-06T05:00:00Z", "end": "2026-01-06T06:00:00Z",
            "timezone": "Europe/London"})
        data["waivers"] = [{
            "id": "w1", "rule": "insufficient-rest", "member_id": "eng-1",
            "approver_id": "eng-1", "reason": "self",
            "expires_at": "2026-01-20T00:00:00Z"}]
        report = evaluate(data)
        self.assertIn("insufficient-rest", rules(report, "breaking"))
        self.assertIn("invalid-waiver", rules(report, "warning"))

    def test_expired_and_unused_waivers_warn(self):
        data = healthy()
        data["waivers"] = [
            {"id": "w-old", "rule": "insufficient-rest",
             "member_id": "eng-1", "approver_id": "eng-3",
             "reason": "old", "expires_at": "2026-01-06T00:00:00Z"},
            {"id": "w-unused", "rule": "nights-28d", "member_id": "eng-1",
             "approver_id": "eng-3", "reason": "maybe",
             "expires_at": "2026-01-20T00:00:00Z"}]
        report = evaluate(data)
        self.assertIn("invalid-waiver", rules(report, "warning"))
        self.assertIn("unused-waiver", rules(report, "warning"))

    def test_excessive_shift_length(self):
        data = healthy()
        for s in data["shifts"]:
            if s["id"] == "s00p":
                s["end"] = "2026-01-07T08:00:00Z"
        self.assertIn("excessive-shift-length",
                      rules(evaluate(data), "breaking"))

    def test_rolling_hours_cap_scales_with_fte(self):
        data = healthy()
        data["members"][0]["fte"] = 0.5
        report = evaluate(data)
        self.assertIn("rolling-hours-7d", rules(report, "breaking"))
        self.assertEqual(report["members"]["eng-1"]["cap_hours_7d"], 30.0)

    def test_personal_cap_stricter_applies(self):
        data = healthy()
        data["members"][0]["personal_max_hours_7d"] = 40
        self.assertIn("rolling-hours-7d", rules(evaluate(data), "breaking"))

    def test_personal_cap_looser_rejected(self):
        data = healthy()
        data["members"][0]["personal_max_hours_7d"] = 61
        with self.assertRaises(guard.InputError):
            guard.validate(data)

    def test_nights_cap(self):
        data = healthy()
        data["policy"] = {"max_nights_28d": 4}
        self.assertIn("nights-28d", rules(evaluate(data), "breaking"))

    def test_consecutive_days(self):
        data = healthy()
        data["policy"] = {"max_consecutive_days": 4,
                          "warn_consecutive_days": 4}
        self.assertIn("consecutive-days", rules(evaluate(data), "breaking"))


class EligibilitySkillsPto(unittest.TestCase):
    def test_pto_overlap_breaks(self):
        data = healthy()
        data["members"][0]["unavailable"] = [{
            "start": "2026-01-05T00:00:00Z", "end": "2026-01-06T00:00:00Z",
            "reason_code": "pto"}]
        self.assertIn("unavailable-overlap", rules(evaluate(data), "breaking"))

    def test_missing_skill_breaks(self):
        data = healthy()
        data["members"][0]["skills"] = []
        self.assertIn("missing-skill", rules(evaluate(data), "breaking"))

    def test_expired_skill_breaks(self):
        data = healthy()
        data["members"][0]["skills"] = [
            {"name": "payments", "expires_on": "2026-01-01"}]
        self.assertIn("skill-expired", rules(evaluate(data), "breaking"))

    def test_ineligible_period_shift_breaks(self):
        data = healthy()
        data["members"][0]["eligible_from"] = "2026-01-20T00:00:00Z"
        self.assertIn("ineligible-shift", rules(evaluate(data), "breaking"))


class Fairness(unittest.TestCase):
    def test_overload_breaks_and_suggests_rebalance(self):
        data = healthy()
        # Give eng-1 every primary shift of eng-2 as well (rest rules may
        # also fire; fairness is what we assert).
        for s in data["shifts"]:
            if s["member_id"] == "eng-2" and s["role"] == "primary":
                s["member_id"] = "eng-1"
        report = evaluate(data)
        self.assertIn("fairness-overload", rules(report, "breaking"))
        self.assertTrue(report["rebalance_suggestions"])
        self.assertEqual(report["rebalance_suggestions"][0]["from_member"],
                         "eng-1")

    def test_zero_shift_member_underuse(self):
        data = healthy()
        data["members"].append({"id": "eng-8"})
        report = evaluate(data)
        under = [f for f in report["findings"]
                 if f["rule"] == "fairness-underuse"
                 and f.get("member_id") == "eng-8"]
        self.assertTrue(under)

    def test_part_timer_expected_share_halved(self):
        data = healthy()
        data["members"][0]["fte"] = 0.5
        stats = evaluate(data)["members"]
        self.assertLess(stats["eng-1"]["expected_load"],
                        stats["eng-2"]["expected_load"])

    def test_gini_math(self):
        self.assertEqual(guard.gini([10, 10, 10]), 0.0)
        self.assertAlmostEqual(guard.gini([0, 0, 30]), 2 / 3, places=6)
        self.assertEqual(guard.gini([5]), 0.0)


class RosterLevel(unittest.TestCase):
    def test_stale_roster_breaks_for_critical(self):
        data = healthy()
        data["generated_at"] = "2025-12-01T08:00:00Z"
        self.assertIn("roster-stale", rules(evaluate(data), "breaking"))

    def test_stale_roster_warns_for_internal(self):
        data = healthy()
        data["service"]["tier"] = "internal"
        data["generated_at"] = "2025-12-01T08:00:00Z"
        report = evaluate(data)
        self.assertIn("roster-stale", rules(report, "warning"))
        self.assertNotIn("roster-stale", rules(report, "breaking"))

    def test_short_horizon(self):
        data = healthy()
        data["as_of"] = "2026-01-25T08:00:00Z"
        self.assertIn("horizon-short", rules(evaluate(data), "breaking"))

    def test_policy_weakening_visible(self):
        data = healthy()
        data["policy"] = {"min_rest_hours": 9}
        report = evaluate(data)
        weakened = [f for f in report["findings"]
                    if f["rule"] == "policy-weakened"]
        self.assertTrue(any(f["details"]["key"] == "min_rest_hours"
                            for f in weakened))


class InputValidation(unittest.TestCase):
    def assert_input_error(self, mutate):
        data = healthy()
        mutate(data)
        with self.assertRaises(guard.InputError):
            guard.validate(data)

    def test_unknown_top_key(self):
        self.assert_input_error(lambda d: d.update(extra=1))

    def test_unknown_member_key(self):
        self.assert_input_error(lambda d: d["members"][0].update(nickname="x"))

    def test_secret_like_key_rejected(self):
        self.assert_input_error(lambda d: d["members"][0].update(api_token="x"))

    def test_email_member_id_rejected(self):
        self.assert_input_error(
            lambda d: d["members"][0].update(id="a@example.com"))

    def test_naive_datetime_rejected(self):
        self.assert_input_error(
            lambda d: d.update(as_of="2026-01-06T08:00:00"))

    def test_unknown_timezone_rejected(self):
        self.assert_input_error(
            lambda d: d["shifts"][0].update(timezone="Mars/Olympus"))

    def test_shift_outside_window_rejected(self):
        self.assert_input_error(
            lambda d: d["shifts"][0].update(start="2026-01-04T08:00:00Z"))

    def test_unknown_member_in_shift_rejected(self):
        self.assert_input_error(
            lambda d: d["shifts"][0].update(member_id="ghost"))

    def test_duplicate_member_rejected(self):
        self.assert_input_error(
            lambda d: d["members"].append({"id": "eng-1"}))

    def test_bool_is_not_a_number(self):
        self.assert_input_error(lambda d: d["members"][0].update(fte=True))

    def test_fte_out_of_range(self):
        self.assert_input_error(lambda d: d["members"][0].update(fte=1.5))

    def test_inconsistent_policy_rejected(self):
        self.assert_input_error(
            lambda d: d.update(policy={"min_rest_hours": 4}))

    def test_as_of_outside_window_rejected(self):
        self.assert_input_error(
            lambda d: d.update(as_of="2026-02-01T08:00:00Z"))

    def test_generated_after_as_of_rejected(self):
        self.assert_input_error(
            lambda d: d.update(generated_at="2026-01-07T08:00:00Z"))

    def test_bad_reason_code_rejected(self):
        self.assert_input_error(lambda d: d["members"][0].update(unavailable=[{
            "start": "2026-01-05T00:00:00Z", "end": "2026-01-06T00:00:00Z",
            "reason_code": "dentist appointment details"}]))


class MathUnits(unittest.TestCase):
    def test_rolling_max_hours_exact(self):
        base = datetime(2026, 1, 5, tzinfo=timezone.utc)
        intervals = [(base, base + timedelta(hours=10)),
                     (base + timedelta(days=6), base + timedelta(days=6, hours=10)),
                     (base + timedelta(days=8), base + timedelta(days=8, hours=10))]
        best, _ = guard.rolling_max_hours(intervals, timedelta(days=7))
        self.assertEqual(best, 20.0)

    def test_longest_date_run(self):
        from datetime import date
        dates = {date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 4)}
        self.assertEqual(guard.longest_date_run(dates)[0], 2)

    def test_night_and_weekend_classification(self):
        # Saturday 2026-01-10 20:00Z to Sunday 08:00Z in London (GMT).
        shift = {"start": datetime(2026, 1, 10, 20, tzinfo=timezone.utc),
                 "end": datetime(2026, 1, 11, 8, tzinfo=timezone.utc),
                 "tz": guard.ZoneInfo("Europe/London")}
        night, weekend, dates, night_dates = guard.local_classified_hours(shift)
        self.assertEqual(night, 6.0)
        self.assertEqual(weekend, 12.0)
        self.assertEqual(len(dates), 2)

    def test_dst_spring_forward_night_hours(self):
        # America/New_York springs forward 2026-03-08 02:00 -> 03:00.
        # 05:00Z = 00:00 EST, 11:00Z = 07:00 EDT: night [00,06) local
        # covers 05:00Z..10:00Z = 5 real hours.
        shift = {"start": datetime(2026, 3, 8, 5, tzinfo=timezone.utc),
                 "end": datetime(2026, 3, 8, 11, tzinfo=timezone.utc),
                 "tz": guard.ZoneInfo("America/New_York")}
        night, _, _, _ = guard.local_classified_hours(shift)
        self.assertEqual(night, 5.0)

    def test_fingerprint_stable_and_sensitive(self):
        first = guard.fingerprint(guard.validate(healthy()))
        second = guard.fingerprint(guard.validate(healthy()))
        self.assertEqual(first, second)
        changed = healthy()
        changed["policy"] = {"min_rest_hours": 12}
        self.assertNotEqual(
            first, guard.fingerprint(guard.validate(changed)))


class Cli(unittest.TestCase):
    def run_cli(self, *args, data=None):
        if data is not None:
            handle = tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False)
            json.dump(data, handle)
            handle.close()
            args = tuple(handle.name if a == "{file}" else a for a in args)
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "oncall_guard.py"), *args],
            capture_output=True, text=True)

    def test_check_exit_codes(self):
        self.assertEqual(self.run_cli("check", "{file}", data=healthy()).returncode, 0)
        bad = healthy()
        bad["shifts"] = bad["shifts"][:-1]
        self.assertEqual(self.run_cli("check", "{file}", data=bad).returncode, 3)
        warn = healthy()
        warn["policy"] = {"min_rest_hours": 9}
        self.assertEqual(self.run_cli("check", "{file}", data=warn).returncode, 2)

    def test_check_json_output(self):
        result = self.run_cli("check", "{file}", "--json", data=healthy())
        self.assertEqual(json.loads(result.stdout)["verdict"], "PASS")

    def test_input_error_exit_1(self):
        result = self.run_cli("check", "{file}", data={"nope": 1})
        self.assertEqual(result.returncode, 1)
        self.assertIn("INPUT ERROR", result.stderr)

    def test_duplicate_json_keys_rejected(self):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        handle.write('{"a": 1, "a": 2}')
        handle.close()
        result = self.run_cli("check", handle.name)
        self.assertEqual(result.returncode, 1)
        self.assertIn("duplicate", result.stderr)

    def test_simulate_introduces_breaking(self):
        result = self.run_cli("simulate", "{file}", "--shift-id", "s00p",
                              "--to-member", "eng-2", data=healthy())
        self.assertEqual(result.returncode, 3)
        self.assertIn("INTRODUCED", result.stdout)

    def test_simulate_unknown_shift_input_error(self):
        result = self.run_cli("simulate", "{file}", "--shift-id", "nope",
                              "--to-member", "eng-2", data=healthy())
        self.assertEqual(result.returncode, 1)

    def test_defaults_command(self):
        result = self.run_cli("defaults")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["min_rest_hours"], 11.0)

    def test_fingerprint_command(self):
        result = self.run_cli("fingerprint", "{file}", data=healthy())
        self.assertEqual(len(result.stdout.strip()), 64)


class ReviewRegressions(unittest.TestCase):
    """Regressions for the independent-review defects (round 1)."""

    def test_personal_cap_cannot_loosen_fte_scaled_cap(self):
        data = healthy()
        data["members"][0]["fte"] = 0.5
        data["members"][0]["personal_max_hours_7d"] = 60
        report = evaluate(data)
        self.assertEqual(report["members"]["eng-1"]["cap_hours_7d"], 30.0)
        self.assertIn("rolling-hours-7d", rules(report, "breaking"))

    def test_personal_night_cap_cannot_loosen_fte_scaled_cap(self):
        data = healthy()
        data["members"][0]["fte"] = 0.25
        data["members"][0]["personal_max_nights_28d"] = 8
        report = evaluate(data)
        self.assertEqual(report["members"]["eng-1"]["cap_nights_28d"], 2)
        self.assertIn("nights-28d", rules(report, "breaking"))

    def _two_rest_violations(self):
        data = healthy()
        for start, end, sid in (("2026-01-06T05:00:00Z", "2026-01-06T06:00:00Z", "x1"),
                                ("2026-01-23T17:00:00Z", "2026-01-23T18:00:00Z", "x2")):
            data["shifts"].append({
                "id": sid, "member_id": "eng-1", "role": "secondary",
                "start": start, "end": end, "timezone": "Europe/London"})
        return data

    def test_one_waiver_covers_one_finding_by_default(self):
        data = self._two_rest_violations()
        data["waivers"] = [{
            "id": "w1", "rule": "insufficient-rest", "member_id": "eng-1",
            "approver_id": "eng-3", "reason": "cover",
            "expires_at": "2026-02-01T00:00:00Z"}]
        report = evaluate(data)
        remaining = [f for f in report["findings"]
                     if f["rule"] == "insufficient-rest"
                     and f["severity"] == "breaking"]
        self.assertEqual(len(remaining), 1)

    def test_waiver_does_not_cover_finding_after_its_expiry(self):
        data = self._two_rest_violations()
        data["waivers"] = [{
            "id": "w1", "rule": "insufficient-rest", "member_id": "eng-1",
            "approver_id": "eng-3", "reason": "cover", "max_findings": 5,
            "expires_at": "2026-01-20T00:00:00Z"}]
        report = evaluate(data)
        remaining = [f for f in report["findings"]
                     if f["rule"] == "insufficient-rest"
                     and f["severity"] == "breaking"]
        self.assertEqual(len(remaining), 1)
        self.assertIn("x2", remaining[0]["shift_ids"])

    def test_waiver_unknown_approver_rejected(self):
        data = self._two_rest_violations()
        data["waivers"] = [{
            "id": "w1", "rule": "insufficient-rest", "member_id": "eng-1",
            "approver_id": "not-a-member", "reason": "alias",
            "expires_at": "2026-02-01T00:00:00Z"}]
        report = evaluate(data)
        self.assertIn("insufficient-rest", rules(report, "breaking"))
        self.assertIn("invalid-waiver", rules(report, "warning"))

    def test_declared_approver_may_waive(self):
        data = self._two_rest_violations()
        data["approvers"] = [{"id": "eng-manager"}]
        data["waivers"] = [{
            "id": "w1", "rule": "insufficient-rest", "member_id": "eng-1",
            "approver_id": "eng-manager", "reason": "cover",
            "shift_ids": ["x1", "s00p"],
            "expires_at": "2026-02-01T00:00:00Z"}]
        report = evaluate(data)
        waived = [f for f in report["findings"] if f.get("waived_by") == "w1"]
        self.assertEqual(len(waived), 1)

    def test_reciprocal_waivers_do_not_apply(self):
        data = self._two_rest_violations()
        data["shifts"].append({
            "id": "y1", "member_id": "eng-3", "role": "secondary",
            "start": "2026-01-07T05:00:00Z", "end": "2026-01-07T06:00:00Z",
            "timezone": "Europe/London"})
        data["waivers"] = [
            {"id": "w1", "rule": "insufficient-rest", "member_id": "eng-1",
             "approver_id": "eng-3", "reason": "a",
             "expires_at": "2026-02-01T00:00:00Z"},
            {"id": "w2", "rule": "insufficient-rest", "member_id": "eng-3",
             "approver_id": "eng-1", "reason": "b",
             "expires_at": "2026-02-01T00:00:00Z"}]
        report = evaluate(data)
        self.assertFalse([f for f in report["findings"] if f.get("waived_by")])
        self.assertIn("invalid-waiver", rules(report, "warning"))

    def test_overlap_waiver_global_matches(self):
        data = healthy()
        extra = copy.deepcopy(data["shifts"][0])
        extra.update(id="extra-p", member_id="eng-5")
        data["shifts"].append(extra)
        data["waivers"] = [{
            "id": "w1", "rule": "primary-overlap",
            "approver_id": "eng-3", "reason": "training shadow",
            "expires_at": "2026-01-20T00:00:00Z"}]
        report = evaluate(data)
        self.assertNotIn("primary-overlap", rules(report, "breaking"))

    def test_member_timezone_locks_shift_classification(self):
        data = healthy()
        data["members"][0]["timezone"] = "Europe/London"
        for s in data["shifts"]:
            if s["member_id"] == "eng-1":
                s["timezone"] = "Pacific/Auckland"
        self.assertIn("timezone-mismatch", rules(evaluate(data), "breaking"))

    def test_undeclared_member_timezone_warns(self):
        data = healthy()
        del data["members"][0]["timezone"]
        self.assertIn("member-timezone-undeclared",
                      rules(evaluate(data), "warning"))

    def test_chained_overlaps_merge_into_one_window(self):
        data = healthy()
        # Four back-to-back 60-minute overlaps on top of s00p (eng-1).
        for i, member in enumerate(("eng-3", "eng-4", "eng-5", "eng-6")):
            start = datetime(2026, 1, 5, 8, tzinfo=timezone.utc) + timedelta(hours=i)
            data["shifts"].append({
                "id": f"chain{i}", "member_id": member, "role": "primary",
                "start": fmt(start), "end": fmt(start + timedelta(hours=1)),
                "timezone": "Europe/London"})
        self.assertIn("primary-overlap", rules(evaluate(data), "breaking"))

    def test_double_booking_against_long_shift_all_reported(self):
        data = healthy()
        data["shifts"] = [s for s in data["shifts"]
                          if s["member_id"] != "eng-1"]
        data["shifts"] += [
            {"id": "long", "member_id": "eng-1", "role": "primary",
             "start": "2026-01-05T08:00:00Z", "end": "2026-01-06T20:00:00Z",
             "timezone": "Europe/London"},
            {"id": "in1", "member_id": "eng-1", "role": "secondary",
             "start": "2026-01-05T10:00:00Z", "end": "2026-01-05T11:00:00Z",
             "timezone": "Europe/London"},
            {"id": "in2", "member_id": "eng-1", "role": "secondary",
             "start": "2026-01-06T10:00:00Z", "end": "2026-01-06T11:00:00Z",
             "timezone": "Europe/London"}]
        doubles = [f for f in evaluate(data)["findings"]
                   if f["rule"] == "double-booked"]
        self.assertEqual(len(doubles), 2)

    def test_fingerprint_covers_as_of_and_waiver_reason(self):
        base = guard.fingerprint(guard.validate(healthy()))
        changed = healthy()
        changed["as_of"] = "2026-01-07T08:00:00Z"
        self.assertNotEqual(base, guard.fingerprint(guard.validate(changed)))
        with_waiver = healthy()
        with_waiver["waivers"] = [{
            "id": "w1", "rule": "nights-28d", "member_id": "eng-1",
            "approver_id": "eng-3", "reason": "one",
            "expires_at": "2026-01-20T00:00:00Z"}]
        other_reason = copy.deepcopy(with_waiver)
        other_reason["waivers"][0]["reason"] = "two"
        self.assertNotEqual(
            guard.fingerprint(guard.validate(with_waiver)),
            guard.fingerprint(guard.validate(other_reason)))

    def test_fingerprint_ignores_unavailable_order(self):
        blocks = [
            {"start": "2026-01-12T00:00:00Z", "end": "2026-01-13T00:00:00Z",
             "reason_code": "pto"},
            {"start": "2026-01-20T00:00:00Z", "end": "2026-01-21T00:00:00Z",
             "reason_code": "training"}]
        first = healthy()
        first["members"][0]["unavailable"] = blocks
        second = healthy()
        second["members"][0]["unavailable"] = list(reversed(blocks))
        self.assertEqual(guard.fingerprint(guard.validate(first)),
                         guard.fingerprint(guard.validate(second)))

    def test_weakening_absolute_floor_is_breaking(self):
        data = healthy()
        data["policy"] = {"absolute_rest_floor_hours": 2,
                          "min_rest_hours": 2, "preferred_rest_hours": 2}
        report = evaluate(data)
        weakened = [f for f in report["findings"]
                    if f["rule"] == "policy-weakened"
                    and f["severity"] == "breaking"]
        self.assertTrue(weakened)

    def test_rolling_hours_matches_brute_force(self):
        import random
        rng = random.Random(42)
        base = datetime(2026, 1, 5, tzinfo=timezone.utc)
        for _ in range(60):
            intervals = []
            for _ in range(rng.randint(1, 14)):
                start = base + timedelta(hours=rng.randint(0, 400))
                intervals.append((start, start + timedelta(
                    hours=rng.randint(1, 30))))
            window = timedelta(days=7)
            best, _ = guard.rolling_max_hours(intervals, window)
            brute = 0.0
            for cand in [s for s, _ in intervals] + [e - window for _, e in intervals]:
                total = sum(max(0.0, (min(e, cand + window)
                                      - max(s, cand)).total_seconds())
                            for s, e in intervals) / 3600
                brute = max(brute, total)
            self.assertAlmostEqual(best, brute, places=6)

    def test_schema_version_float_rejected(self):
        data = healthy()
        data["schema_version"] = 1.0
        with self.assertRaises(guard.InputError):
            guard.validate(data)

    def test_skill_expiry_basic_date_format_rejected(self):
        data = healthy()
        data["members"][0]["skills"] = [
            {"name": "payments", "expires_on": "20270101"}]
        with self.assertRaises(guard.InputError):
            guard.validate(data)


class ReviewRegressionsRound2(unittest.TestCase):
    def test_global_waiver_reciprocity_blocked(self):
        # eng-2 waives eng-1's rest; eng-1 approves a GLOBAL fairness
        # waiver benefiting eng-2. Both must be blocked.
        data = healthy()
        data["shifts"].append({
            "id": "x1", "member_id": "eng-1", "role": "secondary",
            "start": "2026-01-06T05:00:00Z", "end": "2026-01-06T06:00:00Z",
            "timezone": "Europe/London"})
        # Overload eng-2 with eng-3's primary shifts.
        for s in data["shifts"]:
            if s["member_id"] == "eng-3" and s["role"] == "primary":
                s["member_id"] = "eng-2"
        data["waivers"] = [
            {"id": "w1", "rule": "insufficient-rest", "member_id": "eng-1",
             "approver_id": "eng-2", "reason": "a",
             "expires_at": "2026-02-01T00:00:00Z"},
            {"id": "w2", "rule": "fairness-overload",
             "approver_id": "eng-1", "reason": "b",
             "expires_at": "2026-02-01T00:00:00Z"}]
        report = evaluate(data)
        self.assertFalse([f for f in report["findings"]
                          if f.get("waived_by") in ("w1", "w2")])

    def test_overlap_waiver_by_participant_blocked(self):
        data = healthy()
        extra = copy.deepcopy(data["shifts"][0])
        extra.update(id="extra-p", member_id="eng-5")
        data["shifts"].append(extra)
        data["waivers"] = [{
            "id": "w1", "rule": "primary-overlap", "approver_id": "eng-1",
            "reason": "mine", "expires_at": "2026-01-20T00:00:00Z"}]
        self.assertIn("primary-overlap", rules(evaluate(data), "breaking"))

    def test_approval_ring_of_three_blocked(self):
        data = healthy()
        # Each extra shift starts 9h after that member's primary block
        # ends: a real insufficient-rest finding for eng-1/2/3.
        for member, sid, start, end in (
                ("eng-1", "x1", "2026-01-06T05:00:00Z", "2026-01-06T06:00:00Z"),
                ("eng-2", "x2", "2026-01-06T17:00:00Z", "2026-01-06T18:00:00Z"),
                ("eng-3", "x3", "2026-01-07T05:00:00Z", "2026-01-07T06:00:00Z")):
            data["shifts"].append({
                "id": sid, "member_id": member, "role": "secondary",
                "start": start, "end": end, "timezone": "Europe/London"})
        data["waivers"] = [
            {"id": "w1", "rule": "insufficient-rest", "member_id": "eng-1",
             "approver_id": "eng-2", "reason": "a",
             "expires_at": "2026-02-01T00:00:00Z"},
            {"id": "w2", "rule": "insufficient-rest", "member_id": "eng-2",
             "approver_id": "eng-3", "reason": "b",
             "expires_at": "2026-02-01T00:00:00Z"},
            {"id": "w3", "rule": "insufficient-rest", "member_id": "eng-3",
             "approver_id": "eng-1", "reason": "c",
             "expires_at": "2026-02-01T00:00:00Z"}]
        report = evaluate(data)
        waived = [f for f in report["findings"] if f.get("waived_by")]
        self.assertEqual(waived, [])

    def test_specific_waiver_preferred_over_global(self):
        data = healthy()
        # Overload eng-1 and eng-2 by giving them eng-3/eng-4 primaries.
        for s in data["shifts"]:
            if s["role"] == "primary" and s["member_id"] == "eng-3":
                s["member_id"] = "eng-1"
            if s["role"] == "primary" and s["member_id"] == "eng-4":
                s["member_id"] = "eng-2"
        data["waivers"] = [
            {"id": "w-global", "rule": "fairness-overload",
             "approver_id": "eng-5", "reason": "g",
             "expires_at": "2026-02-01T00:00:00Z"},
            {"id": "w-eng2", "rule": "fairness-overload",
             "member_id": "eng-2", "approver_id": "eng-6", "reason": "s",
             "expires_at": "2026-02-01T00:00:00Z"}]
        report = evaluate(data)
        waived_members = {f["member_id"] for f in report["findings"]
                          if f.get("waived_by")}
        self.assertEqual(waived_members, {"eng-1", "eng-2"})

    def test_unavailable_blocks_one_finding_per_shift(self):
        data = healthy()
        data["members"][0]["unavailable"] = [
            {"start": "2026-01-05T00:00:00Z", "end": "2026-01-06T00:00:00Z",
             "reason_code": "pto"} for _ in range(50)]
        report = evaluate(data)
        hits = [f for f in report["findings"]
                if f["rule"] == "unavailable-overlap"]
        self.assertEqual(len(hits), 1)

    def test_waiver_rule_log_injection_rejected(self):
        data = healthy()
        data["waivers"] = [{
            "id": "w1", "rule": "x\nBREAKING fake: pwned",
            "approver_id": "eng-3", "reason": "r",
            "expires_at": "2026-02-01T00:00:00Z"}]
        with self.assertRaises(guard.InputError):
            guard.validate(data)

    def test_extreme_year_rejected_cleanly(self):
        data = healthy()
        data["as_of"] = "0001-01-06T08:00:00Z"
        with self.assertRaises(guard.InputError):
            guard.validate(data)

    def test_basic_datetime_format_rejected(self):
        data = healthy()
        data["as_of"] = "20260106T080000+00:00"
        with self.assertRaises(guard.InputError):
            guard.validate(data)

    def test_shift_ids_intersection_matches(self):
        data = healthy()
        data["shifts"].append({
            "id": "x1", "member_id": "eng-1", "role": "secondary",
            "start": "2026-01-06T05:00:00Z", "end": "2026-01-06T06:00:00Z",
            "timezone": "Europe/London"})
        data["waivers"] = [{
            "id": "w1", "rule": "insufficient-rest", "member_id": "eng-1",
            "approver_id": "eng-3", "reason": "cover", "shift_ids": ["x1"],
            "expires_at": "2026-02-01T00:00:00Z"}]
        report = evaluate(data)
        self.assertNotIn("insufficient-rest", rules(report, "breaking"))


class ReviewRegressionsRound3(unittest.TestCase):
    def test_member_scoped_overlap_waiver_matches(self):
        data = healthy()
        extra = copy.deepcopy(data["shifts"][0])
        extra.update(id="extra-p", member_id="eng-5")
        data["shifts"].append(extra)
        data["waivers"] = [{
            "id": "w1", "rule": "primary-overlap", "member_id": "eng-1",
            "approver_id": "eng-3", "reason": "shadow",
            "expires_at": "2026-01-20T00:00:00Z"}]
        self.assertNotIn("primary-overlap", rules(evaluate(data), "breaking"))

    def test_expired_waiver_creates_no_phantom_cycle(self):
        data = healthy()
        data["shifts"].append({
            "id": "x1", "member_id": "eng-1", "role": "secondary",
            "start": "2026-01-06T05:00:00Z", "end": "2026-01-06T06:00:00Z",
            "timezone": "Europe/London"})
        data["shifts"].append({
            "id": "x2", "member_id": "eng-2", "role": "secondary",
            "start": "2026-01-06T17:00:00Z", "end": "2026-01-06T18:00:00Z",
            "timezone": "Europe/London"})
        data["waivers"] = [
            {"id": "w-dead", "rule": "insufficient-rest",
             "member_id": "eng-1", "approver_id": "eng-2", "reason": "old",
             "expires_at": "2026-01-06T00:00:00Z"},
            {"id": "w-live", "rule": "insufficient-rest",
             "member_id": "eng-2", "approver_id": "eng-1", "reason": "live",
             "expires_at": "2026-02-01T00:00:00Z"}]
        report = evaluate(data)
        waived = [f for f in report["findings"]
                  if f.get("waived_by") == "w-live"]
        self.assertEqual(len(waived), 1)

    def test_waiver_matching_not_greedy(self):
        # Two rest findings (x1 early, x2 late); w-early can cover either
        # but expires before x2's event, w-late covers only x2 by shift.
        # Matching must assign w-early->x1 and w-late->x2.
        data = healthy()
        data["shifts"].append({
            "id": "x1", "member_id": "eng-1", "role": "secondary",
            "start": "2026-01-06T05:00:00Z", "end": "2026-01-06T06:00:00Z",
            "timezone": "Europe/London"})
        data["shifts"].append({
            "id": "x2", "member_id": "eng-1", "role": "secondary",
            "start": "2026-01-23T17:00:00Z", "end": "2026-01-23T18:00:00Z",
            "timezone": "Europe/London"})
        data["waivers"] = [
            {"id": "w-any", "rule": "insufficient-rest",
             "member_id": "eng-1", "approver_id": "eng-3", "reason": "any",
             "expires_at": "2026-02-01T00:00:00Z"},
            {"id": "w-x1", "rule": "insufficient-rest",
             "member_id": "eng-1", "approver_id": "eng-4", "reason": "x1",
             "shift_ids": ["x1"], "expires_at": "2026-02-01T00:00:00Z"}]
        report = evaluate(data)
        self.assertNotIn("insufficient-rest", rules(report, "breaking"))

    def test_chained_overlap_total_per_24h(self):
        data = healthy()
        base = datetime(2026, 1, 5, 8, tzinfo=timezone.utc)
        for i in range(6):
            start = base + timedelta(minutes=60 * i)
            data["shifts"].append({
                "id": f"chain{i}", "member_id": f"eng-{3 + i % 4}",
                "role": "primary", "start": fmt(start),
                "end": fmt(start + timedelta(minutes=59)),
                "timezone": "Europe/London"})
        self.assertIn("primary-overlap-total",
                      rules(evaluate(data), "breaking"))

    def test_aggregate_waiver_decided_at_as_of(self):
        data = healthy()
        for s in data["shifts"]:
            if s["member_id"] == "eng-3" and s["role"] == "primary":
                s["member_id"] = "eng-2"
        data["waivers"] = [{
            "id": "w1", "rule": "fairness-overload", "member_id": "eng-2",
            "approver_id": "eng-5", "reason": "planned",
            "expires_at": "2026-01-20T00:00:00Z"}]
        self.assertNotIn("fairness-overload",
                         rules(evaluate(data), "breaking"))

    def test_offset_minutes_over_59_rejected(self):
        data = healthy()
        data["as_of"] = "2026-01-06T08:00:00+00:99"
        with self.assertRaises(guard.InputError):
            guard.validate(data)

    def test_skill_expiry_exact_midnight_ok(self):
        data = healthy()
        data["members"][0]["skills"] = [
            {"name": "payments", "expires_on": "2026-01-05"}]
        # eng-1 primary s00p ends Jan 5 20:00 London; later shifts expire.
        report = evaluate(data)
        expired = [f for f in report["findings"]
                   if f["rule"] == "skill-expired"
                   and "s00p" in f.get("shift_ids", [])]
        self.assertEqual(expired, [])


if __name__ == "__main__":
    unittest.main()
