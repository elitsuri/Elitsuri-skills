"""QA (agent E): core domain/store tests per docs/SPEC.md."""
import json
import math
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from systemdesk import domain  # noqa: E402
from systemdesk.errors import NotFoundError, ValidationError  # noqa: E402
from systemdesk.store import Store  # noqa: E402

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
EXPECTED_TABLES = {
    "leads", "clients", "projects", "tasks", "quotes", "payments",
    "automations", "automation_runs", "content_items",
    "tutoring_sessions", "audit_log",
}


class TestDomain(unittest.TestCase):
    def test_tables_cover_spec(self):
        self.assertTrue(EXPECTED_TABLES.issubset(set(domain.TABLES)))

    def test_table_meta_shape(self):
        for name, meta in domain.TABLES.items():
            with self.subTest(table=name):
                self.assertIsInstance(meta, dict)
                for key in ("fields", "statuses", "required", "numeric", "int_fields"):
                    self.assertIn(key, meta)

    def test_validate_minimal_lead(self):
        out = domain.validate("leads", {"name": "דמו ליד"})
        self.assertEqual(out["name"], "דמו ליד")

    def test_validate_required_missing(self):
        with self.assertRaises(ValidationError):
            domain.validate("leads", {"track": "business"})

    def test_validate_required_empty_string(self):
        with self.assertRaises(ValidationError):
            domain.validate("clients", {"name": "   "})

    def test_validate_partial_allows_missing_required(self):
        out = domain.validate("leads", {"interest": 50}, partial=True)
        self.assertEqual(out["interest"], 50)

    def test_validate_unknown_field_rejected(self):
        with self.assertRaises(ValidationError):
            domain.validate("leads", {"name": "x", "evil_field": 1})

    def test_validate_unknown_table_rejected(self):
        with self.assertRaises((ValidationError, KeyError, ValueError)):
            domain.validate("no_such_table", {"name": "x"})

    def test_validate_invalid_status(self):
        with self.assertRaises(ValidationError):
            domain.validate("leads", {"name": "x", "status": "banana"})

    def test_validate_all_lead_statuses_ok(self):
        for st in ("new", "contacted", "qualified", "proposal",
                   "negotiation", "won", "lost", "do_not_contact"):
            with self.subTest(status=st):
                self.assertEqual(
                    domain.validate("leads", {"name": "x", "status": st})["status"], st)

    def test_validate_invalid_track(self):
        with self.assertRaises(ValidationError):
            domain.validate("leads", {"name": "x", "track": "alien"})

    def test_validate_bool_is_not_number(self):
        with self.assertRaises(ValidationError):
            domain.validate("leads", {"name": "x", "budget_ils": True})

    def test_validate_bool_is_not_int(self):
        with self.assertRaises(ValidationError):
            domain.validate("leads", {"name": "x", "followups": False})

    def test_validate_nan_rejected(self):
        with self.assertRaises(ValidationError):
            domain.validate("quotes", {"title": "x", "amount_ils": math.nan})

    def test_validate_inf_rejected(self):
        with self.assertRaises(ValidationError):
            domain.validate("quotes", {"title": "x", "amount_ils": math.inf})

    def test_validate_negative_money_rejected(self):
        with self.assertRaises(ValidationError):
            domain.validate("payments", {"amount_ils": -1})

    def test_validate_interest_bounds(self):
        for bad in (-1, 101):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                domain.validate("leads", {"name": "x", "interest": bad})
        for good in (0, 100):
            self.assertEqual(
                domain.validate("leads", {"name": "x", "interest": good})["interest"], good)

    def test_validate_probability_and_progress_bounds(self):
        with self.assertRaises(ValidationError):
            domain.validate("quotes", {"title": "x", "probability": 101})
        with self.assertRaises(ValidationError):
            domain.validate("projects", {"title": "x", "progress": -5})

    def test_validate_positive_only_fields(self):
        with self.assertRaises(ValidationError):
            domain.validate("automations", {"name": "x", "expected_interval_hours": 0})
        with self.assertRaises(ValidationError):
            domain.validate("automations", {"name": "x", "sla_hours": -2})
        with self.assertRaises(ValidationError):
            domain.validate("tutoring_sessions",
                            {"student_alias": "דמו", "subject": "Python",
                             "starts_at": "2026-12-20T10:00:00Z", "duration_min": 0})

    def test_validate_negative_int_fields(self):
        with self.assertRaises(ValidationError):
            domain.validate("content_items", {"title": "x", "leads_generated": -1})
        with self.assertRaises(ValidationError):
            domain.validate("leads", {"name": "x", "followups": -1})

    def test_validate_paid_flag(self):
        base = {"student_alias": "דמו", "subject": "SQL",
                "starts_at": "2026-12-20T10:00:00Z", "duration_min": 60}
        self.assertEqual(domain.validate("tutoring_sessions", {**base, "paid": 1})["paid"], 1)
        with self.assertRaises(ValidationError):
            domain.validate("tutoring_sessions", {**base, "paid": 2})

    def test_validate_string_number_coercion_or_reject(self):
        # Either numeric strings are coerced to numbers, or rejected; never kept as str silently.
        try:
            out = domain.validate("leads", {"name": "x", "budget_ils": "500"})
        except ValidationError:
            return
        self.assertIsInstance(out["budget_ils"], (int, float))
        self.assertNotIsInstance(out["budget_ils"], bool)

    def test_parse_dt_z(self):
        dt = domain.parse_dt("2026-12-18T10:30:00Z")
        self.assertIsInstance(dt, datetime)
        self.assertEqual((dt.year, dt.month, dt.day, dt.hour), (2026, 12, 18, 10))

    def test_parse_dt_offset(self):
        dt = domain.parse_dt("2026-12-18T10:30:00+02:00")
        self.assertIsInstance(dt, datetime)
        self.assertIsNotNone(dt.tzinfo)

    def test_parse_dt_none_and_empty(self):
        self.assertIsNone(domain.parse_dt(None))
        self.assertIsNone(domain.parse_dt(""))

    def test_parse_dt_invalid(self):
        try:
            result = domain.parse_dt("not-a-date")
        except (ValidationError, ValueError):
            return
        self.assertIsNone(result)

    def test_errors_hierarchy(self):
        self.assertTrue(issubclass(ValidationError, ValueError))
        self.assertTrue(issubclass(NotFoundError, KeyError))


class TestStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.store = Store(self.db)

    def tearDown(self):
        try:
            self.store.close()
        finally:
            self.tmp.cleanup()

    def add_lead(self, name="דמו ליד", **kw):
        return self.store.add("leads", {"name": name, **kw})

    def test_add_get_roundtrip(self):
        row = self.add_lead(interest=70, budget_ils=1500)
        self.assertIn("id", row)
        got = self.store.get("leads", row["id"])
        self.assertEqual(got["name"], "דמו ליד")
        self.assertEqual(got["interest"], 70)

    def test_add_sets_timestamps(self):
        row = self.add_lead()
        self.assertTrue(row.get("created_at"))
        self.assertTrue(row.get("updated_at"))

    def test_get_missing_raises_not_found(self):
        with self.assertRaises(NotFoundError):
            self.store.get("leads", 999999)

    def test_list_sorted_by_id_and_limit(self):
        ids = [self.add_lead(f"דמו {i}")["id"] for i in range(5)]
        rows = self.store.list("leads")
        self.assertEqual([r["id"] for r in rows], sorted(ids))
        self.assertEqual(len(self.store.list("leads", limit=2)), 2)

    def test_list_filters(self):
        self.add_lead("א", status="new")
        self.add_lead("ב", status="won")
        rows = self.store.list("leads", filters={"status": "won"})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "ב")

    def test_list_filter_unknown_field_rejected(self):
        with self.assertRaises((ValidationError, ValueError, KeyError)):
            self.store.list("leads", filters={"id; DROP TABLE leads": 1})

    def test_update(self):
        row = self.add_lead()
        updated = self.store.update("leads", row["id"], {"status": "qualified", "interest": 90})
        self.assertEqual(updated["status"], "qualified")
        self.assertEqual(self.store.get("leads", row["id"])["interest"], 90)

    def test_update_missing_raises(self):
        with self.assertRaises(NotFoundError):
            self.store.update("leads", 424242, {"interest": 1})

    def test_update_invalid_rejected_and_unchanged(self):
        row = self.add_lead(interest=10)
        with self.assertRaises(ValidationError):
            self.store.update("leads", row["id"], {"interest": 500})
        self.assertEqual(self.store.get("leads", row["id"])["interest"], 10)

    def test_delete(self):
        row = self.add_lead()
        self.assertTrue(self.store.delete("leads", row["id"]))
        with self.assertRaises(NotFoundError):
            self.store.get("leads", row["id"])
        # Second delete: False or NotFoundError, never silent True.
        try:
            self.assertFalse(self.store.delete("leads", row["id"]))
        except NotFoundError:
            pass

    def test_count_and_all_data(self):
        self.add_lead("א")
        self.store.add("clients", {"name": "דמו לקוח", "status": "active"})
        self.assertEqual(self.store.count("leads"), 1)
        data = self.store.all_data()
        self.assertIsInstance(data, dict)
        self.assertEqual(len(data["leads"]), 1)
        self.assertEqual(len(data["clients"]), 1)

    def test_audit_log_written_on_writes(self):
        row = self.add_lead()
        self.store.update("leads", row["id"], {"interest": 5})
        self.store.delete("leads", row["id"])
        audit = self.store.list("audit_log")
        self.assertGreaterEqual(len(audit), 3)
        actions = {str(a.get("action", "")).lower() for a in audit}
        self.assertTrue(actions)

    def test_audit_log_not_directly_writable(self):
        with self.assertRaises((ValidationError, ValueError, KeyError, PermissionError)):
            self.store.add("audit_log", {"table_name": "leads", "action": "hack"})

    def test_sql_injection_in_value_is_literal(self):
        evil = "x'); DROP TABLE leads;--"
        row = self.add_lead(evil)
        self.assertEqual(self.store.get("leads", row["id"])["name"], evil)
        self.assertEqual(self.store.count("leads"), 1)  # table survived

    def test_sql_injection_in_table_name_rejected(self):
        with self.assertRaises((ValidationError, ValueError, KeyError)):
            self.store.add("leads; DROP TABLE leads", {"name": "x"})
        self.assertEqual(self.store.count("leads"), 0)

    def test_hebrew_and_quotes_roundtrip(self):
        name = 'דמו "ציטוט" ו\'גרש\' 🚀'
        row = self.add_lead(name, notes="שורה\nשנייה")
        self.assertEqual(self.store.get("leads", row["id"])["name"], name)

    def test_export_import_json_roundtrip(self):
        self.add_lead("דמו ייצוא", interest=33)
        text = self.store.export_json()
        parsed = json.loads(text)
        self.assertIsInstance(parsed, dict)
        other_path = os.path.join(self.tmp.name, "other.db")
        with Store(other_path) as other:
            counts = other.import_json(text)
            self.assertIsInstance(counts, dict)
            self.assertEqual(other.count("leads"), 1)
            self.assertEqual(other.list("leads")[0]["interest"], 33)

    def test_import_json_replace(self):
        self.add_lead("ישן")
        payload = json.dumps({"leads": [{"name": "חדש דמו", "status": "new"}]})
        self.store.import_json(payload, replace=True)
        names = [r["name"] for r in self.store.list("leads")]
        self.assertEqual(names, ["חדש דמו"])

    def test_import_json_invalid_rejected(self):
        with self.assertRaises((ValidationError, ValueError)):
            self.store.import_json("{not json")

    def test_import_json_invalid_row_rejected(self):
        payload = json.dumps({"leads": [{"name": "x", "status": "banana"}]})
        with self.assertRaises((ValidationError, ValueError)):
            self.store.import_json(payload)

    def test_backup_creates_usable_db(self):
        self.add_lead("דמו גיבוי")
        dest = os.path.join(self.tmp.name, "backup.db")
        result = self.store.backup(dest)
        self.assertTrue(os.path.exists(dest))
        self.assertTrue(result)
        with Store(dest) as restored:
            self.assertEqual(restored.count("leads"), 1)

    def test_context_manager_and_persistence(self):
        path = os.path.join(self.tmp.name, "persist.db")
        with Store(path) as s:
            s.add("tasks", {"title": "דמו משימה", "status": "todo"})
        with Store(path) as s2:
            self.assertEqual(s2.count("tasks"), 1)

    def test_all_tables_insertable(self):
        samples = {
            "leads": {"name": "דמו"},
            "clients": {"name": "דמו"},
            "projects": {"title": "דמו"},
            "tasks": {"title": "דמו"},
            "quotes": {"title": "דמו", "amount_ils": 100},
            "payments": {"amount_ils": 100},
            "automations": {"name": "דמו"},
            "content_items": {"title": "דמו"},
            "tutoring_sessions": {"student_alias": "דמו", "subject": "Python",
                                  "starts_at": "2026-12-20T10:00:00Z", "duration_min": 60},
        }
        for table, data in samples.items():
            with self.subTest(table=table):
                row = self.store.add(table, data)
                self.assertIn("id", row)
        auto = self.store.list("automations")[0]
        run = self.store.add("automation_runs",
                             {"automation_id": auto["id"], "status": "success"})
        self.assertIn("id", run)


if __name__ == "__main__":
    unittest.main()
