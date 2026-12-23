import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "coverage_mutation_guard.py"
NOW = "2026-12-20T12:00:00Z"

spec = importlib.util.spec_from_file_location("guard", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

HEALTHY = json.loads((ROOT / "examples" / "healthy.json").read_text())
BREAKING = json.loads((ROOT / "examples" / "breaking.json").read_text())


def base():
    return copy.deepcopy(HEALTHY)


class Runner:
    def run_gate(self, export, *extra, policy=None, raw=None, stdin=False):
        with tempfile.TemporaryDirectory() as td:
            args = [sys.executable, str(SCRIPT), "check"]
            inp = None
            if stdin:
                args.append("-")
                inp = raw if raw is not None else json.dumps(export)
            else:
                p = Path(td) / "export.json"
                if raw is not None:
                    if isinstance(raw, bytes):
                        p.write_bytes(raw)
                    else:
                        p.write_text(raw)
                else:
                    p.write_text(json.dumps(export))
                args.append(str(p))
            if policy is not None:
                pp = Path(td) / "policy.json"
                pp.write_text(policy if isinstance(policy, str)
                              else json.dumps(policy))
                args += ["--policy", str(pp)]
            args += ["--now", NOW, "--format", "json", *extra]
            proc = subprocess.run(args, capture_output=True, text=True,
                                  input=inp, timeout=60)
            report = None
            if proc.stdout.strip().startswith("{"):
                report = json.loads(proc.stdout)
            return proc, report

    def rules(self, export, **kw):
        proc, report = self.run_gate(export, **kw)
        assert report is not None, proc.stderr
        return proc, report, {f["rule"] for f in report["findings"]}


class TestExamples(Runner, unittest.TestCase):
    def test_healthy_passes_clean(self):
        proc, report, rules = self.rules(base())
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["findings"], [])

    def test_breaking_fails_many(self):
        proc, report, rules = self.rules(copy.deepcopy(BREAKING))
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertGreaterEqual(report["failures"], 25)

    def test_healthy_metrics(self):
        _, r, _ = self.rules(base())
        m = r["metrics"]
        self.assertEqual(m["line_coverage"], 0.925)
        self.assertEqual(m["line_covered"], 1110)
        self.assertEqual(m["mutation_score"], round(52 / 58, 6))
        self.assertEqual(m["effective_mutation_score"], round(52 / 59, 6))
        self.assertEqual(m["diff_coverage"], round(56 / 60, 6))

    def test_text_format(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "e.json"
            p.write_text(json.dumps(base()))
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "check", str(p),
                 "--now", NOW], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0)
            self.assertIn("PASS", proc.stdout)
            self.assertIn("1110/1200", proc.stdout)

    def test_no_subcommand(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "e.json"
            p.write_text(json.dumps(base()))
            proc = subprocess.run([sys.executable, str(SCRIPT), str(p),
                                   "--now", NOW],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0)

    def test_stdin(self):
        proc, report = self.run_gate(base(), stdin=True)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(report["verdict"], "PASS")

    def test_help(self):
        proc = subprocess.run([sys.executable, str(SCRIPT), "--help"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("coverage", proc.stdout.lower())

    def test_explain_known(self):
        proc = subprocess.run([sys.executable, str(SCRIPT), "explain",
                               "mutation-score"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("timeout", proc.stdout.lower())

    def test_explain_unknown_exit2(self):
        proc = subprocess.run([sys.executable, str(SCRIPT), "explain",
                               "nope-rule"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

    def test_missing_file_exit2(self):
        proc = subprocess.run([sys.executable, str(SCRIPT), "check",
                               "/nonexistent/x.json"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

    def test_fingerprint_command(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "e.json"
            p.write_text(json.dumps(base()))
            proc = subprocess.run([sys.executable, str(SCRIPT),
                                   "fingerprint", str(p), "--now", NOW],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(len(proc.stdout.strip()), 64)


class TestCoverage(Runner, unittest.TestCase):
    def test_line_floor(self):
        e = base(); e["files"][3]["covered_lines"] = 20
        e["files"][4]["covered_lines"] = 20
        _, _, rules = self.rules(e)
        self.assertIn("line-coverage", rules)

    def test_critical_file_hidden_by_average(self):
        e = base(); e["files"][0]["covered_lines"] = 100
        _, r, rules = self.rules(e)
        self.assertIn("file-coverage", rules)
        self.assertIn("criticality-coverage", rules)

    def test_normal_file_warns_not_fails(self):
        e = base(); e["files"][3]["covered_lines"] = 100  # 0.5 < 0.75
        _, r, _ = self.rules(e)
        f = [x for x in r["findings"] if x["rule"] == "file-coverage"
             and x["subject"] == "src/util.py"]
        self.assertTrue(f and f[0]["severity"] == "warning")

    def test_branch_floor(self):
        e = base()
        for f in e["files"]:
            f["branches_covered"] = 1
        _, _, rules = self.rules(e)
        self.assertIn("branch-coverage", rules)

    def test_function_floor(self):
        e = base()
        for f in e["files"]:
            f["functions_covered"] = 1
        _, _, rules = self.rules(e)
        self.assertIn("function-coverage", rules)

    def test_missing_branch_evidence_warns(self):
        e = base()
        for f in e["files"]:
            f["branches_total"] = None; f["branches_covered"] = None
        del e["declared_metrics"]["branch_coverage"]
        proc, r, rules = self.rules(e)
        self.assertIn("missing-branch-evidence", rules)
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("missing-branch-evidence", r["skipped_checks"])

    def test_partial_branch_evidence_fails(self):
        e = base()
        for f in e["files"][2:]:
            f["branches_total"] = None; f["branches_covered"] = None
        _, _, rules = self.rules(e)
        self.assertIn("partial-branch-evidence", rules)

    def test_missing_function_evidence(self):
        e = base()
        for f in e["files"]:
            f["functions_total"] = None; f["functions_covered"] = None
        del e["declared_metrics"]["function_coverage"]
        _, _, rules = self.rules(e)
        self.assertIn("missing-function-evidence", rules)

    def test_partial_function_evidence(self):
        e = base()
        for f in e["files"][3:]:
            f["functions_total"] = None; f["functions_covered"] = None
        _, _, rules = self.rules(e)
        self.assertIn("partial-function-evidence", rules)

    def test_branch_half_null_schema(self):
        e = base(); e["files"][0]["branches_covered"] = None
        _, _, rules = self.rules(e)
        self.assertIn("schema-validation", rules)

    def test_zero_executable_counted(self):
        e = base()
        e["files"].append({"path": "src/empty.py", "criticality": "low",
                           "generated": False, "executable_lines": 0,
                           "covered_lines": 0, "branches_total": 0,
                           "branches_covered": 0, "functions_total": 0,
                           "functions_covered": 0})
        _, r, rules = self.rules(e)
        self.assertIn("zero-executable-files", rules)
        self.assertEqual(r["counts"]["zero_executable_files"], 1)
        self.assertEqual(r["metrics"]["line_coverage"], 0.925)

    def test_all_zero_executable_empty(self):
        e = base()
        for f in e["files"]:
            f["executable_lines"] = 0; f["covered_lines"] = 0
        _, _, rules = self.rules(e)
        self.assertIn("empty-export", rules)

    def test_no_files_empty(self):
        e = base(); e["files"] = []
        _, _, rules = self.rules(e)
        self.assertIn("empty-export", rules)

    def test_covered_exceeds(self):
        e = base(); e["files"][0]["covered_lines"] = 9999
        _, _, rules = self.rules(e)
        self.assertIn("covered-exceeds-executable", rules)

    def test_branch_covered_exceeds(self):
        e = base(); e["files"][0]["branches_covered"] = 999
        _, _, rules = self.rules(e)
        self.assertIn("covered-exceeds-executable", rules)

    def test_negative_count(self):
        e = base(); e["files"][0]["covered_lines"] = -5
        _, _, rules = self.rules(e)
        self.assertIn("covered-exceeds-executable", rules)

    def test_generated_share_cap(self):
        e = base()
        e["files"].append({"path": "src/gen.py", "criticality": "normal",
                           "generated": True, "executable_lines": 2000,
                           "covered_lines": 0, "branches_total": None,
                           "branches_covered": None, "functions_total": None,
                           "functions_covered": None})
        _, _, rules = self.rules(e)
        self.assertIn("generated-share", rules)

    def test_median_and_worst(self):
        _, r, _ = self.rules(base())
        self.assertEqual(r["metrics"]["worst_files"][0]["path"],
                         "src/legacy.py")
        self.assertIsNotNone(r["metrics"]["median_file_line_coverage"])

    def test_per_criticality_breakdown(self):
        _, r, _ = self.rules(base())
        self.assertEqual(r["breakdowns"]["by_criticality"]["critical"]
                         ["uncovered"], 13)


class TestDiff(Runner, unittest.TestCase):
    def test_missing_diff_warns(self):
        e = base(); del e["diff"]; del e["declared_metrics"]["diff_coverage"]
        proc, r, rules = self.rules(e)
        self.assertIn("missing-diff-evidence", rules)
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")

    def test_partial_diff_fails(self):
        e = base(); e["diff"]["changed_files_total"] = 20
        _, _, rules = self.rules(e)
        self.assertIn("partial-diff-evidence", rules)

    def test_diff_floor(self):
        e = base()
        for d in e["diff"]["files"]:
            d["changed_covered_lines"] = 1
        _, _, rules = self.rules(e)
        self.assertIn("diff-coverage", rules)

    def test_critical_diff_floor(self):
        e = base(); e["diff"]["files"][0]["changed_covered_lines"] = 10
        _, r, rules = self.rules(e)
        crit = [f for f in r["findings"] if f["rule"] == "diff-coverage"
                and f["subject"] == "src/auth.py"]
        self.assertTrue(crit)

    def test_diff_dangling(self):
        e = base()
        e["diff"]["files"].append({"path": "src/ghost.py",
                                   "changed_executable_lines": 5,
                                   "changed_covered_lines": 5})
        e["diff"]["changed_files_total"] = 4
        _, _, rules = self.rules(e)
        self.assertIn("dangling-reference", rules)

    def test_diff_covered_exceeds(self):
        e = base(); e["diff"]["files"][0]["changed_covered_lines"] = 999
        _, _, rules = self.rules(e)
        self.assertIn("covered-exceeds-executable", rules)

    def test_diff_zero_changed_warns(self):
        e = base(); e["diff"] = {"changed_files_total": 0, "files": []}
        del e["declared_metrics"]["diff_coverage"]
        _, _, rules = self.rules(e)
        self.assertIn("missing-diff-evidence", rules)

    def test_diff_total_smaller_than_entries(self):
        e = base(); e["diff"]["changed_files_total"] = 1
        _, _, rules = self.rules(e)
        self.assertIn("schema-validation", rules)


class TestMutants(Runner, unittest.TestCase):
    def test_missing_mutants_warns(self):
        e = base(); del e["mutants"]
        del e["declared_metrics"]["mutation_score"]
        del e["declared_metrics"]["effective_mutation_score"]
        del e["baseline"]["mutation_score"]
        _, r, rules = self.rules(e)
        self.assertIn("missing-mutation-evidence", rules)
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")

    def test_empty_mutants_warns(self):
        e = base(); e["mutants"] = []
        _, _, rules = self.rules(e)
        self.assertIn("missing-mutation-evidence", rules)

    def test_timeout_not_killed(self):
        e = base()
        for m in e["mutants"]:
            if m["status"] == "killed":
                m["status"] = "timeout"
        _, r, rules = self.rules(e)
        self.assertEqual(r["metrics"]["mutation_score"], 0.0)
        self.assertIn("mutation-score", rules)
        self.assertIn("timeout-share", rules)

    def test_no_coverage_hiding(self):
        e = base()
        for m in e["mutants"]:
            if m["status"] == "survived":
                m["status"] = "no_coverage"
        _, r, rules = self.rules(e)
        # score rises but effective score exposes it / share may trip
        self.assertLess(r["metrics"]["effective_mutation_score"],
                        r["metrics"]["mutation_score"])

    def test_no_coverage_share_cap(self):
        e = base()
        for m in e["mutants"][:30]:
            m["status"] = "no_coverage"
        _, _, rules = self.rules(e)
        self.assertIn("no-coverage-share", rules)
        self.assertIn("effective-mutation-score", rules)

    def test_survived_critical_fails(self):
        e = base(); e["mutants"][0]["status"] = "survived"
        _, _, rules = self.rules(e)
        self.assertIn("survived-critical-mutant", rules)

    def test_ignored_unjustified(self):
        e = base()
        for m in e["mutants"]:
            if m["status"] == "ignored":
                m["justification"] = "skip"
        _, _, rules = self.rules(e)
        self.assertIn("ignored-mutant", rules)

    def test_ignored_missing_justification(self):
        e = base()
        for m in e["mutants"]:
            if m["status"] == "ignored":
                del m["justification"]
        _, _, rules = self.rules(e)
        self.assertIn("ignored-mutant", rules)

    def test_ignored_share_cap(self):
        e = base()
        for m in e["mutants"][:10]:
            m["status"] = "ignored"
            m["justification"] = ("Equivalent mutant verified manually "
                                  "against specification section four")
        _, _, rules = self.rules(e)
        self.assertIn("ignored-mutant", rules)

    def test_mutant_error_share(self):
        e = base()
        for m in e["mutants"][:15]:
            m["status"] = "compile_error"
        _, _, rules = self.rules(e)
        self.assertIn("mutant-error-share", rules)

    def test_partial_mutation_sliver(self):
        e = base()
        e["mutants"] = [m for m in e["mutants"]
                        if m["path"] == "src/auth.py"]
        _, _, rules = self.rules(e)
        self.assertIn("partial-mutation-evidence", rules)

    def test_small_mutation_sample(self):
        e = base(); e["mutants"] = e["mutants"][:6]
        _, _, rules = self.rules(e)
        self.assertIn("small-mutation-sample", rules)

    def test_mutant_dangling(self):
        e = base(); e["mutants"][0]["path"] = "src/ghost.py"
        _, _, rules = self.rules(e)
        self.assertIn("dangling-reference", rules)

    def test_mutant_duplicate_id(self):
        e = base(); e["mutants"][1]["id"] = e["mutants"][0]["id"]
        _, _, rules = self.rules(e)
        self.assertIn("duplicate-id", rules)

    def test_operator_breakdown(self):
        _, r, _ = self.rules(base())
        self.assertIn("arithmetic", r["breakdowns"]["by_operator"])

    def test_low_operator_score(self):
        e = base()
        for m in e["mutants"]:
            if m["operator"] == "arithmetic" and m["path"] not in (
                    "src/auth.py", "src/payments.py"):
                m["status"] = "survived"
        _, _, rules = self.rules(e)
        self.assertIn("low-operator-score", rules)


class TestExclusions(Runner, unittest.TestCase):
    def test_excluded_critical(self):
        e = base()
        e["excluded_files"].append({
            "path": "src/core.py", "executable_lines": 10,
            "criticality": "critical", "reason_category": "legacy",
            "justification": "Legacy module scheduled for removal next "
                             "quarter after migration completes",
            "generated_evidence": False})
        _, _, rules = self.rules(e)
        self.assertIn("excluded-critical-file", rules)

    def test_exclusion_share(self):
        e = base(); e["excluded_files"][0]["executable_lines"] = 5000
        _, _, rules = self.rules(e)
        self.assertIn("exclusion-share", rules)

    def test_generated_without_evidence(self):
        e = base(); e["excluded_files"][1]["generated_evidence"] = False
        _, _, rules = self.rules(e)
        self.assertIn("exclusion-justification", rules)

    def test_filler_justification(self):
        e = base(); e["excluded_files"][0]["justification"] = "vendor code"
        _, _, rules = self.rules(e)
        self.assertIn("exclusion-justification", rules)

    def test_other_needs_longer_justification(self):
        e = base()
        e["excluded_files"][0]["reason_category"] = "other"
        e["excluded_files"][0]["justification"] = "Some reasonable sounding text"
        _, _, rules = self.rules(e)
        self.assertIn("exclusion-justification", rules)

    def test_included_and_excluded(self):
        e = base(); e["excluded_files"][0]["path"] = "src/auth.py"
        _, _, rules = self.rules(e)
        self.assertIn("schema-validation", rules)


class TestTests(Runner, unittest.TestCase):
    def test_failed(self):
        e = base(); e["tests"][0]["status"] = "failed"
        _, _, rules = self.rules(e)
        self.assertIn("failed-tests", rules)

    def test_xpass(self):
        e = base(); e["tests"][0]["status"] = "xpass"
        _, _, rules = self.rules(e)
        self.assertIn("xpass-tests", rules)

    def test_xfail_ok(self):
        e = base(); e["tests"][0]["status"] = "xfail"
        del e["declared_metrics"]["tests_passed"]
        _, r, rules = self.rules(e)
        self.assertNotIn("failed-tests", rules)
        self.assertNotIn("xpass-tests", rules)

    def test_skipped_share(self):
        e = base()
        for t in e["tests"][:10]:
            t["status"] = "skipped"
        _, _, rules = self.rules(e)
        self.assertIn("skipped-share", rules)

    def test_flaky_flag(self):
        e = base()
        for t in e["tests"][:5]:
            t["flaky"] = True
        _, _, rules = self.rules(e)
        self.assertIn("flaky-rate", rules)

    def test_flaky_via_reruns(self):
        e = base()
        for t in e["tests"][:5]:
            t["rerun_count"] = 3
        _, r, rules = self.rules(e)
        self.assertIn("flaky-rate", rules)
        self.assertEqual(r["metrics"]["total_reruns"], 15)

    def test_duration_budget(self):
        e = base()
        for t in e["tests"]:
            t["duration_ms"] = 200000
        _, _, rules = self.rules(e)
        self.assertIn("duration-budget", rules)

    def test_zero_assertions(self):
        e = base()
        for t in e["tests"][:10]:
            t["assertions"] = 0
        _, _, rules = self.rules(e)
        self.assertIn("zero-assertion-share", rules)

    def test_no_tests_empty(self):
        e = base(); e["tests"] = []
        _, _, rules = self.rules(e)
        self.assertIn("empty-export", rules)

    def test_small_suite_warns(self):
        e = base(); e["tests"] = e["tests"][:5]
        for k in ("tests_total", "tests_passed"):
            del e["declared_metrics"][k]
        _, _, rules = self.rules(e)
        self.assertIn("small-test-suite", rules)

    def test_duplicate_test_id(self):
        e = base(); e["tests"][1]["id"] = e["tests"][0]["id"]
        _, _, rules = self.rules(e)
        self.assertIn("duplicate-id", rules)


class TestDeclaredBaseline(Runner, unittest.TestCase):
    def test_declared_lie(self):
        e = base(); e["declared_metrics"]["line_coverage"] = 0.99
        _, _, rules = self.rules(e)
        self.assertIn("declared-metric-mismatch", rules)

    def test_declared_count_lie(self):
        e = base(); e["declared_metrics"]["tests_passed"] = 999
        _, _, rules = self.rules(e)
        self.assertIn("declared-metric-mismatch", rules)

    def test_declared_unmeasured(self):
        e = base()
        for f in e["files"]:
            f["branches_total"] = None; f["branches_covered"] = None
        _, _, rules = self.rules(e)
        self.assertIn("declared-metric-mismatch", rules)

    def test_missing_declared_warns(self):
        e = base(); del e["declared_metrics"]
        _, r, rules = self.rules(e)
        self.assertIn("missing-declared-metrics", rules)
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")

    def test_partial_declared_warns(self):
        e = base(); e["declared_metrics"] = {"line_coverage": 0.925}
        _, _, rules = self.rules(e)
        self.assertIn("partial-declared-metrics", rules)

    def test_within_tolerance_ok(self):
        e = base(); e["declared_metrics"]["line_coverage"] = 0.928
        _, r, _ = self.rules(e)
        self.assertEqual(r["verdict"], "PASS")

    def test_baseline_regression(self):
        e = base(); e["baseline"]["line_coverage"] = 0.99
        _, _, rules = self.rules(e)
        self.assertIn("baseline-regression", rules)

    def test_baseline_mutation_regression(self):
        e = base(); e["baseline"]["mutation_score"] = 0.99
        _, _, rules = self.rules(e)
        self.assertIn("baseline-regression", rules)

    def test_file_regression(self):
        e = base()
        e["baseline"]["files"][0]["line_coverage"] = 1.0
        e["files"][0]["covered_lines"] = 150
        _, _, rules = self.rules(e)
        self.assertIn("file-regression", rules)

    def test_baseline_file_set_thin(self):
        e = base()
        e["baseline"]["files"] = [
            {"path": f"src/old{i}.py", "line_coverage": 0.9}
            for i in range(8)]
        _, r, rules = self.rules(e)
        self.assertIn("baseline-file-set", rules)
        self.assertEqual(r["metrics"]["baseline_new_files"], 6)
        self.assertEqual(r["metrics"]["baseline_deleted_files"], 8)

    def test_no_baseline_warns_never_clean_pass(self):
        # v1.2.0: absent baseline is missing evidence, like absent
        # diff/mutants/declared/assertions (was: silent clean PASS)
        e = base(); del e["baseline"]
        proc, r, rules = self.rules(e)
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("missing-baseline-evidence", rules)
        self.assertIn("missing-baseline-evidence", r["skipped_checks"])


class TestSchemaHostile(Runner, unittest.TestCase):
    def test_unknown_top_field(self):
        e = base(); e["surprise"] = 1
        _, _, rules = self.rules(e)
        self.assertIn("schema-validation", rules)

    def test_bool_is_not_int(self):
        e = base(); e["files"][0]["executable_lines"] = True
        _, _, rules = self.rules(e)
        self.assertIn("schema-validation", rules)

    def test_float_count_rejected(self):
        e = base(); e["files"][0]["executable_lines"] = 200.5
        _, _, rules = self.rules(e)
        self.assertIn("schema-validation", rules)

    def test_null_files(self):
        e = base(); e["files"] = None
        _, _, rules = self.rules(e)
        self.assertIn("schema-validation", rules)

    def test_null_excluded(self):
        e = base(); e["excluded_files"] = None
        _, _, rules = self.rules(e)
        self.assertIn("schema-validation", rules)

    def test_duplicate_path_case(self):
        e = base(); dup = copy.deepcopy(e["files"][0])
        dup["path"] = "SRC/AUTH.PY"
        e["files"].append(dup)
        _, _, rules = self.rules(e)
        self.assertIn("duplicate-file", rules)

    def test_duplicate_path_backslash(self):
        e = base(); dup = copy.deepcopy(e["files"][0])
        dup["path"] = "src\\auth.py"
        e["files"].append(dup)
        _, _, rules = self.rules(e)
        self.assertIn("duplicate-file", rules)

    def test_duplicate_path_dot(self):
        e = base(); dup = copy.deepcopy(e["files"][0])
        dup["path"] = "./src/./auth.py"
        e["files"].append(dup)
        _, _, rules = self.rules(e)
        self.assertIn("duplicate-file", rules)

    def test_duplicate_path_whitespace(self):
        e = base(); dup = copy.deepcopy(e["files"][0])
        dup["path"] = " src/auth.py "
        e["files"].append(dup)
        _, _, rules = self.rules(e)
        self.assertIn("duplicate-file", rules)

    def test_hostile_magnitude_cap(self):
        e = base(); e["files"][0]["executable_lines"] = 10 ** 12
        _, _, rules = self.rules(e)
        self.assertIn("plausibility-cap", rules)

    def test_duplicate_json_keys_exit2(self):
        proc, _ = self.run_gate(None, raw='{"a":1,"a":2}')
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

    def test_nan_exit2(self):
        proc, _ = self.run_gate(None, raw='{"generated_at":"2026-12-20T10:00:00Z","x":NaN}')
        self.assertEqual(proc.returncode, 2)

    def test_huge_float_exit2(self):
        proc, _ = self.run_gate(None, raw='{"x":1e999}')
        self.assertEqual(proc.returncode, 2)

    def test_huge_int_exit2(self):
        proc, _ = self.run_gate(None, raw='{"x":' + "9" * 5000 + '}')
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

    def test_invalid_utf8_exit2(self):
        proc, _ = self.run_gate(None, raw=b'{"x":"\xff\xfe"}')
        self.assertEqual(proc.returncode, 2)

    def test_lone_surrogate_exit2(self):
        proc, _ = self.run_gate(None, raw='{"x":"\\ud800"}')
        self.assertEqual(proc.returncode, 2)

    def test_deep_nesting_exit2(self):
        raw = '{"x":' + "[" * 150 + "]" * 150 + '}'
        proc, _ = self.run_gate(None, raw=raw)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

    def test_oversize_exit2(self):
        raw = '{"x":"' + "a" * (25 * 1024 * 1024) + '"}'
        proc, _ = self.run_gate(None, raw=raw)
        self.assertEqual(proc.returncode, 2)

    def test_not_object_exit2(self):
        proc, _ = self.run_gate(None, raw='[1,2,3]')
        self.assertEqual(proc.returncode, 2)

    def test_missing_generated_at_exit2(self):
        e = base(); del e["generated_at"]
        proc, _ = self.run_gate(e)
        self.assertEqual(proc.returncode, 2)

    def test_naive_generated_at_exit2(self):
        e = base(); e["generated_at"] = "2026-12-20T10:00:00"
        proc, _ = self.run_gate(e)
        self.assertEqual(proc.returncode, 2)

    def test_naive_now_exit2(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "e.json"; p.write_text(json.dumps(base()))
            proc = subprocess.run([sys.executable, str(SCRIPT), "check",
                                   str(p), "--now", "2026-12-20T12:00:00"],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2)

    def test_stale_fails(self):
        e = base(); e["generated_at"] = "2026-12-01T10:00:00Z"
        _, _, rules = self.rules(e)
        self.assertIn("stale-export", rules)

    def test_future_fails(self):
        e = base(); e["generated_at"] = "2026-12-25T10:00:00Z"
        _, _, rules = self.rules(e)
        self.assertIn("future-export", rules)

    def test_bad_schema_version(self):
        e = base(); e["schema_version"] = 2
        _, _, rules = self.rules(e)
        self.assertIn("schema-validation", rules)


class TestPolicyWaivers(Runner, unittest.TestCase):
    def test_policy_weakening_clamped_and_fails(self):
        e = base(); e["files"][0]["covered_lines"] = 110  # 0.55
        _, r, rules = self.rules(e, policy={"min_line_coverage": 0.1,
                                            "waivers": []})
        self.assertIn("policy-weakening", rules)

    def test_policy_file_unknown_field_exit2_no_echo(self):
        proc, _ = self.run_gate(base(), policy={"secret_field_xyz": 1})
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("secret_field_xyz", proc.stderr)

    def test_policy_file_bad_type_exit2(self):
        proc, _ = self.run_gate(base(), policy={"min_line_coverage": "low"})
        self.assertEqual(proc.returncode, 2)

    def test_embedded_unknown_policy_field(self):
        e = base(); e["policy"] = {"bogus_key": 1}
        _, _, rules = self.rules(e)
        self.assertIn("schema-validation", rules)

    def test_stricter_policy_applies(self):
        _, _, rules = self.rules(base(), policy={
            "min_line_coverage": 0.99, "waivers": []})
        self.assertIn("line-coverage", rules)

    def _waiver(self, **over):
        w = {"rule": "file-coverage", "subject": "src/auth.py",
             "requester": "Emma Blair", "approver": "Noah Cohen",
             "reason": "Auth refactor in flight, coverage restored in "
                       "follow-up change next sprint",
             "expires_at": "2027-01-15T00:00:00Z"}
        w.update(over)
        return w

    def _failing_critical(self):
        e = base(); e["files"][0]["covered_lines"] = 170  # 0.85 < 0.9
        # keep other aggregates above floors / declared consistent-ish:
        del e["declared_metrics"]; del e["baseline"]
        e["diff"]["files"][0]["changed_covered_lines"] = 19
        return e

    def test_valid_waiver(self):
        e = self._failing_critical()
        # criticality micro: (170+291)/500=0.922 ok; line micro ok
        _, r, _ = self.rules(e, policy={"waivers": [self._waiver()]})
        # missing declared warning may coexist; waived verdict wins
        self.assertEqual(r["verdict"], "PASS_WITH_WAIVERS")
        self.assertEqual(r["waived"], 1)
        self.assertEqual(len(r["waivers_applied"]), 1)

    def test_waiver_exit_code_1(self):
        e = self._failing_critical()
        proc, _, _ = self.rules(e, policy={"waivers": [self._waiver()]})
        self.assertEqual(proc.returncode, 1)

    def test_self_approval_rejected(self):
        e = self._failing_critical()
        _, _, rules = self.rules(e, policy={"waivers": [
            self._waiver(approver="Emma Blair")]})
        self.assertIn("invalid-waiver", rules)

    def test_self_approval_initials(self):
        e = self._failing_critical()
        _, _, rules = self.rules(e, policy={"waivers": [
            self._waiver(requester="Blair E.", approver="E. Blair")]})
        self.assertIn("invalid-waiver", rules)

    def test_self_approval_accent_case(self):
        e = self._failing_critical()
        _, _, rules = self.rules(e, policy={"waivers": [
            self._waiver(requester="Émma Blair", approver="emma blair")]})
        self.assertIn("invalid-waiver", rules)

    def test_integrity_rule_unwaivable(self):
        e = base(); e["declared_metrics"]["line_coverage"] = 0.99
        _, r, rules = self.rules(e, policy={"waivers": [self._waiver(
            rule="declared-metric-mismatch", subject="global")]})
        self.assertIn("invalid-waiver", rules)
        self.assertEqual(r["verdict"], "FAIL")

    def test_expired_waiver(self):
        e = self._failing_critical()
        _, _, rules = self.rules(e, policy={"waivers": [
            self._waiver(expires_at="2026-12-01T00:00:00Z")]})
        self.assertIn("invalid-waiver", rules)

    def test_overlong_waiver(self):
        e = self._failing_critical()
        _, _, rules = self.rules(e, policy={"waivers": [
            self._waiver(expires_at="2028-01-01T00:00:00Z")]})
        self.assertIn("invalid-waiver", rules)

    def test_filler_waiver_reason(self):
        e = self._failing_critical()
        _, _, rules = self.rules(e, policy={"waivers": [
            self._waiver(reason="temporary")]})
        self.assertIn("invalid-waiver", rules)

    def test_unknown_waiver_rule(self):
        e = self._failing_critical()
        _, _, rules = self.rules(e, policy={"waivers": [
            self._waiver(rule="not-a-rule")]})
        self.assertIn("invalid-waiver", rules)

    def test_wildcard_only_global(self):
        e = self._failing_critical()
        _, r, _ = self.rules(e, policy={"waivers": [
            self._waiver(subject="*")]})
        self.assertEqual(r["waived"], 0)
        self.assertEqual(r["verdict"], "FAIL")

    def test_unused_waiver_warns(self):
        _, r, rules = self.rules(base(), policy={"waivers": [self._waiver()]})
        self.assertIn("invalid-waiver", rules)
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")


class TestMaskedFingerprint(Runner, unittest.TestCase):
    def test_masked_hides_paths_ids(self):
        e = base(); e["files"][0]["covered_lines"] = 100
        proc, r = self.run_gate(e, "--masked")
        blob = json.dumps(r)
        self.assertNotIn("src/auth.py", blob)
        self.assertNotIn("mut-001", blob)
        self.assertNotIn("test-001", blob)
        self.assertNotIn("ci-exporter", blob)
        self.assertEqual(r["fingerprint"], "masked")
        self.assertEqual(r["verdict"], "FAIL")

    def test_masked_dotted_path(self):
        e = base()
        e["files"][0]["path"] = "src.auth.module.py"
        for m in e["mutants"]:
            if m["path"] == "src/auth.py":
                m["path"] = "src.auth.module.py"
        e["diff"]["files"][0]["path"] = "src.auth.module.py"
        e["baseline"]["files"][0]["path"] = "src.auth.module.py"
        e["files"][0]["covered_lines"] = 100
        proc, r = self.run_gate(e, "--masked")
        self.assertNotIn("src.auth.module.py", json.dumps(r))
        self.assertNotIn("src.auth", json.dumps(r))

    def test_masked_structural_word_path(self):
        e = base()
        e["files"][0]["path"] = "verdict"
        for m in e["mutants"]:
            if m["path"] == "src/auth.py":
                m["path"] = "verdict"
        e["diff"]["files"][0]["path"] = "verdict"
        e["baseline"]["files"][0]["path"] = "verdict"
        e["files"][0]["covered_lines"] = 100
        proc, r = self.run_gate(e, "--masked")
        self.assertIn("verdict", r)  # structural key intact
        self.assertEqual(r["verdict"], "FAIL")
        subjects = [f["subject"] for f in r["findings"]]
        self.assertNotIn("verdict", subjects)

    def test_masked_unknown_field_name(self):
        e = base(); e["my_secret_field_name"] = 1
        proc, r = self.run_gate(e, "--masked")
        self.assertNotIn("my_secret_field_name", json.dumps(r))

    def test_masked_waiver_people(self):
        e = base(); e["files"][0]["covered_lines"] = 170
        del e["declared_metrics"]; del e["baseline"]
        w = {"rule": "file-coverage", "subject": "src/auth.py",
             "requester": "Emma Blair", "approver": "Noah Cohen",
             "reason": "Auth refactor in flight, coverage restored in "
                       "follow-up change next sprint",
             "expires_at": "2027-01-15T00:00:00Z"}
        proc, r = self.run_gate(e, "--masked", policy={"waivers": [w]})
        blob = json.dumps(r)
        self.assertNotIn("Emma Blair", blob)
        self.assertNotIn("Noah Cohen", blob)
        self.assertNotIn("follow-up change", blob)

    def test_fingerprint_order_insensitive(self):
        e1 = base()
        e2 = base()
        e2["files"] = list(reversed(e2["files"]))
        e2["mutants"] = list(reversed(e2["mutants"]))
        e2["tests"] = list(reversed(e2["tests"]))
        e2["excluded_files"] = list(reversed(e2["excluded_files"]))
        _, r1, _ = self.rules(e1)
        _, r2, _ = self.rules(e2)
        self.assertEqual(r1["fingerprint"], r2["fingerprint"])

    def test_fingerprint_changes_with_data(self):
        e = base(); e["files"][0]["covered_lines"] = 195
        _, r1, _ = self.rules(base())
        _, r2, _ = self.rules(e)
        self.assertNotEqual(r1["fingerprint"], r2["fingerprint"])

    def test_fingerprint_int_float_distinguished(self):
        a = guard.fingerprint({"x": 1}, {}, {})
        b = guard.fingerprint({"x": 1.0}, {}, {})
        self.assertNotEqual(a, b)

    def test_deterministic_output(self):
        _, r1, _ = self.rules(copy.deepcopy(BREAKING))
        _, r2, _ = self.rules(copy.deepcopy(BREAKING))
        self.assertEqual(json.dumps(r1, sort_keys=True),
                         json.dumps(r2, sort_keys=True))

    def test_remediation_critical_first(self):
        _, r, _ = self.rules(copy.deepcopy(BREAKING))
        self.assertIn("critical", r["remediation"][0])


class TestUnits(unittest.TestCase):
    def test_normalize_path(self):
        self.assertEqual(guard.normalize_path("./SRC\\Auth.py "),
                         "src/auth.py")

    def test_persons_match_variants(self):
        self.assertTrue(guard.persons_match("Emma Blair", "emma blair"))
        self.assertTrue(guard.persons_match("Blair E.", "Emma Blair"))
        self.assertFalse(guard.persons_match("Emma Blair", "Noah Cohen"))
        self.assertFalse(guard.persons_match("Ann Lee", "Anna Lee"))

    def test_substantive(self):
        self.assertFalse(guard.substantive("legacy"))
        self.assertFalse(guard.substantive("word " * 20))
        self.assertTrue(guard.substantive(
            "Vendored library pinned by checksum and covered upstream"))


# ---------- generated parametrized tests (individual methods) ----------
def _add(cls, name, fn):
    setattr(cls, name, fn)


class TestGenerated(Runner, unittest.TestCase):
    pass


# every policy key: weakening past hard bound is reported
for _key, (_default, _bound, _direction) in guard.POLICY_SPEC.items():
    def _make(key=_key, bound=_bound, direction=_direction):
        def test(self):
            bad = bound - 0.01 if direction == "min" else bound + 1
            if isinstance(bound, float) and direction == "max":
                bad = bound + 0.01
            _, _, rules = self.rules(base(), policy={key: bad,
                                                     "waivers": []})
            self.assertIn("policy-weakening", rules)
        return test
    _add(TestGenerated, f"test_policy_weakening_{_key}", _make())

# unknown fields at every level
_UNKNOWN_SPOTS = [
    ("top", lambda e: e.update({"zzz_unknown": 1})),
    ("file", lambda e: e["files"][0].update({"zzz_unknown": 1})),
    ("diff", lambda e: e["diff"].update({"zzz_unknown": 1})),
    ("diff_file", lambda e: e["diff"]["files"][0].update({"zzz_unknown": 1})),
    ("mutant", lambda e: e["mutants"][0].update({"zzz_unknown": 1})),
    ("excluded", lambda e: e["excluded_files"][0].update({"zzz_unknown": 1})),
    ("test", lambda e: e["tests"][0].update({"zzz_unknown": 1})),
    ("declared", lambda e: e["declared_metrics"].update({"zzz_unknown": 1})),
    ("baseline", lambda e: e["baseline"].update({"zzz_unknown": 1})),
    ("baseline_file",
     lambda e: e["baseline"]["files"][0].update({"zzz_unknown": 1})),
]
for _name, _fn in _UNKNOWN_SPOTS:
    def _make(fn=_fn):
        def test(self):
            e = base(); fn(e)
            _, _, rules = self.rules(e)
            self.assertIn("schema-validation", rules)
        return test
    _add(TestGenerated, f"test_unknown_field_{_name}", _make())

# bad enum values
_ENUM_SPOTS = [
    ("criticality", lambda e: e["files"][0].update(criticality="urgent")),
    ("mutant_status", lambda e: e["mutants"][0].update(status="dead")),
    ("test_status", lambda e: e["tests"][0].update(status="error")),
    ("exclusion_category",
     lambda e: e["excluded_files"][0].update(reason_category="meh")),
    ("excluded_criticality",
     lambda e: e["excluded_files"][0].update(criticality="urgent")),
]
for _name, _fn in _ENUM_SPOTS:
    def _make(fn=_fn):
        def test(self):
            e = base(); fn(e)
            _, _, rules = self.rules(e)
            self.assertIn("schema-validation", rules)
        return test
    _add(TestGenerated, f"test_bad_enum_{_name}", _make())

# wrong types for counts
for _field in ("executable_lines", "covered_lines", "branches_total",
               "functions_total"):
    for _bad_name, _bad in (("str", "many"), ("bool", True),
                            ("float", 1.5), ("list", [1])):
        def _make(field=_field, bad=_bad):
            def test(self):
                e = base(); e["files"][0][field] = bad
                _, _, rules = self.rules(e)
                self.assertIn("schema-validation", rules)
            return test
        _add(TestGenerated, f"test_type_{_field}_{_bad_name}", _make())

# filler justifications rejected for exclusions
for _i, _filler in enumerate(sorted(guard.FILLER_PHRASES)[:25]):
    def _make(filler=_filler):
        def test(self):
            e = base(); e["excluded_files"][0]["justification"] = filler
            _, _, rules = self.rules(e)
            self.assertIn("exclusion-justification", rules)
        return test
    _add(TestGenerated, f"test_filler_exclusion_{_i}", _make())

# identity folding pairs (same person)
_SAME = [("Emma Blair", "EMMA BLAIR"), ("Emma Blair", "Blair, Emma"),
         ("E. Blair", "Emma Blair"), ("Blair E.", "E. Blair"),
         ("José Ruiz", "Jose Ruiz"), ("Emma Blair", "Emma  Blair"),
         ("Emma Blair", "Emma-Blair"), ("Аnna Lee", "Anna Lee")]
for _i, (_a, _b) in enumerate(_SAME):
    def _make(a=_a, b=_b):
        def test(self):
            self.assertTrue(guard.persons_match(a, b))
        return test
    _add(TestGenerated, f"test_identity_same_{_i}", _make())

_DIFF_PEOPLE = [("Emma Blair", "Noah Cohen"), ("Ann Lee", "Anna Lee"),
                ("Chris Park", "Christopher Park"),
                ("Emma Blair", "Emma Cohen"), ("", "Emma Blair")]
for _i, (_a, _b) in enumerate(_DIFF_PEOPLE):
    def _make(a=_a, b=_b):
        def test(self):
            self.assertFalse(guard.persons_match(a, b))
        return test
    _add(TestGenerated, f"test_identity_diff_{_i}", _make())

# declared metric lies, one per field
for _field in ("line_coverage", "branch_coverage", "function_coverage",
               "diff_coverage", "mutation_score",
               "effective_mutation_score"):
    def _make(field=_field):
        def test(self):
            e = base(); e["declared_metrics"][field] = 0.01
            _, _, rules = self.rules(e)
            self.assertIn("declared-metric-mismatch", rules)
        return test
    _add(TestGenerated, f"test_declared_lie_{_field}", _make())

for _field in ("tests_total", "tests_passed", "tests_failed",
               "tests_skipped"):
    def _make(field=_field):
        def test(self):
            e = base(); e["declared_metrics"][field] = 12345
            _, _, rules = self.rules(e)
            self.assertIn("declared-metric-mismatch", rules)
        return test
    _add(TestGenerated, f"test_declared_count_lie_{_field}", _make())

# mutant status accounting: converting all killed to X never raises score
for _status in ("survived", "timeout", "no_coverage", "compile_error",
                "runtime_error", "ignored"):
    def _make(status=_status):
        def test(self):
            e = base()
            for m in e["mutants"]:
                if m["status"] == "killed":
                    m["status"] = status
                    if status == "ignored":
                        m["justification"] = ("Equivalent mutant verified "
                                              "manually against the spec")
            _, r, _ = self.rules(e)
            score = r["metrics"]["mutation_score"]
            self.assertTrue(score is None or score < 0.1)
        return test
    _add(TestGenerated, f"test_all_killed_to_{_status}", _make())

# explain works for every documented rule
for _rule in sorted(guard.RULE_DESCRIPTIONS):
    def _make(rule=_rule):
        def test(self):
            proc = subprocess.run([sys.executable, str(SCRIPT), "explain",
                                   rule], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0)
            self.assertIn(rule, proc.stdout)
        return test
    _add(TestGenerated, "test_explain_" + _rule.replace("-", "_"), _make())

# masked report never leaks any healthy path/id
for _i, _secret in enumerate(
        [f["path"] for f in HEALTHY["files"]] +
        [m["id"] for m in HEALTHY["mutants"][:5]] +
        [t["id"] for t in HEALTHY["tests"][:5]] +
        [x["path"] for x in HEALTHY["excluded_files"]]):
    def _make(secret=_secret):
        def test(self):
            e = base(); e["files"][0]["covered_lines"] = 100
            proc, r = self.run_gate(e, "--masked")
            self.assertNotIn(secret, json.dumps(r))
        return test
    _add(TestGenerated, f"test_masked_no_leak_{_i}", _make())


if __name__ == "__main__":
    unittest.main()


class TestHardening(Runner, unittest.TestCase):
    def test_masked_environment(self):
        e = base(); e["environment"] = "secret-env-name-xyz"
        proc, r = self.run_gate(e, "--masked")
        self.assertNotIn("secret-env-name-xyz", json.dumps(r))

    def test_branch_zero_totals_warn(self):
        e = base()
        for f in e["files"]:
            f["branches_total"] = 0; f["branches_covered"] = 0
        del e["declared_metrics"]["branch_coverage"]
        _, _, rules = self.rules(e)
        self.assertIn("missing-branch-evidence", rules)

    def test_diff_zero_executable_warns(self):
        e = base()
        for d in e["diff"]["files"]:
            d["changed_executable_lines"] = 0
            d["changed_covered_lines"] = 0
        del e["declared_metrics"]["diff_coverage"]
        _, _, rules = self.rules(e)
        self.assertIn("missing-diff-evidence", rules)

    def test_partial_assertion_evidence_warns(self):
        # v1.1.0: partial assertion evidence below the floor fails
        e = base()
        for t in e["tests"][3:]:
            t["assertions"] = None
        _, r, rules = self.rules(e)
        self.assertIn("partial-assertion-evidence", rules)
        self.assertEqual(r["verdict"], "FAIL")

    def test_masked_short_path_not_corrupting(self):
        e = base()
        e["files"][0]["path"] = "a"
        for m in e["mutants"]:
            if m["path"] == "src/auth.py":
                m["path"] = "a"
        e["diff"]["files"][0]["path"] = "a"
        e["baseline"]["files"][0]["path"] = "a"
        e["files"][0]["covered_lines"] = 100
        proc, r = self.run_gate(e, "--masked")
        self.assertEqual(r["verdict"], "FAIL")
        subjects = [f["subject"] for f in r["findings"]]
        self.assertNotIn("a", subjects)


# ---------- v1.1.0 regression tests (independent review round 1) ----------
GEN_JUST = ("Generated by the protobuf compiler from the checked-in "
            "schema and regenerated on every CI build")


def _gen_file(path="src/gen.py", exe=100, crit="normal", evidence=True):
    return {"path": path, "criticality": crit, "generated": True,
            "generated_evidence": evidence,
            "generated_justification": GEN_JUST if evidence else None,
            "executable_lines": exe, "covered_lines": 0,
            "branches_total": None, "branches_covered": None,
            "functions_total": None, "functions_covered": None}


class TestReviewRound1(Runner, unittest.TestCase):
    # 1. generated files need evidence; combined unmeasured cap
    def test_critical_generated_uncovered_fails(self):
        e = base(); e["files"].append(_gen_file(exe=400, crit="critical",
                                                evidence=False))
        _, r, rules = self.rules(e)
        self.assertEqual(r["verdict"], "FAIL")
        self.assertIn("generated-critical-file", rules)
        self.assertIn("generated-evidence", rules)

    def test_critical_generated_with_evidence_still_fails(self):
        e = base(); e["files"].append(_gen_file(exe=100, crit="critical"))
        _, _, rules = self.rules(e)
        self.assertIn("generated-critical-file", rules)
        self.assertNotIn("generated-evidence", rules)

    def test_generated_without_justification_fails(self):
        e = base(); f = _gen_file(); f["generated_justification"] = "generated"
        e["files"].append(f)
        _, _, rules = self.rules(e)
        self.assertIn("generated-evidence", rules)

    def test_small_generated_with_evidence_passes(self):
        e = base(); e["files"].append(_gen_file(exe=100))
        proc, r, _ = self.rules(e)
        self.assertEqual(r["verdict"], "PASS")
        self.assertEqual(proc.returncode, 0)

    def test_combined_unmeasured_share_fails(self):
        e = base(); e["files"].append(_gen_file(exe=500))
        e["excluded_files"].append({
            "path": "vendor/more.py", "executable_lines": 250,
            "criticality": "low", "reason_category": "vendor",
            "justification": "Vendored upstream code pinned by checksum "
                             "and covered by the upstream test suite",
            "generated_evidence": False})
        _, r, rules = self.rules(e)
        self.assertIn("unmeasured-share", rules)
        self.assertNotIn("generated-share", rules)
        self.assertNotIn("exclusion-share", rules)
        self.assertEqual(r["verdict"], "FAIL")

    # 2. policy weaker than defaults is never a silent clean PASS
    def test_embedded_policy_weakening_fails_unpinned(self):
        e = base(); e["policy"] = {"min_line_coverage": 0.678}
        _, r, rules = self.rules(e)
        self.assertIn("policy-weakening", rules)
        self.assertEqual(r["verdict"], "FAIL")
        msgs = [f["message"] for f in r["findings"]
                if f["rule"] == "policy-weakening"]
        self.assertTrue(any("min_line_coverage" in m for m in msgs))

    def test_embedded_policy_weakening_warns_beside_policy_file(self):
        e = base(); e["policy"] = {"min_line_coverage": 0.678}
        _, r, rules = self.rules(e, policy={})
        self.assertIn("policy-weakening", rules)
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")
        self.assertEqual(r["policy_source"], "file+embedded")

    def test_policy_file_weaker_than_default_warns(self):
        _, r, rules = self.rules(base(), policy={"min_line_coverage": 0.7,
                                                 "waivers": []})
        self.assertIn("policy-weakening", rules)
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")

    def test_embedded_stricter_policy_still_passes(self):
        e = base(); e["policy"] = {"min_line_coverage": 0.9}
        _, r, _ = self.rules(e)
        self.assertEqual(r["verdict"], "PASS")

    def test_embedded_waivers_merged_warn(self):
        e = base(); e["files"][0]["covered_lines"] = 170
        del e["declared_metrics"]; del e["baseline"]
        w = {"rule": "file-coverage", "subject": "src/auth.py",
             "requester": "Emma Blair", "approver": "Noah Cohen",
             "reason": "Auth refactor in flight, coverage restored in "
                       "follow-up change next sprint",
             "expires_at": "2027-01-15T00:00:00Z"}
        e["policy"] = {"waivers": [w]}
        _, r, rules = self.rules(e, policy={})
        self.assertIn("embedded-policy-waivers", rules)
        self.assertEqual(r["verdict"], "PASS_WITH_WAIVERS")

    # 3. xfail cap + assertion evidence floors
    def test_xfail_flood_fails(self):
        e = base()
        for t in e["tests"][:27]:
            t["status"] = "xfail"
        del e["declared_metrics"]["tests_passed"]
        _, r, rules = self.rules(e)
        self.assertIn("xfail-share", rules)
        self.assertEqual(r["verdict"], "FAIL")

    def test_assertions_all_null_warns(self):
        e = base()
        for t in e["tests"]:
            t["assertions"] = None
        _, r, rules = self.rules(e)
        self.assertIn("missing-assertion-evidence", rules)
        self.assertNotEqual(r["verdict"], "PASS")

    def test_assertions_half_null_fails(self):
        e = base()
        for t in e["tests"][15:]:
            t["assertions"] = None
        _, r, rules = self.rules(e)
        self.assertIn("partial-assertion-evidence", rules)
        self.assertEqual(r["verdict"], "FAIL")

    # 4. mutant dilution
    def test_killed_mutants_on_generated_do_not_dilute(self):
        e = base(); e["files"].append(_gen_file(exe=200))
        n = 0
        for m in e["mutants"]:
            if m["status"] == "killed" and n < 15 and \
                    m["path"] not in ("src/auth.py", "src/payments.py"):
                m["status"] = "survived"; n += 1
        e["mutants"] += [{"id": f"gen-mut-{i}", "path": "src/gen.py",
                          "operator": "arithmetic", "status": "killed"}
                         for i in range(200)]
        del e["declared_metrics"]["mutation_score"]
        del e["declared_metrics"]["effective_mutation_score"]
        _, r, rules = self.rules(e)
        self.assertIn("ineligible-mutants", rules)
        self.assertIn("mutation-score", rules)
        self.assertEqual(r["metrics"]["mutants_excluded_from_scoring"], 200)
        self.assertEqual(r["verdict"], "FAIL")

    def test_identical_killed_mutants_density_fails(self):
        e = base()
        e["mutants"] += [{"id": f"dup-mut-{i}", "path": "src/util.py",
                          "operator": "arithmetic", "status": "killed"}
                         for i in range(200)]
        del e["declared_metrics"]["mutation_score"]
        del e["declared_metrics"]["effective_mutation_score"]
        _, _, rules = self.rules(e)
        self.assertIn("mutant-density", rules)

    def test_duplicate_mutant_location_fails(self):
        e = base()
        for m in e["mutants"][:2]:
            m["path"] = "src/util.py"; m["operator"] = "arithmetic"
            m["line"] = 42; m["column"] = 3
        _, _, rules = self.rules(e)
        self.assertIn("duplicate-mutant", rules)

    def test_distinct_mutant_lines_pass(self):
        e = base()
        for i, m in enumerate(e["mutants"]):
            m["line"] = i + 1; m["column"] = 1
        _, r, rules = self.rules(e)
        self.assertNotIn("duplicate-mutant", rules)
        self.assertEqual(r["verdict"], "PASS")

    def test_mutants_on_zero_executable_warn(self):
        e = base()
        e["files"].append({"path": "src/empty.py", "criticality": "low",
                           "generated": False, "executable_lines": 0,
                           "covered_lines": 0, "branches_total": 0,
                           "branches_covered": 0, "functions_total": 0,
                           "functions_covered": 0})
        e["mutants"] += [{"id": f"z-{i}", "path": "src/empty.py",
                          "operator": "arithmetic", "status": "killed"}
                         for i in range(2)]
        _, _, rules = self.rules(e)
        self.assertIn("ineligible-mutants", rules)

    # 5. combined non-killed / inconclusive caps
    def test_combined_non_killed_share_fails(self):
        e = base()
        # 55% killed; every individual share at/under its cap
        plan = (["killed"] * 55 + ["timeout"] * 10 + ["no_coverage"] * 20
                + ["ignored"] * 5 + ["compile_error"] * 5
                + ["runtime_error"] * 5 + ["survived"] * 5)
        paths = [f["path"] for f in e["files"]]
        ops = ["arithmetic", "conditional", "return-value", "boundary"]
        e["mutants"] = []
        for i, st in enumerate(plan):
            m = {"id": f"m-{i}", "path": paths[i % len(paths)],
                 "operator": ops[i % len(ops)], "status": st}
            if st == "ignored":
                m["justification"] = ("Equivalent mutant verified manually "
                                      "against specification section four")
            if st == "survived":
                m["path"] = "src/util.py"
            if st == "no_coverage":
                m["path"] = ["src/util.py", "src/report.py",
                             "src/legacy.py"][i % 3]
            e["mutants"].append(m)
        del e["declared_metrics"]["mutation_score"]
        del e["declared_metrics"]["effective_mutation_score"]
        del e["baseline"]["mutation_score"]
        _, r, rules = self.rules(e)
        self.assertIn("non-killed-share", rules)
        self.assertIn("inconclusive-mutant-share", rules)
        self.assertNotIn("timeout-share", rules)
        self.assertNotIn("no-coverage-share", rules)
        self.assertEqual(r["verdict"], "FAIL")

    # 6. diff cross-checks
    def test_diff_changed_exceeds_file_fails(self):
        e = base(); e["diff"]["files"][0]["changed_executable_lines"] = 100000
        e["diff"]["files"][0]["changed_covered_lines"] = 100000
        _, _, rules = self.rules(e)
        self.assertIn("diff-inconsistency", rules)

    def test_diff_covered_exceeds_file_covered_fails(self):
        e = base()
        e["diff"]["files"][0]["changed_executable_lines"] = 200
        e["diff"]["files"][0]["changed_covered_lines"] = 199
        _, _, rules = self.rules(e)
        self.assertIn("diff-inconsistency", rules)

    def test_diff_only_on_generated_unchecked(self):
        e = base(); e["files"].append(_gen_file(exe=100))
        e["diff"] = {"changed_files_total": 1, "files": [
            {"path": "src/gen.py", "changed_executable_lines": 50,
             "changed_covered_lines": 50}]}
        del e["declared_metrics"]["diff_coverage"]
        _, r, rules = self.rules(e)
        self.assertIn("diff-ineligible-entries", rules)
        self.assertIsNone(r["metrics"]["diff_coverage"])
        self.assertNotEqual(r["verdict"], "PASS")

    # 7. line-weighted branch/function evidence + plausibility
    def test_huge_file_branch_null_fails_line_weighted(self):
        e = base(); del e["declared_metrics"]
        e["files"].append({"path": "src/huge.py", "criticality": "normal",
                           "generated": False, "executable_lines": 5000,
                           "covered_lines": 4900, "branches_total": None,
                           "branches_covered": None,
                           "functions_total": 500, "functions_covered": 490})
        _, r, rules = self.rules(e)
        self.assertIn("partial-branch-evidence", rules)
        self.assertLess(r["metrics"]["branch_evidence_rate"], 0.5)

    def test_branch_one_of_one_everywhere_implausible(self):
        e = base()
        for f in e["files"]:
            f["branches_total"] = 1; f["branches_covered"] = 1
        del e["declared_metrics"]["branch_coverage"]
        _, r, rules = self.rules(e)
        self.assertIn("implausible-branch-evidence", rules)
        self.assertEqual(r["verdict"], "FAIL")

    def test_function_one_on_huge_file_implausible(self):
        e = base(); del e["declared_metrics"]; del e["baseline"]
        f = e["files"][1]
        f.update(executable_lines=1000, covered_lines=970,
                 branches_total=200, branches_covered=190,
                 functions_total=1, functions_covered=1)
        _, _, rules = self.rules(e)
        self.assertIn("implausible-function-evidence", rules)

    # 8. baseline criticality / null coverage / churn / labelling
    def test_criticality_downgrade_vs_baseline_fails(self):
        e = base()
        for bf, f in zip(e["baseline"]["files"], e["files"]):
            bf["criticality"] = f["criticality"]
        e["files"][0]["criticality"] = "normal"
        _, _, rules = self.rules(e)
        self.assertIn("criticality-downgrade", rules)

    def test_baseline_critical_deleted_fails(self):
        e = base()
        e["baseline"]["files"].append(
            {"path": "src/gone.py", "line_coverage": 0.95,
             "criticality": "critical"})
        _, _, rules = self.rules(e)
        self.assertIn("criticality-downgrade", rules)

    def test_baseline_null_coverage_counts_unpaired(self):
        e = base()
        for bf in e["baseline"]["files"][:3]:
            bf["line_coverage"] = None
        _, r, rules = self.rules(e)
        self.assertIn("baseline-file-set", rules)
        self.assertEqual(r["metrics"]["baseline_null_coverage_files"], 3)
        self.assertEqual(r["metrics"]["baseline_paired_files"], 3)
        self.assertEqual(r["verdict"], "FAIL")

    def test_baseline_churn_half_fails(self):
        e = base()
        e["baseline"]["files"] += [
            {"path": f"src/old{i}.py", "line_coverage": 0.9}
            for i in range(6)]
        _, r, rules = self.rules(e)
        self.assertIn("baseline-file-set", rules)
        self.assertEqual(r["verdict"], "FAIL")

    def test_no_important_files_warns(self):
        e = base()
        for f in e["files"]:
            if f["criticality"] in ("critical", "high"):
                f["criticality"] = "normal"
        _, r, rules = self.rules(e)
        self.assertIn("no-important-files", rules)
        self.assertNotEqual(r["verdict"], "PASS")

    # 9. mutation sliver by line weight / important files
    def test_mutants_only_on_smallest_files_fails(self):
        e = base()
        e["mutants"] = [m for m in e["mutants"] if m["path"] in
                        ("src/legacy.py", "src/report.py", "src/util.py")]
        del e["declared_metrics"]["mutation_score"]
        del e["declared_metrics"]["effective_mutation_score"]
        del e["baseline"]["mutation_score"]
        _, r, rules = self.rules(e)
        self.assertIn("partial-mutation-evidence", rules)
        self.assertEqual(r["metrics"]["important_mutation_coverage"], 0.0)
        self.assertEqual(r["verdict"], "FAIL")

    # 10. masked waiver subjects
    def test_masked_unused_waiver_subject(self):
        w = {"rule": "file-coverage", "subject": "secret-subject-xyz",
             "requester": "Emma Blair", "approver": "Noah Cohen",
             "reason": "Auth refactor in flight, coverage restored in "
                       "follow-up change next sprint",
             "expires_at": "2027-01-15T00:00:00Z"}
        proc, r = self.run_gate(base(), "--masked", policy={"waivers": [w]})
        self.assertNotIn("secret-subject-xyz", json.dumps(r))

    def test_masked_case_variant_waiver_subject(self):
        e = base(); e["files"][0]["covered_lines"] = 170
        del e["declared_metrics"]; del e["baseline"]
        w = {"rule": "file-coverage", "subject": "SRC/AUTH.PY",
             "requester": "Emma Blair", "approver": "Noah Cohen",
             "reason": "Auth refactor in flight, coverage restored in "
                       "follow-up change next sprint",
             "expires_at": "2027-01-15T00:00:00Z"}
        proc, r = self.run_gate(e, "--masked", policy={"waivers": [w]})
        blob = json.dumps(r)
        self.assertNotIn("SRC/AUTH.PY", blob)
        self.assertNotIn("src/auth.py", blob)
        self.assertEqual(len(r["waivers_applied"]), 1)

    # 11. masked report at scale is near-linear
    def test_masked_report_scale_performance(self):
        import time
        from datetime import datetime, timezone
        files = [{"path": f"src/mod{i}.py", "criticality": "normal",
                  "generated": False, "executable_lines": 100,
                  "covered_lines": 50, "branches_total": 20,
                  "branches_covered": 10, "functions_total": 10,
                  "functions_covered": 5} for i in range(5000)]
        mutants = [{"id": f"mut-{i}", "path": f"src/mod{i % 5000}.py",
                    "operator": ["arithmetic", "conditional",
                                 "boundary", "return-value"][i % 4],
                    "status": "killed"} for i in range(30000)]
        export = {"schema_version": 1,
                  "generated_at": "2026-12-20T10:00:00Z",
                  "files": files, "mutants": mutants,
                  "tests": [{"id": f"t-{i}", "status": "passed",
                             "duration_ms": 100, "flaky": False,
                             "rerun_count": 0, "assertions": 3}
                            for i in range(30)]}
        gate = guard.Gate(export, None,
                          datetime(2026, 12, 20, 12, tzinfo=timezone.utc))
        report = gate.run()
        self.assertGreaterEqual(len(report["findings"]), 5000)
        start = time.monotonic()
        masked = guard.masked_report(report, gate.sensitive)
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 10.0)
        self.assertNotIn("src/mod4999.py", json.dumps(masked))

    # 12. timestamp overflow is a clean error / finding
    def test_generated_at_overflow_exit2(self):
        for ts in ("9999-12-31T23:00:00-12:00", "0001-01-01T00:00:00+14:00"):
            e = base(); e["generated_at"] = ts
            proc, _ = self.run_gate(e)
            self.assertEqual(proc.returncode, 2, ts)
            self.assertNotIn("Traceback", proc.stderr)

    def test_waiver_expiry_overflow_invalid_not_traceback(self):
        w = {"rule": "file-coverage", "subject": "src/auth.py",
             "requester": "Emma Blair", "approver": "Noah Cohen",
             "reason": "Auth refactor in flight, coverage restored in "
                       "follow-up change next sprint",
             "expires_at": "9999-12-31T23:00:00-12:00"}
        proc, r, rules = self.rules(base(), policy={"waivers": [w]})
        self.assertIn("invalid-waiver", rules)
        self.assertNotIn("Traceback", proc.stderr)

    # 13. self-approval variants
    def test_persons_match_review_variants(self):
        self.assertTrue(guard.persons_match("Emma Blair",
                                            "Emma Jane Blair"))
        self.assertTrue(guard.persons_match("Bob Smith", "Robert Smith"))
        self.assertTrue(guard.persons_match("Emma Blair", "Dr Emma Blair"))
        self.assertTrue(guard.persons_match("Bill Chen", "William Chen"))
        self.assertTrue(guard.persons_match("Liz Chen", "Elizabeth Chen"))
        self.assertTrue(guard.persons_match("Mike Ross", "Michael Ross"))
        self.assertFalse(guard.persons_match("Ann Lee", "Anna Lee"))
        self.assertFalse(guard.persons_match("Chris Park",
                                             "Christopher Park"))
        self.assertFalse(guard.persons_match("Emma Blair", "Jane Blair"))

    def test_self_approval_nickname_waiver_rejected(self):
        e = base(); e["files"][0]["covered_lines"] = 170
        del e["declared_metrics"]; del e["baseline"]
        w = {"rule": "file-coverage", "subject": "src/auth.py",
             "requester": "Bob Smith", "approver": "Robert Smith",
             "reason": "Auth refactor in flight, coverage restored in "
                       "follow-up change next sprint",
             "expires_at": "2027-01-15T00:00:00Z"}
        _, _, rules = self.rules(e, policy={"waivers": [w]})
        self.assertIn("invalid-waiver", rules)

    # 14. duplicate evasion via Unicode / dotdot / whitespace ids
    def test_duplicate_path_unicode_nfc_nfd(self):
        e = base()
        e["files"].append(dict(e["files"][3], path="src/café.py"))
        e["files"].append(dict(e["files"][3], path="src/café.py"))
        _, _, rules = self.rules(e)
        self.assertIn("duplicate-file", rules)

    def test_duplicate_path_dotdot(self):
        e = base()
        e["files"].append(dict(e["files"][3],
                               path="src/../src/util.py"))
        _, _, rules = self.rules(e)
        self.assertIn("duplicate-file", rules)

    def test_duplicate_id_whitespace(self):
        e = base(); e["mutants"][1]["id"] = " " + e["mutants"][0]["id"]
        _, _, rules = self.rules(e)
        self.assertIn("duplicate-id", rules)
        e = base(); e["tests"][1]["id"] = e["tests"][0]["id"] + " "
        _, _, rules = self.rules(e)
        self.assertIn("duplicate-id", rules)

    # 15. schema_version strict int
    def test_schema_version_bool_and_float_rejected(self):
        for bad in (True, 1.0):
            e = base(); e["schema_version"] = bad
            _, _, rules = self.rules(e)
            self.assertIn("schema-validation", rules)

    # 16. rerun flood / zero durations
    def test_rerun_flood_fails(self):
        e = base(); e["tests"][0]["rerun_count"] = 10000
        _, _, rules = self.rules(e)
        self.assertIn("flaky-rate", rules)

    def test_all_zero_durations_warn(self):
        e = base()
        for t in e["tests"]:
            t["duration_ms"] = 0
        _, r, rules = self.rules(e)
        self.assertIn("missing-duration-evidence", rules)
        self.assertNotEqual(r["verdict"], "PASS")

    # 17. waiver expiry exact timedelta (90d23h > 90d)
    def test_waiver_expiry_90d23h_rejected(self):
        w = {"rule": "file-coverage", "subject": "src/auth.py",
             "requester": "Emma Blair", "approver": "Noah Cohen",
             "reason": "Auth refactor in flight, coverage restored in "
                       "follow-up change next sprint",
             "expires_at": "2027-03-21T11:00:00Z"}
        _, _, rules = self.rules(base(), policy={"waivers": [w]})
        self.assertIn("invalid-waiver", rules)

    # 18. fingerprint is informational: exit 0 even on FAIL verdict
    def test_fingerprint_breaking_exit0(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "e.json"
            p.write_text(json.dumps(BREAKING))
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "fingerprint", str(p),
                 "--now", NOW], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(len(proc.stdout.strip()), 64)

    # 19. reported coverage never above 1.0
    def test_branch_coverage_clamped_to_one(self):
        e = base(); e["files"][0]["branches_covered"] = 999
        del e["declared_metrics"]["branch_coverage"]
        _, r, rules = self.rules(e)
        self.assertIn("covered-exceeds-executable", rules)
        self.assertLessEqual(r["metrics"]["branch_coverage"], 1.0)

    def test_policy_template_matches_defaults(self):
        template = json.loads(
            (ROOT / "templates" / "policy-template.json").read_text())
        for key, (default, _bound, _dir) in guard.POLICY_SPEC.items():
            self.assertEqual(template[key], default, key)
        self.assertEqual(template["waivers"], [])

    def test_version_bumped(self):
        self.assertEqual(guard.VERSION, "1.2.1")


# ---------- v1.2.0 regression tests (independent review round 2) ----------
class TestReviewRound2(Runner, unittest.TestCase):
    def _text(self, export):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "e.json"
            p.write_text(json.dumps(export))
            return subprocess.run(
                [sys.executable, str(SCRIPT), "check", str(p),
                 "--now", NOW], capture_output=True, text=True)

    def _dilution_repro(self, with_baseline=False):
        """Token critical + relabelled payments + dilution file.

        src/auth.py shrunk to 10/10 critical, src/payments.py relabelled
        low at 180/300 (60%), a 10,000-line 100%-covered normal file
        with 80 killed mutants appended, declared metrics recomputed
        exactly. Important share = 260/11010 = 2.36%.
        """
        e = base()
        auth, payments = e["files"][0], e["files"][1]
        auth.update(executable_lines=10, covered_lines=10,
                    branches_total=2, branches_covered=2,
                    functions_total=1, functions_covered=1)
        payments.update(criticality="low", covered_lines=180)
        e["files"].append(
            {"path": "src/huge.py", "criticality": "normal",
             "generated": False, "executable_lines": 10000,
             "covered_lines": 10000, "branches_total": 1000,
             "branches_covered": 1000, "functions_total": 100,
             "functions_covered": 100})
        ops = ["arithmetic", "conditional", "boundary", "return-value"]
        for i in range(80):
            e["mutants"].append(
                {"id": f"huge-{i}", "path": "src/huge.py",
                 "operator": ops[i % 4], "status": "killed",
                 "line": i + 1})
        e["diff"] = {"changed_files_total": 2, "files": [
            d for d in e["diff"]["files"] if d["path"] != "src/auth.py"]}
        files = [f for f in e["files"] if not f["generated"]]
        killed = sum(1 for m in e["mutants"] if m["status"] == "killed")
        scored = sum(1 for m in e["mutants"]
                     if m["status"] in ("killed", "survived", "timeout"))
        no_cov = sum(1 for m in e["mutants"]
                     if m["status"] == "no_coverage")
        e["declared_metrics"] = {
            "line_coverage": round(
                sum(f["covered_lines"] for f in files) /
                sum(f["executable_lines"] for f in files), 6),
            "branch_coverage": round(
                sum(f["branches_covered"] for f in files) /
                sum(f["branches_total"] for f in files), 6),
            "function_coverage": round(
                sum(f["functions_covered"] for f in files) /
                sum(f["functions_total"] for f in files), 6),
            "diff_coverage": round(
                sum(d["changed_covered_lines"]
                    for d in e["diff"]["files"]) /
                sum(d["changed_executable_lines"]
                    for d in e["diff"]["files"]), 6),
            "mutation_score": round(killed / scored, 6),
            "effective_mutation_score": round(killed / (scored + no_cov), 6),
            "tests_total": len(e["tests"]),
            "tests_passed": sum(1 for t in e["tests"]
                                if t["status"] == "passed"),
            "tests_failed": 0, "tests_skipped": 0}
        if with_baseline:
            # fabricated baseline matching the relabelled candidate
            e["baseline"] = {
                "label": "previous-release",
                "line_coverage": e["declared_metrics"]["line_coverage"],
                "mutation_score": e["declared_metrics"]["mutation_score"],
                "files": [{"path": f["path"],
                           "line_coverage": round(
                               f["covered_lines"] / f["executable_lines"], 6),
                           "criticality": f["criticality"]}
                          for f in files]}
        else:
            del e["baseline"]
        return e

    # 1a. absent baseline = missing evidence, never clean PASS
    def test_missing_baseline_null_warns(self):
        e = base(); e["baseline"] = None
        proc, r, rules = self.rules(e)
        self.assertIn("missing-baseline-evidence", rules)
        self.assertIn("missing-baseline-evidence", r["skipped_checks"])
        self.assertNotEqual(r["verdict"], "PASS")
        self.assertEqual(proc.returncode, 1)

    # 1b. token-important-share + the exact dilution repro
    def test_token_critical_dilution_repro_not_clean_pass(self):
        proc, r, rules = self.rules(self._dilution_repro())
        self.assertNotEqual(r["verdict"], "PASS")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("missing-baseline-evidence", rules)
        self.assertIn("token-important-share", rules)
        self.assertEqual(r["metrics"]["important_executable"], 260)
        self.assertEqual(r["metrics"]["line_executable"], 11010)
        self.assertLess(r["metrics"]["important_share"], 0.05)
        msg = [f["message"] for f in r["findings"]
               if f["rule"] == "token-important-share"][0]
        self.assertIn("260/11010", msg)

    def test_token_important_share_even_with_baseline(self):
        # a fabricated baseline matching the relabel must not restore
        # a clean PASS: the token share itself warns
        proc, r, rules = self.rules(
            self._dilution_repro(with_baseline=True))
        self.assertIn("token-important-share", rules)
        self.assertNotIn("missing-baseline-evidence", rules)
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")
        self.assertEqual(proc.returncode, 1)

    def test_token_important_share_not_on_healthy_or_above_floor(self):
        _, r, rules = self.rules(base())
        self.assertNotIn("token-important-share", rules)
        self.assertEqual(r["metrics"]["important_share"], 0.625)
        e = base()
        e["files"].append(
            {"path": "src/huge.py", "criticality": "normal",
             "generated": False, "executable_lines": 10000,
             "covered_lines": 10000, "branches_total": 1000,
             "branches_covered": 1000, "functions_total": 100,
             "functions_covered": 100})
        _, r, rules = self.rules(e)  # 750/11200 = 6.7% >= 5%
        self.assertNotIn("token-important-share", rules)

    # 2. text report newline/control log injection
    def test_text_environment_newline_forgery_escaped(self):
        e = base()
        e["environment"] = ("prod\nCoverage & Mutation Quality Gate "
                            "— PASS (forged)\r\t\x1b[31m")
        proc = self._text(e)
        lines = proc.stdout.splitlines()
        self.assertEqual(
            lines[0], "Coverage & Mutation Quality Gate — PASS")
        self.assertFalse(any(
            line.startswith("Coverage & Mutation Quality Gate "
                            "— PASS (forged)") for line in lines))
        self.assertIn("\\nCoverage & Mutation Quality Gate",
                      proc.stdout)
        self.assertNotIn("\r", proc.stdout)
        self.assertNotIn("\t", proc.stdout)
        self.assertNotIn("\x1b", proc.stdout)

    def test_text_path_newline_forgery_escaped(self):
        e = base()
        forged = ("src/util.py\nCoverage & Mutation Quality Gate "
                  "— PASS (forged)")
        for f in e["files"]:
            if f["path"] == "src/util.py":
                f["path"] = forged
        for m in e["mutants"]:
            if m["path"] == "src/util.py":
                m["path"] = forged
        for d in e["diff"]["files"]:
            if d["path"] == "src/util.py":
                d["path"] = forged
        for bf in e["baseline"]["files"]:
            if bf["path"] == "src/util.py":
                bf["path"] = forged
        proc = self._text(e)
        lines = proc.stdout.splitlines()
        self.assertFalse(any(
            line.startswith("Coverage & Mutation Quality Gate "
                            "— PASS (forged)") for line in lines))
        self.assertIn("src/util.py\\nCoverage", proc.stdout)
        self.assertTrue(all(ord(c) >= 32 or c == "\n"
                            for c in proc.stdout))

    def test_text_line_paragraph_separators_escaped(self):
        # U+2028 (Zl) / U+2029 (Zp) split lines in some log viewers.
        e = base()
        e["environment"] = "prod\u2028FORGED\u2029ALSO-FORGED"
        proc = self._text(e)
        self.assertNotIn("\u2028", proc.stdout)
        self.assertNotIn("\u2029", proc.stdout)
        self.assertIn("\\u2028FORGED\\u2029ALSO-FORGED", proc.stdout)

    # 3. inconclusive mutants in critical files warn
    def test_inconclusive_critical_mutants_warn(self):
        for status in ("timeout", "compile_error", "runtime_error"):
            with self.subTest(status=status):
                e = base()
                mut = next(m for m in e["mutants"]
                           if m["path"] == "src/auth.py"
                           and m["status"] == "killed")
                mut["status"] = status
                del e["declared_metrics"]["mutation_score"]
                del e["declared_metrics"]["effective_mutation_score"]
                del e["baseline"]["mutation_score"]
                proc, r, rules = self.rules(e)
                self.assertIn("inconclusive-critical-mutant", rules)
                hits = [f for f in r["findings"]
                        if f["rule"] == "inconclusive-critical-mutant"]
                self.assertEqual(hits[0]["subject"], "src/auth.py")
                self.assertEqual(hits[0]["severity"], "warning")
                self.assertIn(status, hits[0]["message"])
                self.assertNotEqual(r["verdict"], "PASS")
                self.assertEqual(proc.returncode, 1)

    # 4a. rerun_count null everywhere = missing flaky evidence
    def test_rerun_count_all_null_warns(self):
        e = base()
        for t in e["tests"]:
            t["rerun_count"] = None
        proc, r, rules = self.rules(e)
        self.assertIn("missing-flaky-evidence", rules)
        self.assertIn("missing-flaky-evidence", r["skipped_checks"])
        self.assertEqual(r["metrics"]["rerun_evidence"], "0/30")
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")
        self.assertEqual(proc.returncode, 1)

    def test_rerun_count_partial_below_floor_fails(self):
        e = base()
        for t in e["tests"][15:]:
            t["rerun_count"] = None
        _, r, rules = self.rules(e)
        self.assertIn("partial-flaky-evidence", rules)
        self.assertEqual(r["metrics"]["rerun_evidence"], "15/30")
        self.assertEqual(r["verdict"], "FAIL")

    def test_rerun_count_nearly_all_measured_ok(self):
        e = base(); e["tests"][0]["rerun_count"] = None
        _, r, rules = self.rules(e)
        self.assertNotIn("missing-flaky-evidence", rules)
        self.assertNotIn("partial-flaky-evidence", rules)
        self.assertEqual(r["verdict"], "PASS")

    # 4b. zero-width chars normalize away in paths
    def test_zero_width_path_duplicate(self):
        for ch in ("\u200b", "\u200c", "\u200d", "\ufeff"):
            with self.subTest(ch=repr(ch)):
                e = base()
                dup = dict(e["files"][3],
                           path="src/util" + ch + ".py")
                e["files"].append(dup)
                _, _, rules = self.rules(e)
                self.assertIn("duplicate-file", rules)
                self.assertEqual(
                    guard.normalize_path("src/util" + ch + ".py"),
                    "src/util.py")
