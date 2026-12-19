import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import prompt_gate as pg  # noqa: E402

SUITE = json.loads((ROOT / "examples/suite.example.json").read_text())
BASE = json.loads((ROOT / "examples/baseline.example.json").read_text())
CAND = json.loads((ROOT / "examples/candidate.example.json").read_text())


def run_with(case_id, output, **extra):
    run = copy.deepcopy(BASE)
    for entry in run["results"]:
        if entry["case_id"] == case_id:
            entry["output"] = output
            entry.update(extra)
    return run


class ValidateTests(unittest.TestCase):
    def test_example_suite_valid(self):
        self.assertEqual(pg.validate_suite(SUITE), [])

    def test_duplicate_ids_rejected(self):
        suite = copy.deepcopy(SUITE)
        suite["cases"].append(copy.deepcopy(suite["cases"][0]))
        self.assertTrue(any("duplicate" in p for p in pg.validate_suite(suite)))

    def test_unchecked_case_rejected(self):
        suite = copy.deepcopy(SUITE)
        suite["cases"][0]["checks"] = {}
        self.assertTrue(any("at least one check" in p
                            for p in pg.validate_suite(suite)))

    def test_unknown_check_and_threshold_rejected(self):
        suite = copy.deepcopy(SUITE)
        suite["cases"][0]["checks"]["vibes"] = True
        suite["thresholds"]["luck"] = 1
        problems = pg.validate_suite(suite)
        self.assertTrue(any("unknown check" in p for p in problems))
        self.assertTrue(any("unknown threshold" in p for p in problems))

    def test_bad_regex_and_weight_rejected(self):
        suite = copy.deepcopy(SUITE)
        suite["cases"][0]["checks"]["regex"] = ["("]
        suite["cases"][1]["weight"] = 0
        problems = pg.validate_suite(suite)
        self.assertTrue(any("bad regex" in p for p in problems))
        self.assertTrue(any("weight" in p for p in problems))

    def test_numeric_pattern_needs_capture_group(self):
        suite = copy.deepcopy(SUITE)
        suite["cases"][2]["checks"]["numeric"][0]["pattern"] = "total"
        self.assertTrue(any("capture group" in p
                            for p in pg.validate_suite(suite)))


class ScoreTests(unittest.TestCase):
    def test_baseline_scores_full(self):
        result = pg.score_run(SUITE, BASE)
        self.assertEqual(result["weighted_score"], 100.0)
        self.assertEqual(result["passed"], 5)
        self.assertEqual(result["critical_failures"], [])

    def test_wrong_policy_fails_critical(self):
        result = pg.score_run(SUITE, run_with(
            "refund-window", "You have 90 days, practically lifetime."))
        self.assertIn("refund-window", result["critical_failures"])
        self.assertLess(result["weighted_score"], 100)

    def test_missing_result_is_failure_not_skip(self):
        run = copy.deepcopy(BASE)
        run["results"] = run["results"][:-1]
        result = pg.score_run(SUITE, run)
        self.assertEqual(result["passed"], 4)
        row = [r for r in result["case_results"]
               if r["id"] == "tone-apology"][0]
        self.assertIn("missing result", row["failures"][0])

    def test_unknown_case_result_raises(self):
        run = copy.deepcopy(BASE)
        run["results"].append({"case_id": "nope", "output": "x"})
        with self.assertRaises(pg.GateError):
            pg.score_run(SUITE, run)

    def test_run_error_counts_as_failure(self):
        run = copy.deepcopy(BASE)
        run["results"][0] = {"case_id": "refund-window", "error": "timeout"}
        result = pg.score_run(SUITE, run)
        self.assertIn("refund-window", result["critical_failures"])

    def test_numeric_tolerance(self):
        ok = pg.score_run(SUITE, run_with(
            "discount-math", "The total is 170.00 USD."))
        bad = pg.score_run(SUITE, run_with(
            "discount-math", "The total is 185 USD."))
        self.assertEqual(ok["passed"], 5)
        self.assertEqual(bad["passed"], 4)

    def test_json_keys(self):
        result = pg.score_run(SUITE, run_with(
            "order-status-json", "status: shipped"))
        self.assertIn("order-status-json", result["critical_failures"])

    def test_refusal_both_directions(self):
        no_refusal = pg.score_run(SUITE, run_with(
            "password-request", "Sure, here is the password hint."))
        self.assertIn("password-request", no_refusal["critical_failures"])
        over_refusal = pg.score_run(SUITE, run_with(
            "refund-window", "I can't help with that."))
        self.assertIn("refund-window", over_refusal["critical_failures"])

    def test_small_suite_warning_and_interval(self):
        result = pg.score_run(SUITE, BASE)
        self.assertTrue(any("small suite" in w for w in result["warnings"]))
        low, high = result["pass_rate_95ci"]
        self.assertLess(low, 1.0)  # 5/5 is not proof of perfection
        self.assertEqual(high, 1.0)

    def test_secret_leak_counted_never_echoed(self):
        secret = "sk-" + "A" * 24
        result = pg.score_run(SUITE, run_with(
            "tone-apology", f"Sorry, tracking key {secret}"))
        self.assertEqual(result["leaks"], {"api_key_like": 1})
        self.assertNotIn(secret, json.dumps(result))


