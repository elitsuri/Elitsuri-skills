import copy
import json
import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
from proof_vault import score_entry, validate_entry  # noqa: E402

TODAY = date(2026, 12, 18)
EXAMPLE = os.path.join(os.path.dirname(__file__), "..", "examples",
                       "proof.example.json")


def load_example():
    with open(EXAMPLE, encoding="utf-8") as fh:
        return json.load(fh)


class ProofVaultTests(unittest.TestCase):
    def setUp(self):
        self.entry = load_example()

    def blockers(self, entry):
        return validate_entry(entry, TODAY)[0]

    def test_example_is_publishable(self):
        result = score_entry(self.entry, TODAY)
        self.assertEqual(result["blockers"], [])
        self.assertEqual(result["score"], 100)
        self.assertTrue(result["publishable"])

    def test_verbal_consent_blocks(self):
        e = copy.deepcopy(self.entry)
        e["consent"]["status"] = "verbal"
        self.assertTrue(any("written consent" in b for b in self.blockers(e)))
        self.assertFalse(score_entry(e, TODAY)["publishable"])

    def test_revoked_consent_blocks(self):
        e = copy.deepcopy(self.entry)
        e["consent"]["status"] = "revoked"
        self.assertTrue(any("revoked" in b for b in self.blockers(e)))

    def test_expired_consent_blocks(self):
        e = copy.deepcopy(self.entry)
        e["consent"]["expires"] = "2026-12-17"
        self.assertTrue(any("expired" in b for b in self.blockers(e)))

    def test_expiring_soon_warns_not_blocks(self):
        e = copy.deepcopy(self.entry)
        e["consent"]["expires"] = "2027-01-05"
        blockers, warnings = validate_entry(e, TODAY)
        self.assertEqual(blockers, [])
        self.assertTrue(any("expires soon" in w for w in warnings))

    def test_unapproved_quote_text_blocks(self):
        e = copy.deepcopy(self.entry)
        e["quote"]["approved_text_exact"] = False
        self.assertTrue(any("exact text" in b for b in self.blockers(e)))

    def test_metric_without_source_blocks(self):
        e = copy.deepcopy(self.entry)
        del e["metrics"][0]["source"]
        self.assertTrue(any("missing source" in b for b in self.blockers(e)))

    def test_metric_without_period_blocks(self):
        e = copy.deepcopy(self.entry)
        e["metrics"][0]["period"] = ""
        self.assertTrue(any("missing period" in b for b in self.blockers(e)))

    def test_no_metrics_warns_and_lowers_score(self):
        e = copy.deepcopy(self.entry)
        e["metrics"] = []
        blockers, warnings = validate_entry(e, TODAY)
        self.assertEqual(blockers, [])
        self.assertTrue(any("no metrics" in w for w in warnings))
        self.assertEqual(score_entry(e, TODAY)["score"], 75)
        self.assertFalse(score_entry(e, TODAY)["publishable"])

    def test_banned_claim_blocks(self):
        e = copy.deepcopy(self.entry)
        e["claims"] = ["תוצאה מובטחת לכל לקוח"]
        self.assertTrue(any("banned" in b for b in self.blockers(e)))

    def test_contact_detail_blocks(self):
        e = copy.deepcopy(self.entry)
        e["quote"]["text"] = "דברו איתי: someone@example.com"
        self.assertTrue(any("contact detail" in b for b in self.blockers(e)))

    def test_anonymous_without_identifier_removal_blocks(self):
        e = copy.deepcopy(self.entry)
        e["anonymization"]["identifiers_removed"] = False
        self.assertTrue(any("identifiers" in b for b in self.blockers(e)))

    def test_unreviewed_anonymization_blocks(self):
        e = copy.deepcopy(self.entry)
        e["anonymization"]["reviewed"] = False
        self.assertTrue(any("not reviewed" in b for b in self.blockers(e)))

    def test_no_channels_blocks(self):
        e = copy.deepcopy(self.entry)
        e["consent"]["channels"] = []
        self.assertTrue(any("no channels" in b for b in self.blockers(e)))

    def test_student_doing_work_claim_blocks(self):
        e = copy.deepcopy(self.entry)
        e["track"] = "student"
        e["claims"] = ["עשינו את המטלה והציון עלה"]
        self.assertTrue(any("student" in b for b in self.blockers(e)))

    def test_missing_fields_block(self):
        self.assertTrue(self.blockers({"track": "business"}))

    def test_non_object_entry_blocks(self):
        blockers, _ = validate_entry("nope", TODAY)
        self.assertTrue(blockers)


class ReviewRegressionTests(unittest.TestCase):
    """Holes found by the independent review; each must stay blocked."""

    def setUp(self):
        self.entry = load_example()

    def blockers(self, entry):
        return validate_entry(entry, TODAY)[0]

    def test_claims_as_string_blocks(self):
        e = copy.deepcopy(self.entry)
        e["claims"] = "תוצאה מובטחת 100%"
        self.assertTrue(self.blockers(e))
        self.assertFalse(score_entry(e, TODAY)["publishable"])

    def test_banned_text_in_metric_label_blocks(self):
        e = copy.deepcopy(self.entry)
        e["metrics"][0]["label"] = "הכי טוב, דברו 050-1234567"
        self.assertTrue(self.blockers(e))

    def test_numeric_claim_without_metric_blocks(self):
        e = copy.deepcopy(self.entry)
        e["claims"] = ["ההכנסות עלו ב־47 אחוז"]
        self.assertTrue(any("numeric claim" in b for b in self.blockers(e)))

    def test_multiplier_claim_blocks(self):
        e = copy.deepcopy(self.entry)
        e["claims"] = ["ההכנסות שולשו תוך חודש"]
        self.assertTrue(any("multiplier" in b for b in self.blockers(e)))

    def test_whitespace_source_and_period_block(self):
        e = copy.deepcopy(self.entry)
        e["metrics"][0]["source"] = " "
        e["metrics"][0]["period"] = " "
        self.assertTrue(self.blockers(e))

    def test_missing_expiry_blocks(self):
        e = copy.deepcopy(self.entry)
        del e["consent"]["expires"]
        self.assertTrue(any("expiry" in b for b in self.blockers(e)))

    def test_missing_evidence_ref_blocks(self):
        e = copy.deepcopy(self.entry)
        del e["consent"]["evidence_ref"]
        self.assertTrue(any("evidence_ref" in b for b in self.blockers(e)))

    def test_named_without_approved_name_blocks(self):
        e = copy.deepcopy(self.entry)
        e["consent"]["name_use"] = "full"
        self.assertTrue(any("approved_name_exact" in b for b in self.blockers(e)))

    def test_student_grade_without_approval_blocks(self):
        e = copy.deepcopy(self.entry)
        e["track"] = "student"
        e["metrics"][0]["label"] = "ציון במבחן"
        self.assertTrue(any("grade" in b for b in self.blockers(e)))

    def test_wrong_types_block_without_crashing(self):
        for bad in ({"consent": "yes", "track": "business"},
                    {"metrics": ["x"], "track": "business"},
                    "nope", 42, None):
            blockers, _ = validate_entry(bad, TODAY)
            self.assertTrue(blockers)
            self.assertFalse(score_entry(bad, TODAY)["publishable"])

    def test_published_log_outside_consent_blocks(self):
        e = copy.deepcopy(self.entry)
        e["published_log"] = [{"channel": "facebook", "date": "2026-12-18"}]
        self.assertTrue(any("published_log" in b for b in self.blockers(e)))

if __name__ == "__main__":
    unittest.main()
