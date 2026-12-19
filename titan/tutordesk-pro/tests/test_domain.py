"""בדיקות domain: ולידציה, כסף (אגורות), זמן (UTC), חוזה SPEC."""
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal

from tutordesk.domain import (
    FIELDS, REQUIRED, STATUSES, TABLES,
    format_ils, now_iso, parse_dt, to_agorot, validate_record,
)
from tutordesk.errors import (
    ConflictError, NotFoundError, TutorDeskError, ValidationError,
)


class TestContractShape(unittest.TestCase):
    def test_tables_and_fields(self):
        self.assertEqual(
            TABLES,
            ("students", "tutors", "packages", "lessons", "payments", "progress_notes"),
        )
        self.assertEqual(set(FIELDS), set(TABLES))
        self.assertEqual(set(REQUIRED), set(TABLES))
        for table in TABLES:
            for meta in ("id", "created_at", "updated_at"):
                self.assertNotIn(meta, FIELDS[table])
            for req in REQUIRED[table]:
                self.assertIn(req, FIELDS[table])

    def test_statuses_contract(self):
        self.assertEqual(STATUSES["students"],
                         {"active", "paused", "graduated", "archived"})
        self.assertEqual(STATUSES["tutors"], {"active", "paused", "archived"})
        self.assertEqual(STATUSES["packages"],
                         {"active", "exhausted", "expired", "refunded", "cancelled"})
        self.assertEqual(STATUSES["lessons"],
                         {"scheduled", "completed", "cancelled", "no_show", "rescheduled"})
        self.assertEqual(STATUSES["payments"],
                         {"pending", "paid", "partial", "overdue", "refunded", "cancelled"})

    def test_error_hierarchy(self):
        for exc in (ValidationError, NotFoundError, ConflictError):
            self.assertTrue(issubclass(exc, TutorDeskError))
            self.assertTrue(issubclass(exc, Exception))


class TestMoney(unittest.TestCase):
    def test_to_agorot_basic(self):
        self.assertEqual(to_agorot(0), 0)
        self.assertEqual(to_agorot(1), 100)
        self.assertEqual(to_agorot("12.34"), 1234)
        self.assertEqual(to_agorot(19.99), 1999)
        self.assertEqual(to_agorot(Decimal("650")), 65000)
        self.assertEqual(to_agorot(" 7.5 "), 750)

    def test_to_agorot_half_up(self):
        # ROUND_HALF_UP: חצי אגורה מעוגלת למעלה, לא בנקאית.
        self.assertEqual(to_agorot("1.005"), 101)
        self.assertEqual(to_agorot("2.675"), 268)
        self.assertEqual(to_agorot("0.004"), 0)
        self.assertEqual(to_agorot("0.005"), 1)

    def test_to_agorot_rejects(self):
        for bad in (-1, "-0.01", "אבג", "", "  ", None, True, False,
                    float("nan"), float("inf"), [1], {"a": 1}):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                to_agorot(bad)

    def test_format_ils(self):
        self.assertEqual(format_ils(0), "0.00 ₪")
        self.assertEqual(format_ils(5), "0.05 ₪")
        self.assertEqual(format_ils(123450), "1,234.50 ₪")
        self.assertEqual(format_ils(100000000), "1,000,000.00 ₪")

    def test_money_roundtrip(self):
        for agorot in (0, 1, 99, 100, 65000, 123456789):
            text = format_ils(agorot).replace(" ₪", "").replace(",", "")
            self.assertEqual(to_agorot(text), agorot)


class TestTime(unittest.TestCase):
    def test_parse_dt_date_only_is_midnight_utc(self):
        dt = parse_dt("2026-12-19")
        self.assertEqual(dt, datetime(2026, 12, 19, tzinfo=timezone.utc))

    def test_parse_dt_z_and_naive_are_utc(self):
        self.assertEqual(parse_dt("2026-12-19T10:30:00Z"),
                         datetime(2026, 12, 19, 10, 30, tzinfo=timezone.utc))
        self.assertEqual(parse_dt("2026-12-19T10:30:00"),
                         datetime(2026, 12, 19, 10, 30, tzinfo=timezone.utc))

    def test_parse_dt_offset_converted_to_utc(self):
        dt = parse_dt("2026-12-19T12:30:00+02:00")
        self.assertEqual(dt, datetime(2026, 12, 19, 10, 30, tzinfo=timezone.utc))
        self.assertEqual(dt.utcoffset().total_seconds(), 0)

    def test_parse_dt_accepts_date_objects_and_is_aware(self):
        self.assertEqual(parse_dt(date(2026, 1, 2)),
                         datetime(2026, 1, 2, tzinfo=timezone.utc))
        self.assertIsNotNone(parse_dt("2026-01-02T03:04:05").tzinfo)

    def test_parse_dt_rejects_garbage(self):
        for bad in ("", "לא תאריך", "2026-13-01", "19/12/2026", None, 42, 3.5):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                parse_dt(bad)

    def test_now_iso_format(self):
        text = now_iso()
        self.assertTrue(text.endswith("Z"))
        self.assertIsNotNone(parse_dt(text).tzinfo)