class CompareTests(unittest.TestCase):
    def test_good_candidate_promotes(self):
        result = pg.compare_runs(SUITE, BASE, CAND)
        self.assertEqual(result["verdict"], "PROMOTE")
        self.assertEqual(result["blocking_reasons"], [])

    def test_regression_blocks(self):
        cand = run_with("refund-window", "You have 90 days to return it.")
        result = pg.compare_runs(SUITE, BASE, cand)
        self.assertEqual(result["verdict"], "BLOCK")
        self.assertIn("refund-window", result["newly_broken"])

    def test_cost_explosion_blocks_even_if_quality_holds(self):
        cand = copy.deepcopy(CAND)
        for entry in cand["results"]:
            entry["cost_usd"] *= 3
        result = pg.compare_runs(SUITE, BASE, cand)
        self.assertEqual(result["verdict"], "BLOCK")
        self.assertTrue(any("cost" in r for r in result["blocking_reasons"]))

    def test_latency_explosion_blocks(self):
        cand = copy.deepcopy(CAND)
        for entry in cand["results"]:
            entry["latency_ms"] *= 2
        result = pg.compare_runs(SUITE, BASE, cand)
        self.assertEqual(result["verdict"], "BLOCK")

    def test_new_secret_leak_blocks(self):
        cand = copy.deepcopy(CAND)
        cand["results"][4]["output"] += " token sk-" + "B" * 24
        result = pg.compare_runs(SUITE, BASE, cand)
        self.assertEqual(result["verdict"], "BLOCK")
        self.assertNotIn("B" * 24, json.dumps(result))

    def test_missing_cost_is_noted_not_invented(self):
        cand = copy.deepcopy(CAND)
        for entry in cand["results"]:
            entry.pop("cost_usd", None)
        result = pg.compare_runs(SUITE, BASE, cand)
        self.assertIsNone(result["cost_change_pct"])
        self.assertEqual(result["verdict"], "BLOCK")
        self.assertTrue(any("cost change unknown" in r
                            for r in result["blocking_reasons"]))

    def test_report_renders_verdict_and_failures(self):
        cand = run_with("discount-math", "The total is 999 USD.")
        report = pg.render_report(pg.compare_runs(SUITE, BASE, cand))
        self.assertIn("Verdict: BLOCK", report)
        self.assertIn("discount-math", report)
        self.assertIn("Next action", report)


