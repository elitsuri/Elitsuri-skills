import copy
import json
import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import delivery_tracker as dt

EXAMPLE = os.path.join(os.path.dirname(__file__), "..",
                       "examples", "project.example.json")


def load_example():
    with open(EXAMPLE, encoding="utf-8") as fh:
        return json.load(fh)


def ready_project():
    p = load_example()
    for gate in dt.ALL_GATES:
        p["gates"][gate] = True
    for m in p["milestones"]:
        if m["stage"] in ("kickoff", "access", "build", "internal_qa",
                          "client_uat"):
            m["status"] = "done"
    return p


class TestDeliveryTracker(unittest.TestCase):
    def test_example_is_valid_but_not_ready(self):
        p = load_example()
        self.assertEqual(dt.validate(p), [])
        blockers = dt.go_live_blockers(p)
        self.assertTrue(any("uat_signed" in b for b in blockers))
        self.assertTrue(any("backup_ready" in b for b in blockers))
        self.assertTrue(any("internal QA" in b for b in blockers))

    def test_ready_project_passes_gate(self):
        self.assertEqual(dt.go_live_blockers(ready_project()), [])

    def test_secret_in_file_is_an_error_and_blocks(self):
        p = ready_project()
        p["notes"] = {"api_key": "sk-live-should-never-be-here"}
        errors = dt.validate(p)
        self.assertTrue(any("secret" in e for e in errors))
        self.assertTrue(dt.go_live_blockers(p))

    def test_empty_secret_field_is_fine(self):
        p = ready_project()
        p["access_method"] = {"token": ""}
        self.assertEqual(dt.validate(p), [])

    def test_blocked_without_blocker_is_invalid(self):
        p = load_example()
        p["milestones"][2]["status"] = "blocked"
        self.assertTrue(any("blocker" in e for e in dt.validate(p)))

    def test_blocked_milestone_blocks_go_live(self):
        p = ready_project()
        p["milestones"][2]["status"] = "blocked"
        p["milestones"][2]["blocker"] = "waiting for client data"
        self.assertTrue(any("blocked milestone" in b
                            for b in dt.go_live_blockers(p)))

    def test_duplicate_ids_and_bad_stage(self):
        p = load_example()
        p["milestones"][1]["id"] = p["milestones"][0]["id"]
        p["milestones"][1]["stage"] = "party"
        errors = dt.validate(p)
        self.assertTrue(any("duplicate" in e for e in errors))
        self.assertTrue(any("unknown stage" in e for e in errors))

    def test_progress_overdue_and_next(self):
        p = load_example()
        self.assertEqual(dt.progress(p), (2, 8, 25))
        overdue = dt.overdue(p, date(2026, 1, 15))
        self.assertEqual([m["id"] for m in overdue], ["build-v1"])
        self.assertEqual(dt.next_action(p)["id"], "build-v1")

    def test_no_qa_milestone_blocks(self):
        p = ready_project()
        p["milestones"] = [m for m in p["milestones"]
                           if m["stage"] != "internal_qa"]
        self.assertTrue(any("no internal_qa" in b
                            for b in dt.go_live_blockers(p)))

    def test_status_report_mentions_readiness(self):
        report = dt.status_report(load_example(), date(2026, 1, 15))
        self.assertIn("NOT READY", report)
        self.assertIn("OVERDUE", report)
        ready = dt.status_report(ready_project(), date(2026, 1, 15))
        self.assertIn("Go-live: READY", ready)

    def test_cli_gate_exit_codes(self):
        import tempfile
        for project, expected in ((load_example(), 2),
                                  (ready_project(), 0)):
            with tempfile.NamedTemporaryFile(
                    "w", suffix=".json", delete=False) as fh:
                json.dump(project, fh)
                path = fh.name
            try:
                self.assertEqual(dt.main(["gate", path]), expected)
            finally:
                os.unlink(path)

    def test_structurally_broken_input_never_crashes(self):
        for bad in (None, "x", [], {"gates": None, "milestones": "no"},
                    {"gates": [], "milestones": ["x", {"status": "pending"}]},
                    {"client_label": "x", "deliverable": "y",
                     "gates": None, "milestones": [{"id": "a"}]}):
            self.assertTrue(dt.validate(bad))
            self.assertTrue(dt.go_live_blockers(bad))
            self.assertIn("NOT READY", dt.status_report(bad, date(2026, 1, 15)))

    def test_secret_variants_are_caught(self):
        for payload in ({"api_key": 12345678}, {"token": {"value": "abc"}},
                        {"auth": "x"}, {"otp": "123456"},
                        {"notes": "client password is hunter2"},
                        {"notes": "key sk-live123"}):
            p = ready_project(); p.update(payload)
            self.assertTrue(dt.go_live_blockers(p), payload)

    def test_blocker_must_be_a_string(self):
        p = ready_project()
        p["milestones"][2]["status"] = "blocked"
        p["milestones"][2]["blocker"] = None
        self.assertTrue(any("blocker" in e for e in dt.validate(p)))

    def test_pre_go_live_milestones_must_be_done(self):
        p = ready_project()
        p["milestones"][2]["status"] = "pending"  # build
        self.assertTrue(any("pre-go-live" in b
                            for b in dt.go_live_blockers(p)))

    def test_missing_id_and_loose_dates_are_invalid(self):
        p = load_example(); del p["milestones"][0]["id"]
        self.assertTrue(any("id" in e for e in dt.validate(p)))
        p = load_example(); p["milestones"][0]["due"] = "20260115"
        self.assertTrue(any("YYYY-MM-DD" in e for e in dt.validate(p)))

    def test_cli_bad_input_exits_2(self):
        self.assertEqual(dt.main(["gate", "/nonexistent.json"]), 2)
        self.assertEqual(
            dt.main(["status", EXAMPLE, "--today", "banana"]), 2)


if __name__ == "__main__":
    unittest.main()
