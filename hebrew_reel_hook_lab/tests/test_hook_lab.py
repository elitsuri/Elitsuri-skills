import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import hook_lab  # noqa: E402

EXAMPLE = os.path.join(os.path.dirname(__file__), "..",
                       "examples", "hooks.example.json")


def batch():
    with open(EXAMPLE, encoding="utf-8") as fh:
        return json.load(fh)


class TestHookLab(unittest.TestCase):
    def test_example_valid_and_passes(self):
        b = batch()
        self.assertEqual(hook_lab.validate_batch(b), [])
        results = hook_lab.score_batch(b)
        self.assertTrue(any(r["status"] == "pass" for r in results))
        self.assertTrue(all(0 <= r["score"] <= 100 for r in results))

    def test_banned_promise_blocks(self):
        b = batch()
        b["hooks"][0]["text"] = "הכנסה מובטחת בלי מאמץ לעסק שלך"
        r = hook_lab.score_batch(b)[-1]
        self.assertEqual(r["status"], "block")
        self.assertEqual(r["score"], 0)

    def test_student_work_offer_blocks(self):
        b = batch(); b["track"] = "student"
        b["hooks"][0]["text"] = "נעשה לך את המטלה בפייתון"
        statuses = [r["status"] for r in hook_lab.score_batch(b)]
        self.assertIn("block", statuses)

    def test_exact_duplicate_blocks_despite_punctuation(self):
        b = batch()
        b["previous_hooks"] = ["כמה לידים איבדת היום, כי לא ענית בזמן"]
        statuses = [r["status"] for r in hook_lab.score_batch(b)]
        self.assertIn("block", statuses)

    def test_long_hook_loses_points(self):
        b = batch()
        short = hook_lab.score_batch(b)[0]["score"]
        b2 = copy.deepcopy(b)
        b2["hooks"] = [{"id": "x", "formula": "question",
                        "text": "כמה לידים איבדת היום כי לא ענית בזמן "
                                "ללקוח ששלח הודעה בוואטסאפ אתמול בערב?",
                        "cta": "כתבו 'אוטומציה' בתגובות"}]
        self.assertLess(hook_lab.score_batch(b2)[0]["score"], short)

    def test_missing_cta_keyword_is_error(self):
        b = batch()
        for h in b["hooks"]:
            h["cta"] = "שמרו את הסרטון"
        self.assertTrue(any("cta_keyword" in e
                            for e in hook_lab.validate_batch(b)))

    def test_ab_small_sample_inconclusive(self):
        v = [{"id": "a", "views": 300, "qualified_leads": 3},
             {"id": "b", "views": 280, "qualified_leads": 2}]
        self.assertEqual(hook_lab.judge_ab(v)["verdict"], "inconclusive")

    def test_ab_tiny_gap_inconclusive(self):
        v = [{"id": "a", "views": 2000, "qualified_leads": 3},
             {"id": "b", "views": 2000, "qualified_leads": 2}]
        self.assertEqual(hook_lab.judge_ab(v)["verdict"], "inconclusive")

    def test_ab_clear_winner(self):
        v = [{"id": "a", "views": 2400, "qualified_leads": 9},
             {"id": "b", "views": 2100, "qualified_leads": 3}]
        result = hook_lab.judge_ab(v)
        self.assertEqual(result["verdict"], "winner")
        self.assertEqual(result["winner"], "a")

    def test_bypass_variants_block(self):
        for text in ("אעשה לך את העבודה בפייתון",
                     "לעשות את המטלה בשבילך בקלות"):
            b = batch(); b["hooks"][0]["text"] = text
            self.assertIn("block",
                          [r["status"] for r in hook_lab.score_batch(b)])
        b = batch(); b["hooks"][0]["cta"] = "כתבו 'אוטומציה', ציון מובטח"
        self.assertIn("block",
                      [r["status"] for r in hook_lab.score_batch(b)])

    def test_duplicate_within_batch_blocks(self):
        b = batch(); b["hooks"][1]["text"] = b["hooks"][0]["text"]
        self.assertIn("block",
                      [r["status"] for r in hook_lab.score_batch(b)])

    def test_ab_two_vs_zero_not_a_win(self):
        v = [{"id": "a", "views": 1000, "qualified_leads": 2},
             {"id": "b", "views": 1000, "qualified_leads": 0}]
        self.assertEqual(hook_lab.judge_ab(v, min_views=0)["verdict"],
                         "inconclusive")

    def test_ab_bad_leads_and_early_judging(self):
        v = [{"id": "a", "views": 2000, "qualified_leads": -1},
             {"id": "b", "views": 2000, "qualified_leads": 3}]
        self.assertEqual(hook_lab.judge_ab(v)["verdict"], "inconclusive")
        v[0]["qualified_leads"] = 9
        self.assertEqual(
            hook_lab.judge_ab(v, hours_elapsed=10)["verdict"],
            "inconclusive")

    def test_deterministic(self):
        self.assertEqual(hook_lab.score_batch(batch()),
                         hook_lab.score_batch(batch()))


if __name__ == "__main__":
    unittest.main()
