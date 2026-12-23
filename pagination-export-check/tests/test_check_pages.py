import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_pages import inspect_manifest  # noqa: E402


def page(request, following, *ids):
    return {"request": request, "next": following, "ids": list(ids)}


def manifest(pages, expected=0, stable=True, comparable=True):
    return {
        "pages": pages,
        "expected_total": expected,
        "stable_snapshot_verified": stable,
        "comparable_total_verified": comparable,
    }


class CoverageTest(unittest.TestCase):
    def test_empty_middle_page_and_unordered_manifest(self):
        pages = [page("last", None, "c"), page(None, "middle", "a", "b"), page("middle", "last")]
        result = inspect_manifest(manifest(pages, 3))
        self.assertEqual(result["verdict"], "passed supplied checks")
        self.assertEqual(result["pages_visited"], 3)
        self.assertTrue(result["terminal_reached"])

    def test_verified_empty_collection(self):
        self.assertEqual(inspect_manifest(manifest([page(None, None)]))["verdict"], "passed supplied checks")

    def test_right_count_wrong_chain(self):
        result = inspect_manifest(manifest([page(None, "b", "a"), page("c", None, "b")], 2))
        self.assertEqual(result["verdict"], "failed checks")
        self.assertEqual(result["unique_record_ids_supplied"], result["comparable_expected_total"])
        self.assertEqual(result["pages_visited"], 1)
        self.assertIn("MISSING_LINKED_PAGE", result["failures"])
        self.assertIn("PAGES_OUTSIDE_VERIFIED_CHAIN", result["failures"])

    def test_missing_initial_and_missing_terminal(self):
        result = inspect_manifest(manifest([page("b", None)]))
        self.assertEqual(result["pages_visited"], 0)
        self.assertIn("MISSING_INITIAL_PAGE", result["failures"])
        self.assertIn("NO_REACHABLE_TERMINAL", result["failures"])

    def test_cycle_repeated_id_and_mismatched_total(self):
        result = inspect_manifest(manifest([page(None, "b", "a"), page("b", "b", "a")], 3))
        self.assertFalse(result["terminal_reached"])
        self.assertEqual(result["repeated_record_ids"], 1)
        for code in ("PAGE_CHAIN_CYCLE", "DUPLICATE_RECORD_IDS", "SUPPLIED_UNIQUE_TOTAL_MISMATCH"):
            self.assertIn(code, result["failures"])

    def test_ambiguous_request_stops_walk(self):
        result = inspect_manifest(manifest([page(None, "b"), page("b", None), page("b", "c")]))
        self.assertEqual(result["pages_visited"], 1)
        self.assertIn("REPEATED_REQUEST_MARKER", result["failures"])
        self.assertIn("PAGE_CHAIN_AMBIGUOUS", result["failures"])

    def test_clean_chain_without_matching_count_is_unverified(self):
        result = inspect_manifest(manifest([page(None, None, "row")], 1, False, False))
        self.assertEqual(result["verdict"], "unverified")
        self.assertIsNone(result["comparable_expected_total"])
        self.assertEqual(len(result["verification_gaps"]), 2)

    def test_invalid_types_and_attestations(self):
        cases = [
            manifest([page(None, None)], False),
            manifest([page(None, None, " ")]),
            manifest([page(None, None)], None),
            manifest([page(None, None)], 0, False, True),
            manifest([page([], None)]),
            manifest([]),
        ]
        for case in cases:
            with self.subTest(case=case):
                with self.assertRaises(ValueError):
                    inspect_manifest(case)

    def run_cli(self, path):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts/check_pages.py"), str(path)],
            capture_output=True, text=True, check=False,
        )

    def test_cli_fixture_and_no_ids_in_output(self):
        completed = self.run_cli(ROOT / "examples/complete.json")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["unique_record_ids_supplied"], 3)
        self.assertNotIn("sample-01", completed.stdout)

    def test_cli_unverified_and_invalid_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "case.json"
            path.write_text(json.dumps(manifest([page(None, None)], None, True, False)), encoding="utf-8")
            completed = self.run_cli(path)
            self.assertEqual(completed.returncode, 1, completed.stderr)
            self.assertEqual(json.loads(completed.stdout)["verdict"], "unverified")
            path.write_text('{"fictional-secret-label": 1, "fictional-secret-label": 2}', encoding="utf-8")
            completed = self.run_cli(path)
            self.assertEqual(completed.returncode, 2)
            self.assertNotIn("fictional-secret-label", completed.stderr)


if __name__ == "__main__":
    unittest.main()
