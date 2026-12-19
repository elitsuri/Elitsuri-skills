"""Tests for cron_guard. Run: python3 -m unittest discover -s tests -v"""

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "cron_guard.py"
sys.path.insert(0, str(ROOT / "scripts"))

import cron_guard as cg  # noqa: E402


def run_cli(*args):
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True, text=True, timeout=60,
    )
    return proc.returncode, proc.stdout, proc.stderr


def check_doc(doc, start="2026-01-05T00:00:00Z", days=7):
    policy, jobs = cg.parse_jobs_document(doc)
    return cg.run_check(policy, jobs, cg.parse_instant(start, "--from"), days)


def one_job(**overrides):
    job = {"name": "job", "cron": "0 3 * * *", "timezone": "UTC"}
    job.update(overrides)
    return {"version": 1, "jobs": [job]}


class TestParsing(unittest.TestCase):
    def test_basic_fields(self):
        expr = cg.parse_cron("*/15 9-17 * * MON-FRI")
        self.assertEqual(sorted(expr.minutes), [0, 15, 30, 45])
        self.assertEqual(sorted(expr.hours), list(range(9, 18)))
        self.assertEqual(sorted(expr.dow), [1, 2, 3, 4, 5])

    def test_names_case_insensitive(self):
        expr = cg.parse_cron("0 0 1 jan,Mar *")
        self.assertEqual(sorted(expr.months), [1, 3])

    def test_sunday_zero_and_seven(self):
        self.assertEqual(sorted(cg.parse_cron("0 0 * * 7").dow), [0])
        self.assertEqual(sorted(cg.parse_cron("0 0 * * 5-7").dow), [0, 5, 6])

    def test_single_value_step_means_to_max(self):
        self.assertEqual(sorted(cg.parse_cron("5/20 * * * *").minutes), [5, 25, 45])

    def test_range_step(self):
        self.assertEqual(sorted(cg.parse_cron("0-30/10 * * * *").minutes), [0, 10, 20, 30])

    def test_macros(self):
        self.assertEqual(cg.parse_cron("@daily").hours, frozenset({0}))
        self.assertEqual(cg.parse_cron("@weekly").dow, frozenset({0}))
        with self.assertRaises(cg.GateError):
            cg.parse_cron("@reboot")
        with self.assertRaises(cg.GateError):
            cg.parse_cron("@sometimes")

    def test_rejects_bad_expressions(self):
        bad = [
            "", "0 0 * *", "0 0 0 * * *", "60 * * * *", "* 24 * * *",
            "0 0 0 * *", "0 0 * 13 *", "0 0 * * 8", "*/0 * * * *",
            "5-1 * * * *", "FRI-MON".join(["0 0 * * ", ""]), "0 0 * * FRI-MON",
            "0,,1 * * * *", "0 0 L * *", "0 0 ? * *", "0 0 * * 5#3",
            "-5 * * * *", "+5 * * * *", "1.5 * * * *", "0 0 * FOO *",
            "0/ * * * *", "/5 * * * *", "1-2-3 * * * *", "0 0 * * MON#2",
        ]
        for expr in bad:
            with self.subTest(expr=expr):
                with self.assertRaises(cg.GateError):
                    cg.parse_cron(expr)

    def test_day_rule_or_when_both_restricted(self):
        # 1st of month OR Monday: 2026-01-05 is a Monday, 2026-02-01 a Sunday.
        expr = cg.parse_cron("0 0 1 * MON")
        self.assertTrue(cg.day_matches(expr, date(2026, 1, 5)))
        self.assertTrue(cg.day_matches(expr, date(2026, 2, 1)))
        self.assertFalse(cg.day_matches(expr, date(2026, 1, 6)))

    def test_day_rule_and_when_star_field(self):
        expr = cg.parse_cron("0 0 * * MON")
        self.assertTrue(cg.day_matches(expr, date(2026, 1, 5)))
        self.assertFalse(cg.day_matches(expr, date(2026, 1, 6)))
        # */2 day-of-month is a star field: AND semantics (Vixie).
        expr2 = cg.parse_cron("0 0 */2 * MON")
        monday_odd_dom = date(2026, 1, 5)   # Monday, dom 5 (in */2 from 1)
        monday_even_dom = date(2026, 1, 12)  # Monday, dom 12
        self.assertTrue(cg.day_matches(expr2, monday_odd_dom))
        self.assertFalse(cg.day_matches(expr2, monday_even_dom))


