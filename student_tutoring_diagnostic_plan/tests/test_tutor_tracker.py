import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "scripts")
)
import tutor_tracker as tt  # noqa: E402

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts", "tutor_tracker.py")


def topic(score, foundation=False, exam_soon=False):
    return {"score": score, "foundation": foundation, "exam_soon": exam_soon}


class PriorityTests(unittest.TestCase):
    def test_foundation_gap_outranks_plain_gap(self):
        data = {"topics": {"loops": topic(1, foundation=True), "strings": topic(1)}}
        self.assertEqual([n for n, _ in tt.ranked_gaps(data)], ["loops", "strings"])

    def test_tie_break_is_stable_by_name(self):
        data = {"topics": {"zeta": topic(1), "alpha": topic(1)}}
        self.assertEqual([n for n, _ in tt.ranked_gaps(data)], ["alpha", "zeta"])

    def test_exam_soon_adds_four_to_priority(self):
        self.assertEqual(tt.priority(topic(1, exam_soon=True)), 24)
        self.assertEqual(tt.priority(topic(0, foundation=True, exam_soon=True)), 39)

    def test_mastered_topics_are_not_gaps(self):
        data = {"topics": {"loops": topic(3), "recursion": topic(0)}}
        self.assertEqual([n for n, _ in tt.ranked_gaps(data)], ["recursion"])

    def test_empty_topics_give_no_gaps(self):
        self.assertEqual(tt.ranked_gaps({"topics": {}}), [])


class IntervalTests(unittest.TestCase):
    def test_low_score_resets_interval(self):
        self.assertEqual(tt.next_interval(14, 0), 1)
        self.assertEqual(tt.next_interval(14, 1), 1)

    def test_score_two_moves_one_rung_up(self):
        self.assertEqual(tt.next_interval(1, 2), 3)
        self.assertEqual(tt.next_interval(7, 2), 14)

    def test_score_three_moves_two_rungs_up_and_caps(self):
        self.assertEqual(tt.next_interval(1, 3), 7)
        self.assertEqual(tt.next_interval(14, 3), 30)
        self.assertEqual(tt.next_interval(30, 3), 30)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.file = os.path.join(self.dir, "student.json")

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, SCRIPT, "--file", self.file, *args],
            capture_output=True,
            text=True,
        )

    def init(self):
        result = self.run_cli(
            "init", "--student-id", "student-001", "--subject", "python",
            "--date", "2026-01-05",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def read_file(self):
        with open(self.file, encoding="utf-8") as fh:
            return fh.read()

    def test_score_out_of_range_rejected_without_change(self):
        self.init()
        before = self.read_file()
        result = self.run_cli("assess", "--topic", "loops", "--score", "4")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read_file(), before)

    def test_assess_sets_review_date_across_month(self):
        self.init()
        result = self.run_cli(
            "assess", "--topic", "loops", "--score", "3", "--date", "2026-01-30",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(self.read_file())
        # score 3 from a fresh topic: interval 7 days
        self.assertEqual(data["topics"]["loops"]["next_review"], "2026-02-06")

    def test_duplicate_session_rejected(self):
        self.init()
        args = ("log-session", "--topic", "loops", "--date", "2026-01-06")
        self.assertEqual(self.run_cli(*args).returncode, 0)
        self.assertNotEqual(self.run_cli(*args).returncode, 0)
        data = json.loads(self.read_file())
        self.assertEqual(len(data["sessions"]), 1)

    def test_corrupt_file_not_overwritten(self):
        with open(self.file, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        result = self.run_cli("report")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read_file(), "{not json")

    def test_exam_soon_flag_can_be_cleared(self):
        self.init()
        self.run_cli("assess", "--topic", "loops", "--score", "1", "--exam-soon")
        self.run_cli("assess", "--topic", "loops", "--score", "1", "--no-exam-soon")
        data = json.loads(self.read_file())
        self.assertFalse(data["topics"]["loops"]["exam_soon"])

    def test_init_refuses_overwrite_and_real_identity(self):
        self.init()
        again = self.run_cli(
            "init", "--student-id", "student-002", "--subject", "sql"
        )
        self.assertNotEqual(again.returncode, 0)
        os.unlink(self.file)
        named = self.run_cli(
            "init", "--student-id", "someone@example.com", "--subject", "sql"
        )
        self.assertNotEqual(named.returncode, 0)

    def test_max_score_validated(self):
        self.init()
        self.assertNotEqual(self.run_cli("gaps", "--max-score", "9").returncode, 0)

    def test_overdue_review_is_listed(self):
        self.init()
        self.run_cli(
            "assess", "--topic", "recursion", "--score", "0",
            "--date", "2026-01-05",
        )
        result = self.run_cli("due", "--date", "2026-01-20")
        self.assertIn("recursion: review overdue", result.stdout)


if __name__ == "__main__":
    unittest.main()
