import copy
import json
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_capacity import check_capacity, unique_object


class CapacityTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((ROOT / "examples" / "capacity.json").read_text(encoding="utf-8"))

    def test_high_estimate_cannot_borrow_other_buckets(self):
        self.data["buckets"][0]["total_minutes"] += 120
        result = check_capacity(self.data)
        self.assertEqual(result["verdict"], "fits base only")
        self.assertEqual(result["buckets"][1]["high_shortfall_minutes"], 60)

    def test_dependency_or_overlap_blocks_paper_fit(self):
        self.data["buckets"][1]["total_minutes"] += 60
        self.assertEqual(check_capacity(self.data)["verdict"], "fits high estimate")
        for flag in ("ordering_verified", "exclusive_buckets_verified"):
            with self.subTest(flag=flag):
                changed = copy.deepcopy(self.data)
                changed[flag] = False
                self.assertEqual(check_capacity(changed)["verdict"], "unverified")

    def test_aggregates_multiple_items_in_one_bucket(self):
        self.data["work"].append({"id": "extra", "bucket": "reviewer-late-week", "base_minutes": 61, "high_minutes": 80})
        result = check_capacity(self.data)
        self.assertEqual(result["verdict"], "does not fit base")
        self.assertEqual(result["buckets"][1]["base_shortfall_minutes"], 1)

    def test_reports_prior_overbooking_even_if_no_new_load_in_bucket(self):
        self.data["work"].pop()
        self.data["buckets"][1]["booked_minutes"] += 250
        result = check_capacity(self.data)
        self.assertEqual(result["verdict"], "unverified")
        self.assertEqual(result["buckets"][1]["prior_shortfall_minutes"], 10)

    def test_rejects_unknown_bucket_bad_minutes_and_duplicate_work(self):
        for key, bad in (("bucket", "missing"), ("base_minutes", True), ("high_minutes", 10), ("id", "acceptance")):
            with self.subTest(key=key, bad=bad):
                changed = copy.deepcopy(self.data)
                changed["work"][0][key] = bad
                with self.assertRaises(ValueError):
                    check_capacity(changed)

    def test_rejects_empty_work_and_duplicate_json_field(self):
        self.data["work"] = []
        with self.assertRaises(ValueError):
            check_capacity(self.data)
        with self.assertRaises(ValueError):
            json.loads('{"id": "A", "id": "B"}', object_pairs_hook=unique_object)