class TestNext(unittest.TestCase):
    def test_next_strictly_after_by_default(self):
        code, out, _ = run_cli("next", "0 3 * * *", "--from", "2026-01-05T03:00:00Z",
                               "--count", "2", "--json")
        self.assertEqual(code, 0)
        fires = json.loads(out)["fires"]
        self.assertEqual(fires[0]["utc"], "2026-01-06T03:00:00Z")

    def test_next_inclusive(self):
        code, out, _ = run_cli("next", "0 3 * * *", "--from", "2026-01-05T03:00:00Z",
                               "--count", "1", "--inclusive", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["fires"][0]["utc"], "2026-01-05T03:00:00Z")

    def test_next_leap_day(self):
        code, out, _ = run_cli("next", "0 0 29 2 *", "--from", "2027-01-01T00:00:00Z",
                               "--count", "1", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["fires"][0]["utc"], "2028-02-29T00:00:00Z")

    def test_next_impossible_fails(self):
        code, out, _ = run_cli("next", "0 0 31 4 *", "--from", "2026-01-01T00:00:00Z",
                               "--count", "1", "--json")
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out)["found"], 0)

    def test_next_naive_from_rejected(self):
        code, _, err = run_cli("next", "0 3 * * *", "--from", "2026-01-05T03:00:00")
        self.assertEqual(code, 1)
        self.assertIn("offset", err)

    def test_next_bad_timezone_rejected(self):
        code, _, _ = run_cli("next", "0 3 * * *", "--from", "2026-01-05T03:00:00Z",
                             "--timezone", "Mars/Olympus")
        self.assertEqual(code, 1)

    def test_dst_spring_forward_skips(self):
        # America/New_York 2026-03-08: 02:30 does not exist.
        code, out, _ = run_cli("next", "30 2 * * *", "--timezone", "America/New_York",
                               "--from", "2026-03-07T12:00:00Z", "--count", "2", "--json")
        self.assertEqual(code, 2)  # DST skip on the way is a warning, not PASS
        report = json.loads(out)
        self.assertEqual([f["local"][:10] for f in report["fires"]],
                         ["2026-03-09", "2026-03-10"])
        self.assertEqual(len(report["dst_skipped_before_last_fire"]), 1)
        self.assertEqual(report["dst_skipped_before_last_fire"][0]["intended_local"],
                         "2026-03-08T02:30:00")

    def test_dst_fall_back_fires_once_first(self):
        # America/New_York 2026-11-01: 01:30 occurs twice; fire once (EDT, UTC-4).
        code, out, _ = run_cli("next", "30 1 * * *", "--timezone", "America/New_York",
                               "--from", "2026-10-31T12:00:00Z", "--count", "2", "--json")
        self.assertEqual(code, 2)  # ambiguous fire is a warning, not PASS
        fires = json.loads(out)["fires"]
        self.assertEqual(fires[0]["utc"], "2026-11-01T05:30:00Z")
        self.assertEqual(fires[0]["dst"], "ambiguous")
        self.assertEqual(fires[1]["utc"], "2026-11-02T06:30:00Z")
        self.assertEqual(fires[1]["dst"], "normal")

    def test_next_dense_expression(self):
        code, out, _ = run_cli("next", "* * * * *", "--from", "2026-01-05T00:00:00Z",
                               "--count", "3", "--json")
        self.assertEqual(code, 0)
        fires = json.loads(out)["fires"]
        self.assertEqual(fires[0]["utc"], "2026-01-05T00:01:00Z")
        self.assertEqual(len(fires), 3)

    def test_next_dense_but_rare_expression(self):
        # Every minute on Feb 29: dense on one day, sparse overall.
        code, out, _ = run_cli("next", "* * 29 2 *", "--from", "2026-01-01T00:00:00Z",
                               "--count", "5", "--json")
        self.assertEqual(code, 0)
        fires = json.loads(out)["fires"]
        self.assertEqual(fires[0]["utc"], "2028-02-29T00:00:00Z")
        self.assertEqual(fires[-1]["utc"], "2028-02-29T00:04:00Z")

    def test_explain(self):
        code, out, _ = run_cli("explain", "0 0 1 * MON", "--json")
        self.assertEqual(code, 0)
        self.assertIn("OR", json.loads(out)["day_rule"])


