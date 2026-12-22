import json
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from compare_quotes import compare_quotes, unique_object


class QuoteTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((ROOT / "examples" / "quotes.json").read_text(encoding="utf-8"))

    def test_sample_ranks_only_complete_conforming_quote(self):
        result = compare_quotes(self.data)
        self.assertEqual(result["lowest_comparable_vendors"], ["Birch"])
        self.assertEqual(result["comparable"][0]["comparable_total"], "640.00")
        self.assertEqual([x["known_subtotal"] for x in result["not_comparable"]], ["570.00", "490.00"])
        self.assertEqual([x["comparable_total"] for x in result["not_comparable"]], [None, None])

    def test_confirmed_zero_can_rank_and_ties_remain_ties(self):
        linden = self.data["quotes"][1]
        linden["line_items"][0]["amount"] = "640"
        linden["line_items"][1]["amount"] = "0.00"
        result = compare_quotes(self.data)
        self.assertEqual(result["lowest_comparable_vendors"], ["Birch", "Linden"])

    def test_currency_mismatch_is_not_ranked_or_relabelled(self):
        self.data["quotes"][0]["currency_matches"] = False
        result = compare_quotes(self.data)
        self.assertEqual(result["lowest_comparable_vendors"], [])
        self.assertIsNone(result["not_comparable"][0]["known_subtotal"])

    def test_credit_uses_exact_decimal_and_unknown_credit_blocks(self):
        birch = self.data["quotes"][0]
        birch["line_items"][-1]["amount"] = "20.01"
        self.assertEqual(compare_quotes(self.data)["comparable"][0]["comparable_total"], "639.99")
        birch["line_items"][-1]["amount"] = None
        self.assertFalse(compare_quotes(self.data)["comparable"])

    def test_rejects_float_negative_overprecision_and_bad_shape(self):
        item = self.data["quotes"][0]["line_items"][0]
        for bad in (0.1, "-0.10", "1.123", "NaN", True, {}):
            with self.subTest(bad=bad):
                item["amount"] = bad
                with self.assertRaises(ValueError):
                    compare_quotes(self.data)
        del item["amount"]
        with self.assertRaises(ValueError):
            compare_quotes(self.data)

    def test_rejects_duplicate_json_field(self):
        with self.assertRaises(ValueError):
            json.loads('{"amount": "0", "amount": null}', object_pairs_hook=unique_object)