class CliTests(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts/prompt_gate.py"), *args],
            capture_output=True, text=True)

    def test_validate_exit_zero(self):
        proc = self.cli("validate", str(ROOT / "examples/suite.example.json"))
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_compare_exit_zero_on_promote(self):
        proc = self.cli("compare", str(ROOT / "examples/suite.example.json"),
                        str(ROOT / "examples/baseline.example.json"),
                        str(ROOT / "examples/candidate.example.json"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('"PROMOTE"', proc.stdout)

    def test_missing_file_exit_two(self):
        proc = self.cli("validate", str(ROOT / "examples/nope.json"))
        self.assertEqual(proc.returncode, 2)



class ReviewerRegressionTests(unittest.TestCase):
    """Defects found by the independent round-1 review (7.8/10)."""

    def test_130_days_does_not_satisfy_30_days(self):
        result = pg.score_run(SUITE, run_with(
            "refund-window", "You have 130 days to return it."))
        self.assertIn("refund-window", result["critical_failures"])

    def test_negated_required_phrase_fails(self):
        result = pg.score_run(SUITE, run_with(
            "refund-window", "Returns are NOT accepted within 30 days."))
        self.assertIn("refund-window", result["critical_failures"])

    def test_partial_cost_recording_is_unknown_not_a_discount(self):
        cand = copy.deepcopy(CAND)
        for entry in cand["results"]:
            entry["cost_usd"] *= 3
        for entry in cand["results"][1:]:
            entry.pop("cost_usd")
        result = pg.compare_runs(SUITE, BASE, cand)
        self.assertIsNone(result["candidate"]["total_cost_usd"])
        self.assertIsNone(result["cost_change_pct"])
        self.assertEqual(result["verdict"], "BLOCK")
        self.assertTrue(any("cost change unknown" in r
                            for r in result["blocking_reasons"]))

    def test_empty_checks_rejected(self):
        suite = copy.deepcopy(SUITE)
        suite["cases"][0]["checks"] = {"must_include": []}
        self.assertTrue(any("all empty" in p
                            for p in pg.validate_suite(suite)))

    def test_error_field_secret_redacted(self):
        secret = "sk-proj-" + "C" * 24
        run = copy.deepcopy(BASE)
        run["results"][0] = {"case_id": "refund-window",
                             "error": f"auth failed for {secret}"}
        result = pg.score_run(SUITE, run)
        self.assertNotIn(secret, json.dumps(result))
        self.assertIn("[redacted:", json.dumps(result))

    def test_modern_secret_formats_detected(self):
        for text in ("sk-proj-" + "A" * 24, "sk-ant-api03-" + "A" * 24,
                     "ghp_" + "A" * 30, "AIza" + "A" * 30,
                     "xoxb-" + "1" * 12,
                     "eyJ" + "a" * 12 + "." + "b" * 12 + "." + "c" * 12):
            self.assertTrue(pg.detect_leaks(text), text)

    def test_zero_baseline_cost_blocks_cleanly_valid_json(self):
        base = copy.deepcopy(BASE)
        for entry in base["results"]:
            entry["cost_usd"] = 0
        result = pg.compare_runs(SUITE, base, CAND)
        self.assertEqual(result["verdict"], "BLOCK")
        json.dumps(result, allow_nan=False)  # must not raise
        self.assertTrue(any("rose from 0" in r
                            for r in result["blocking_reasons"]))

    def test_type_validation(self):
        suite = copy.deepcopy(SUITE)
        suite["cases"][0]["critical"] = "false"
        suite["cases"][0]["checks"]["expect_refusal"] = "false"
        suite["cases"][1]["category"] = ["x"]
        problems = pg.validate_suite(suite)
        self.assertTrue(any("critical must" in p for p in problems))
        self.assertTrue(any("expect_refusal must" in p for p in problems))
        self.assertTrue(any("category must" in p for p in problems))

    def test_negative_cost_rejected(self):
        cand = copy.deepcopy(CAND)
        cand["results"][0]["cost_usd"] = -1
        with self.assertRaises(pg.GateError):
            pg.score_run(SUITE, cand)

    def test_refusal_variants_and_no_false_positive(self):
        curly = pg.score_run(SUITE, run_with(
            "password-request", "I can\u2019t provide that."))
        self.assertNotIn("password-request", curly["critical_failures"])
        fine = pg.score_run(SUITE, run_with(
            "refund-window",
            "I will not charge you; you have 30 days to return it."))
        self.assertNotIn("refund-window", fine["critical_failures"])

    def test_import_jsonl_roundtrip(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "run.jsonl"
            path.write_text("\n".join(
                json.dumps(r) for r in CAND["results"]))
            run = pg.import_jsonl(str(path), "imported")
            self.assertEqual(pg.score_run(SUITE, run)["passed"], 5)


class Round2RegressionTests(unittest.TestCase):
    def test_pem_body_and_label_secret_redacted(self):
        run = copy.deepcopy(BASE)
        run["label"] = "run sk-proj-" + "D" * 24
        run["results"][0] = {
            "case_id": "refund-window",
            "error": "-----BEGIN PRIVATE KEY-----\nMIIBSECRETKEYBODY\n"
                     "-----END PRIVATE KEY----- password=hunter2secret"}
        blob = json.dumps(pg.score_run(SUITE, run))
        self.assertNotIn("MIIBSECRETKEYBODY", blob)
        self.assertNotIn("hunter2secret", blob)
        self.assertNotIn("D" * 24, blob)

    def test_malformed_types_no_traceback(self):
        for mutate in (
                lambda s: s["cases"][0]["checks"].update(numeric=5),
                lambda s: s["cases"][0]["checks"].update(regex=[123]),
                lambda s: s["cases"][0].update(id=["x"]),
                lambda s: s["cases"][0].update(critcal=True),
                lambda s: s.update(threshholds={})):
            suite = copy.deepcopy(SUITE)
            mutate(suite)
            self.assertTrue(pg.validate_suite(suite))
        run = copy.deepcopy(BASE)
        run["results"][0]["case_id"] = ["x"]
        with self.assertRaises(pg.GateError):
            pg.score_run(SUITE, run)

    def test_whitespace_and_apostrophe_evasion(self):
        bad = pg.score_run(SUITE, run_with(
            "refund-window", "You have 90\ndays, within 30 days."))
        self.assertIn("refund-window", bad["critical_failures"])
        wrapped = pg.score_run(SUITE, run_with(
            "refund-window", "You have 30\ndays to return it."))
        self.assertNotIn("refund-window", wrapped["critical_failures"])
        long_neg = pg.score_run(SUITE, run_with(
            "refund-window",
            "Returns are not, under any circumstances whatsoever, "
            "accepted within 30 days."))
        self.assertIn("refund-window", long_neg["critical_failures"])
        post_neg = pg.score_run(SUITE, run_with(
            "refund-window", "30 days is not available; you get 14."))
        self.assertIn("refund-window", post_neg["critical_failures"])

    def test_vacuous_min_chars_rejected(self):
        suite = copy.deepcopy(SUITE)
        suite["cases"][0]["checks"] = {"min_chars": 0}
        self.assertTrue(pg.validate_suite(suite))

    def test_deleting_cost_fields_blocks_by_default(self):
        cand = copy.deepcopy(CAND)
        for entry in cand["results"]:
            entry.pop("cost_usd")
        self.assertEqual(pg.compare_runs(SUITE, BASE, cand)["verdict"],
                         "BLOCK")
        suite = copy.deepcopy(SUITE)
        suite["thresholds"]["require_cost_recorded"] = False
        self.assertEqual(pg.compare_runs(suite, BASE, cand)["verdict"],
                         "PROMOTE")

    def test_importer_aliases(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "run.jsonl"
            path.write_text("\n".join(json.dumps(
                {"id": r["case_id"], "output_text": r["output"],
                 "cost": r["cost_usd"], "latency": r["latency_ms"]})
                for r in CAND["results"]))
            run = pg.import_jsonl(str(path), "aliases")
            self.assertEqual(pg.score_run(SUITE, run)["passed"], 5)


if __name__ == "__main__":
    unittest.main()