class TestCheck(unittest.TestCase):
    def test_clean_pass(self):
        report = check_doc(one_job())
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["fires_in_window"], 7)

    def test_resource_collision(self):
        doc = {"version": 1, "jobs": [
            {"name": "a", "cron": "0 3 * * *", "duration_minutes": 90, "resource": "db"},
            {"name": "b", "cron": "30 3 * * *", "duration_minutes": 30, "resource": "DB"},
        ]}
        report = check_doc(doc, days=2)
        self.assertEqual(report["verdict"], "FAIL")
        hits = [v for v in report["violations"] if v["type"] == "resource_concurrency"]
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0]["jobs"], ["a", "b"])
        self.assertEqual(hits[0]["peak_concurrent_runs"], 2)

    def test_touching_intervals_do_not_collide(self):
        doc = {"version": 1, "jobs": [
            {"name": "a", "cron": "0 3 * * *", "duration_minutes": 60, "resource": "db"},
            {"name": "b", "cron": "0 4 * * *", "duration_minutes": 60, "resource": "db"},
        ]}
        self.assertEqual(check_doc(doc, days=2)["verdict"], "PASS")

    def test_no_resource_no_collision_but_self_overlap(self):
        doc = {"version": 1, "jobs": [
            {"name": "a", "cron": "0 3 * * *", "duration_minutes": 90},
            {"name": "b", "cron": "30 3 * * *", "duration_minutes": 30},
        ]}
        self.assertEqual(check_doc(doc, days=2)["verdict"], "PASS")
        doc2 = one_job(cron="0 * * * *", duration_minutes=90)
        report = check_doc(doc2, days=1)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertTrue(any(v["type"] == "self_overlap" for v in report["violations"]))

    def test_pre_window_run_collides_into_window(self):
        # Job a starts 23:30 the day before the window and runs 60 minutes,
        # so it is still running when b fires at 00:15 inside the window.
        doc = {"version": 1, "jobs": [
            {"name": "a", "cron": "30 23 * * *", "duration_minutes": 60, "resource": "db"},
            {"name": "b", "cron": "15 0 * * *", "duration_minutes": 10, "resource": "db"},
        ]}
        report = check_doc(doc, start="2026-01-05T00:00:00Z", days=1)
        self.assertEqual(report["verdict"], "FAIL")
        hits = [v for v in report["violations"] if v["type"] == "resource_concurrency"]
        self.assertTrue(hits)
        self.assertTrue(hits[0]["from_utc"].startswith("2026-01-05T00:15"))

    def test_max_concurrent_allows_two(self):
        doc = {"version": 1, "policy": {"max_concurrent_per_resource": 2}, "jobs": [
            {"name": "a", "cron": "0 3 * * *", "duration_minutes": 90, "resource": "db"},
            {"name": "b", "cron": "30 3 * * *", "duration_minutes": 30, "resource": "db"},
        ]}
        self.assertEqual(check_doc(doc, days=2)["verdict"], "PASS")

    def test_min_gap(self):
        doc = {"version": 1, "policy": {"min_gap_minutes": 30}, "jobs": [
            {"name": "a", "cron": "0 3 * * *", "duration_minutes": 60, "resource": "db"},
            {"name": "b", "cron": "10 4 * * *", "duration_minutes": 10, "resource": "db"},
        ]}
        report = check_doc(doc, days=1)
        hits = [v for v in report["violations"] if v["type"] == "min_gap"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["gap_minutes"], 10)

    def test_min_gap_uses_latest_ending_predecessor(self):
        # Long run a (03:00-04:40) and short run b (03:10-03:20) may overlap
        # (limit 2), but c at 04:50 is only 10 minutes after a ends.
        doc = {"version": 1,
               "policy": {"min_gap_minutes": 30, "max_concurrent_per_resource": 2},
               "jobs": [
                   {"name": "a", "cron": "0 3 * * *", "duration_minutes": 100, "resource": "db"},
                   {"name": "b", "cron": "10 3 * * *", "duration_minutes": 10, "resource": "db"},
                   {"name": "c", "cron": "50 4 * * *", "duration_minutes": 10, "resource": "db"},
               ]}
        report = check_doc(doc, days=1)
        hits = [v for v in report["violations"] if v["type"] == "min_gap"]
        # b overlaps a (negative gap) and c crowds a's end: both violate.
        self.assertEqual(len(hits), 2)
        c_hit = [v for v in hits if v["later_job"] == "c"][0]
        self.assertEqual(c_hit["earlier_job"], "a")
        self.assertEqual(c_hit["gap_minutes"], 10)

    def test_min_gap_overlap_violates_even_when_concurrency_allows(self):
        # max_concurrent 2 permits the overlap itself, but a positive
        # min_gap means quiet time between runs: overlap must not PASS.
        doc = {"version": 1,
               "policy": {"min_gap_minutes": 15, "max_concurrent_per_resource": 2},
               "jobs": [
                   {"name": "a", "cron": "0 3 * * *", "duration_minutes": 60, "resource": "r"},
                   {"name": "b", "cron": "30 3 * * *", "duration_minutes": 10, "resource": "r"},
               ]}
        report = check_doc(doc, days=1)
        self.assertEqual(report["verdict"], "FAIL")
        hits = [v for v in report["violations"] if v["type"] == "min_gap"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["gap_minutes"], -30)

    def test_quiet_hours_wrap_midnight(self):
        doc = {"version": 1,
               "policy": {"quiet_hours": {"start": "23:00", "end": "06:00"}},
               "jobs": [{"name": "night", "cron": "0 2 * * *", "timezone": "UTC"},
                        {"name": "day", "cron": "0 12 * * *", "timezone": "UTC"}]}
        report = check_doc(doc, days=2)
        hits = [v for v in report["violations"] if v["type"] == "quiet_hours"]
        self.assertEqual(len(hits), 2)
        self.assertTrue(all(v["job"] == "night" for v in hits))

    def test_quiet_hours_job_override_null_disables(self):
        doc = {"version": 1,
               "policy": {"quiet_hours": {"start": "23:00", "end": "06:00"}},
               "jobs": [{"name": "night", "cron": "0 2 * * *", "quiet_hours": None}]}
        self.assertEqual(check_doc(doc, days=2)["verdict"], "PASS")

    def test_max_fires_per_day_local_date(self):
        doc = one_job(cron="0 * * * *")
        doc["policy"] = {"max_fires_per_day": 10}
        report = check_doc(doc, days=2)
        hits = [v for v in report["violations"] if v["type"] == "max_fires_per_day"]
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0]["fires"], 24)

    def test_max_fires_per_day_partial_window_counts_full_dates(self):
        # Noon-to-noon window: 12 fires on each local date inside the
        # window, but 24 on each full date. Limit 20 must fail.
        doc = one_job(cron="0 * * * *")
        doc["policy"] = {"max_fires_per_day": 20}
        report = check_doc(doc, start="2026-01-05T12:00:00Z", days=1)
        self.assertEqual(report["verdict"], "FAIL")
        hits = [v for v in report["violations"] if v["type"] == "max_fires_per_day"]
        self.assertEqual([h["fires"] for h in hits], [24, 24])

    def test_never_fires_warning_and_fail_policy(self):
        doc = one_job(cron="0 0 29 2 *")
        report = check_doc(doc, start="2026-01-01T00:00:00Z", days=30)
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")
        doc["policy"] = {"fail_on_never_fires": True}
        self.assertEqual(check_doc(doc, start="2026-01-01T00:00:00Z", days=30)["verdict"], "FAIL")

    def test_dst_skip_warning_and_fail_policy(self):
        doc = {"version": 1, "jobs": [
            {"name": "gap", "cron": "30 2 * * *", "timezone": "America/New_York"}]}
        report = check_doc(doc, start="2026-03-07T00:00:00Z", days=3)
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")
        self.assertTrue(any(w["type"] == "dst_skipped" for w in report["warnings"]))
        doc["policy"] = {"fail_on_dst_skip": True}
        self.assertEqual(check_doc(doc, start="2026-03-07T00:00:00Z", days=3)["verdict"], "FAIL")

    def test_dst_ambiguous_warning(self):
        doc = {"version": 1, "jobs": [
            {"name": "fold", "cron": "30 1 * * *", "timezone": "America/New_York"}]}
        report = check_doc(doc, start="2026-10-31T00:00:00Z", days=3)
        self.assertTrue(any(w["type"] == "dst_ambiguous" for w in report["warnings"]))

    def test_disabled_job_ignored_but_counted(self):
        doc = {"version": 1, "jobs": [
            {"name": "on", "cron": "0 3 * * *"},
            {"name": "off", "cron": "0 3 * * *", "enabled": False, "resource": "db"},
        ]}
        report = check_doc(doc, days=1)
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["jobs_disabled"], 1)

    def test_violation_truncation_is_honest(self):
        doc = one_job(cron="* * * * *")
        doc["policy"] = {"quiet_hours": {"start": "00:00", "end": "23:59"},
                         "max_reported_violations": 5}
        report = check_doc(doc, days=1)
        self.assertEqual(report["violations_reported"], 5)
        self.assertTrue(report["violations_truncated"])
        self.assertGreater(report["violations_total"], 1000)


