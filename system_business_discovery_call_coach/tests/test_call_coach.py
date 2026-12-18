import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from call_coach import qualify, review_call, score_brief  # noqa: E402

FULL_BRIEF = {
    "track": "business",
    "pain_in_their_words": "לידים נופלים בין וואטסאפ לאקסל",
    "current_process": "רושמים ידנית בסוף היום",
    "cost_of_problem": "כמה פניות בשבוע בלי מענה",
    "decision_maker": "בעלת העסק",
    "timeline": "חודש",
    "one_question_to_ask_first": "איך נראה יום של פניות אצלכם?",
}


class BriefTests(unittest.TestCase):
    def test_full_brief_ready(self):
        r = score_brief(FULL_BRIEF)
        self.assertEqual(r["verdict"], "ready")
        self.assertEqual(r["score"], 100)

    def test_missing_pain_not_ready(self):
        b = dict(FULL_BRIEF, pain_in_their_words="")
        self.assertEqual(score_brief(b)["verdict"], "not_ready")

    def test_banned_promise_blocks(self):
        b = dict(FULL_BRIEF, cost_of_problem="מובטח שתרוויח יותר")
        self.assertEqual(score_brief(b)["verdict"], "rewrite_promises")

    def test_assignment_request_declined(self):
        b = dict(FULL_BRIEF, track="student",
                 pain_in_their_words="צריך לעשות את המטלה במקומי")
        self.assertEqual(score_brief(b)["verdict"], "decline")


class QualifyTests(unittest.TestCase):
    def test_strong_proceeds(self):
        r = qualify({"pain_severity": 5, "pain_frequency_per_week": 10,
                     "decision_maker_present": True,
                     "budget_range_known": True, "timeline_weeks": 4,
                     "fit": "good"})
        self.assertEqual(r["verdict"], "proceed_to_audit")

    def test_no_fit_polite_no(self):
        r = qualify({"pain_severity": 5, "fit": "none"})
        self.assertEqual(r["verdict"], "polite_no")

    def test_weak_pain_polite_no_for_now(self):
        r = qualify({"pain_severity": 1, "pain_frequency_per_week": 0,
                     "decision_maker_present": False,
                     "budget_range_known": False, "timeline_weeks": 52,
                     "fit": "partial"})
        self.assertEqual(r["verdict"], "polite_no_for_now")

    def test_invalid_inputs(self):
        self.assertEqual(qualify({"pain_severity": 9, "fit": "good"})["verdict"],
                         "invalid")
        self.assertEqual(qualify({"pain_severity": 3, "fit": "maybe"})["verdict"],
                         "invalid")


class ReviewTests(unittest.TestCase):
    def test_strong_call(self):
        r = review_call({"owner_talk_percent": 35, "open_questions_asked": 8,
                         "pain_restated_in_their_words": True,
                         "next_step_booked_with_date": True, "notes": "טוב"})
        self.assertEqual(r["verdict"], "strong")
        self.assertEqual(r["score"], 100)

    def test_lecture_without_next_step(self):
        r = review_call({"owner_talk_percent": 80, "open_questions_asked": 1,
                         "pain_restated_in_their_words": False,
                         "next_step_booked_with_date": False})
        self.assertEqual(r["verdict"], "rework_before_next_call")
        self.assertIn("no_dated_next_step_call_is_not_done", r["notes"])

    def test_pressure_phrase_penalised(self):
        r = review_call({"owner_talk_percent": 35, "open_questions_asked": 8,
                         "pain_restated_in_their_words": True,
                         "next_step_booked_with_date": True,
                         "notes": "אמרתי רק היום"})
        self.assertLess(r["score"], 100)
        self.assertTrue(r["banned_phrases"])

    def test_invalid_talk_percent(self):
        r = review_call({"owner_talk_percent": 140, "open_questions_asked": 3})
        self.assertEqual(r["verdict"], "invalid")


if __name__ == "__main__":
    unittest.main()


class RegressionTests(unittest.TestCase):
    def test_qualify_bad_types_invalid_not_crash(self):
        base = {"pain_severity": 4, "fit": "good"}
        self.assertEqual(qualify(dict(base, pain_frequency_per_week="many"))["verdict"], "invalid")
        self.assertEqual(qualify(dict(base, pain_frequency_per_week=-5))["verdict"], "invalid")
        self.assertEqual(qualify(dict(base, decision_maker_present="false"))["verdict"], "invalid")
        self.assertEqual(qualify(dict(base, pain_severity=True))["verdict"], "invalid")

    def test_canonical_decline_phrasings(self):
        for txt in ("תעשה לי את המטלה", "לפתור לי את המבחן", "ביקורות מזויפות לעסק",
                    "שליחה המונית בוואטסאפ", "do the assignment for me"):
            b = dict(FULL_BRIEF, pain_in_their_words=txt)
            self.assertEqual(score_brief(b)["verdict"], "decline", txt)

    def test_negation_not_penalised(self):
        r = review_call({"owner_talk_percent": 35, "open_questions_asked": 8,
                         "pain_restated_in_their_words": True,
                         "next_step_booked_with_date": True,
                         "notes": "הבהרתי שזה לא מובטח"})
        self.assertEqual(r["score"], 100)

    def test_student_proceeds_to_diagnostic(self):
        r = qualify({"track": "student", "pain_severity": 5,
                      "pain_frequency_per_week": 5, "decision_maker_present": True,
                      "budget_range_known": True, "timeline_weeks": 2, "fit": "good"})
        self.assertEqual(r["verdict"], "proceed_to_diagnostic")

    def test_nurture_band(self):
        r = qualify({"pain_severity": 3, "pain_frequency_per_week": 2,
                      "decision_maker_present": True, "budget_range_known": False,
                      "timeline_weeks": 20, "fit": "partial"})
        self.assertEqual(r["verdict"], "nurture_with_value")