class TestValidateRecord(unittest.TestCase):
    def test_defaults_per_table(self):
        self.assertEqual(validate_record("students", {"name": "א"})["status"], "active")
        self.assertEqual(validate_record("tutors", {"name": "ב"})["status"], "active")
        pkg = validate_record("packages",
                              {"student_id": 1, "title": "ח", "total_sessions": 4})
        self.assertEqual(pkg["status"], "active")
        self.assertEqual(pkg["used_sessions"], 0)
        lesson = validate_record("lessons",
                                 {"student_id": 1, "starts_at": "2026-12-20T16:00:00Z"})
        self.assertEqual(lesson["status"], "scheduled")
        self.assertEqual(lesson["duration_minutes"], 60)
        pay = validate_record("payments", {"student_id": 1, "amount_agorot": 100})
        self.assertEqual(pay["status"], "pending")

    def test_strip_and_empty_optional_becomes_none(self):
        rec = validate_record("students", {"name": "  דנה  ", "notes": "   "})
        self.assertEqual(rec["name"], "דנה")
        self.assertIsNone(rec["notes"])

    def test_unknown_field_and_table_rejected(self):
        with self.assertRaises(ValidationError):
            validate_record("students", {"name": "א", "hacker": 1})
        with self.assertRaises(ValidationError):
            validate_record("students", {"name": "א", "id": 5})
        with self.assertRaises(ValidationError):
            validate_record("nope", {"name": "א"})
        with self.assertRaises(ValidationError):
            validate_record("students", "not-a-dict")

    def test_required_enforced_unless_partial(self):
        with self.assertRaises(ValidationError):
            validate_record("students", {})
        with self.assertRaises(ValidationError):
            validate_record("students", {"name": "  "})
        with self.assertRaises(ValidationError):
            validate_record("packages", {"student_id": 1, "title": "ח"})
        # partial: בלי חובה ובלי ברירות מחדל
        self.assertEqual(validate_record("students", {"notes": "x"}, partial=True),
                         {"notes": "x"})
        self.assertEqual(validate_record("lessons", {}, partial=True), {})

    def test_illegal_status_rejected(self):
        with self.assertRaises(ValidationError):
            validate_record("students", {"name": "א", "status": "banana"})
        with self.assertRaises(ValidationError):
            validate_record("lessons",
                            {"student_id": 1, "starts_at": "2026-12-20",
                             "status": "active"})  # סטטוס של טבלה אחרת
        # progress_notes בלי סטטוס בכלל
        rec = validate_record("progress_notes", {"student_id": 1, "skill": "שברים"})
        self.assertNotIn("status", rec)

    def test_numeric_bounds(self):
        base = {"student_id": 1, "title": "ח"}
        with self.assertRaises(ValidationError):  # total_sessions > 0
            validate_record("packages", {**base, "total_sessions": 0})
        with self.assertRaises(ValidationError):  # שלילי
            validate_record("payments", {"student_id": 1, "amount_agorot": -5})
        with self.assertRaises(ValidationError):  # used > total
            validate_record("packages",
                            {**base, "total_sessions": 2, "used_sessions": 3})
        ok = validate_record("packages",
                             {**base, "total_sessions": 2, "used_sessions": 2})
        self.assertEqual(ok["used_sessions"], 2)
        for bad_duration in (4, 481, 0, -60):
            with self.assertRaises(ValidationError, msg=str(bad_duration)):
                validate_record("lessons",
                                {"student_id": 1, "starts_at": "2026-12-20",
                                 "duration_minutes": bad_duration})
        for good_duration in (5, 480):
            rec = validate_record("lessons",
                                  {"student_id": 1, "starts_at": "2026-12-20",
                                   "duration_minutes": good_duration})
            self.assertEqual(rec["duration_minutes"], good_duration)

    def test_score_bounds_and_none(self):
        for bad in (-1, 101):
            with self.assertRaises(ValidationError):
                validate_record("progress_notes",
                                {"student_id": 1, "skill": "א", "score": bad})
        for good in (0, 100, None):
            rec = validate_record("progress_notes",
                                  {"student_id": 1, "skill": "א", "score": good})
            self.assertEqual(rec["score"], good)

    def test_bool_is_not_an_int(self):
        with self.assertRaises(ValidationError):
            validate_record("payments", {"student_id": 1, "amount_agorot": True})
        with self.assertRaises(ValidationError):
            validate_record("packages",
                            {"student_id": True, "title": "ח", "total_sessions": 1})

    def test_date_validation_and_order(self):
        with self.assertRaises(ValidationError):
            validate_record("lessons", {"student_id": 1, "starts_at": "מחר"})
        with self.assertRaises(ValidationError):  # valid_until < valid_from
            validate_record("packages",
                            {"student_id": 1, "title": "ח", "total_sessions": 1,
                             "valid_from": "2026-02-01", "valid_until": "2026-01-01"})
        rec = validate_record("packages",
                              {"student_id": 1, "title": "ח", "total_sessions": 1,
                               "valid_from": "2026-01-01", "valid_until": "2026-01-01"})
        self.assertEqual(rec["valid_until"], "2026-01-01")


if __name__ == "__main__":
    unittest.main()