class TestSchemaStrictness(unittest.TestCase):
    def test_unknown_keys_fail_closed(self):
        for doc in [
            {"version": 1, "jobs": [{"name": "a", "cron": "0 0 * * *"}], "extra": 1},
            {"version": 1, "policy": {"nope": 1}, "jobs": [{"name": "a", "cron": "0 0 * * *"}]},
            {"version": 1, "jobs": [{"name": "a", "cron": "0 0 * * *", "command": "rm"}]},
        ]:
            with self.assertRaises(cg.GateError):
                cg.parse_jobs_document(doc)

    def test_bool_is_not_an_int(self):
        with self.assertRaises(cg.GateError):
            cg.parse_jobs_document(one_job(duration_minutes=True))
        with self.assertRaises(cg.GateError):
            cg.parse_jobs_document({"version": True, "jobs": [{"name": "a", "cron": "0 0 * * *"}]})

    def test_version_must_be_int_and_policy_object(self):
        with self.assertRaises(cg.GateError):
            cg.parse_jobs_document(
                {"version": 1.0, "jobs": [{"name": "a", "cron": "0 0 * * *"}]})
        with self.assertRaises(cg.GateError):
            cg.parse_jobs_document(
                {"version": 1, "policy": None,
                 "jobs": [{"name": "a", "cron": "0 0 * * *"}]})

    def test_from_rejects_fraction_and_subminute_offset(self):
        for bad in ["2026-01-01T00:00:00.500Z", "2026-01-01T00:00:00+00:00:30"]:
            code, _, _ = run_cli("next", "0 3 * * *", "--from", bad)
            self.assertEqual(code, 1, bad)

    def test_duplicate_names_case_insensitive(self):
        doc = {"version": 1, "jobs": [
            {"name": "Backup", "cron": "0 0 * * *"},
            {"name": "backup", "cron": "0 1 * * *"},
        ]}
        with self.assertRaises(cg.GateError):
            cg.parse_jobs_document(doc)

    def test_bad_quiet_hours(self):
        for quiet in [{"start": "24:00", "end": "06:00"},
                      {"start": "06:00", "end": "06:00"},
                      {"start": "6:00", "end": "07:00"},
                      {"start": "06:00"}]:
            doc = one_job(quiet_hours=quiet)
            with self.assertRaises(cg.GateError):
                cg.parse_jobs_document(doc)

    def test_duplicate_json_keys_and_nan_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "jobs.json"
            path.write_text('{"version": 1, "version": 1, "jobs": []}')
            with self.assertRaises(cg.GateError):
                cg.load_jobs_file(str(path))
            path.write_text('{"version": 1, "policy": {"min_gap_minutes": NaN},'
                            ' "jobs": [{"name": "a", "cron": "0 0 * * *"}]}')
            with self.assertRaises(cg.GateError):
                cg.load_jobs_file(str(path))

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "jobs.json"
            path.write_text(json.dumps(one_job()))
            code, out, _ = run_cli("check", str(path), "--from", "2026-01-05T00:00:00Z",
                                   "--days", "7", "--json")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["verdict"], "PASS")
            code, _, _ = run_cli("check", str(path), "--from", "2026-01-05T00:00:00Z",
                                 "--days", "9999")
            self.assertEqual(code, 1)
            code, _, _ = run_cli("check", str(Path(tmp) / "missing.json"),
                                 "--from", "2026-01-05T00:00:00Z")
            self.assertEqual(code, 1)
        code, _, _ = run_cli("nonsense")
        self.assertEqual(code, 1)

    def test_dense_expression_fails_closed_not_truncated(self):
        doc = one_job(cron="* * * * *")
        with self.assertRaises(cg.GateError):
            check_doc(doc, days=366)


if __name__ == "__main__":
    unittest.main()
