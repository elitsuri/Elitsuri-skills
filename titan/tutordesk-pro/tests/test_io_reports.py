"""בדיקות CSV (ייבוא עם שורות פגומות, dry_run) ודוחות עברית + escape."""
import csv
import io
import unittest

from tutordesk.errors import NotFoundError, ValidationError
from tutordesk.io_csv import export_csv, import_csv
from tutordesk.reports import dashboard_md, finance_md, parent_report_md
from tutordesk.store import Store

AS_OF = "2026-12-19T08:00:00Z"
EVIL = "*כוכב* | [קישור](x) <b>מודגש</b> #כותרת"


class IoBase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.student = self.store.add("students", {"name": "תלמיד בדיקה"})

    def tearDown(self):
        self.store.close()


class TestCsvExport(IoBase):
    def test_export_header_and_rows(self):
        self.store.add("students", {"name": "שני", "subject": "אנגלית"})
        text = export_csv(self.store, "students")
        rows = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual(len(rows), 2)
        self.assertIn("name", rows[0])
        self.assertEqual({r["name"] for r in rows}, {"תלמיד בדיקה", "שני"})

    def test_export_unknown_table(self):
        with self.assertRaises(ValidationError):
            export_csv(self.store, "secrets")

    def test_export_import_roundtrip(self):
        self.store.add("packages", {
            "student_id": self.student["id"], "title": "חבילה",
            "total_sessions": 4, "price_agorot": 65000})
        text = export_csv(self.store, "packages")
        other = Store(":memory:")
        try:
            other.add("students", {"name": "אחר"})  # id=1 כמו במקור
            result = import_csv(other, "packages", text)
            self.assertEqual(result["errors"], [])
            self.assertEqual(result["imported"], 1)
            pkg = other.list("packages")[0]
            self.assertEqual(pkg["total_sessions"], 4)
            self.assertEqual(pkg["price_agorot"], 65000)
        finally:
            other.close()


class TestCsvImport(IoBase):
    def test_bad_rows_reported_good_rows_imported(self):
        text = (
            "name,subject,status\n"
            "תקין אחד,מתמטיקה,active\n"      # שורה 2 — תקין
            ",מתמטיקה,active\n"              # שורה 3 — חסר שם חובה
            "סטטוס רע,מתמטיקה,banana\n"      # שורה 4 — סטטוס לא חוקי
            "תקין שני,אנגלית,paused\n"       # שורה 5 — תקין
        )
        result = import_csv(self.store, "students", text)
        self.assertEqual(result["imported"], 2)
        self.assertEqual([e["row"] for e in result["errors"]], [3, 4])
        names = {r["name"] for r in self.store.list("students")}
        self.assertEqual(names, {"תלמיד בדיקה", "תקין אחד", "תקין שני"})

    def test_numeric_conversion_and_bad_number_row(self):
        text = (
            "student_id,amount_agorot,due_date\n"
            f"{self.student['id']},32500,2026-12-01\n"
            f"{self.student['id']},לא-מספר,2026-12-01\n"
            f"{self.student['id']},12.5,2026-12-01\n"
        )
        result = import_csv(self.store, "payments", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual([e["row"] for e in result["errors"]], [3, 4])
        self.assertEqual(self.store.list("payments")[0]["amount_agorot"], 32500)

    def test_fk_bad_row_does_not_block_others(self):
        text = (
            "student_id,title,total_sessions\n"
            "9999,חבילה יתומה,4\n"
            f"{self.student['id']},חבילה תקינה,4\n"
        )
        result = import_csv(self.store, "packages", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual([e["row"] for e in result["errors"]], [2])

    def test_dry_run_writes_nothing_but_reports(self):
        text = (
            "name,status\n"
            "יבש אחד,active\n"
            "יבש רע,banana\n"
        )
        before = self.store.counts()
        result = import_csv(self.store, "students", text, dry_run=True)
        self.assertEqual(result["imported"], 1)  # היה מיובא
        self.assertEqual([e["row"] for e in result["errors"]], [3])
        self.assertEqual(self.store.counts(), before)

    def test_dry_run_checks_fk(self):
        text = "student_id,title,total_sessions\n9999,ח,4\n"
        result = import_csv(self.store, "packages", text, dry_run=True)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)

    def test_unknown_column_and_empty_file(self):
        result = import_csv(self.store, "students", "name,password\nא,x\n")
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["errors"][0]["row"], 1)
        result = import_csv(self.store, "students", "")
        self.assertEqual(result["imported"], 0)
        self.assertTrue(result["errors"])
        with self.assertRaises(ValidationError):
            import_csv(self.store, "secrets", "name\nא\n")

    def test_empty_cells_use_defaults_not_zero(self):
        text = "name,status,notes\nברירת מחדל,,\n"
        result = import_csv(self.store, "students", text)
        self.assertEqual(result["errors"], [])
        row = next(r for r in self.store.list("students")
                   if r["name"] == "ברירת מחדל")
        self.assertEqual(row["status"], "active")


class TestReports(IoBase):
    def seed_report_data(self):
        pkg = self.store.add("packages", {
            "student_id": self.student["id"], "title": "חבילת 4",
            "total_sessions": 4, "used_sessions": 3})
        self.store.add("lessons", {
            "student_id": self.student["id"], "starts_at": "2026-12-20T16:00:00Z",
            "subject": "מתמטיקה"})
        self.store.add("lessons", {
            "student_id": self.student["id"], "starts_at": "2026-12-15T16:00:00Z",
            "status": "completed", "topic": "משוואות ליניאריות"})
        self.store.add("progress_notes", {
            "student_id": self.student["id"], "skill": "משוואות", "score": 80})
        self.store.add("progress_notes", {
            "student_id": self.student["id"], "skill": "משוואות", "score": 100})
        self.store.add("payments", {
            "student_id": self.student["id"], "package_id": pkg["id"],
            "amount_agorot": 32500, "due_date": "2026-12-01"})  # באיחור
        self.store.add("payments", {
            "student_id": self.student["id"], "amount_agorot": 65000,
            "status": "paid", "paid_at": "2026-11-15T10:00:00Z"})
        return pkg

    def test_dashboard_hebrew_rtl_with_data(self):
        self.seed_report_data()
        md = dashboard_md(self.store, as_of=AS_OF)
        self.assertIn('dir="rtl"', md)
        self.assertIn("תלמידים פעילים", md)
        self.assertIn("שיעורים קרובים", md)
        self.assertIn("תשלומים באיחור", md)
        self.assertIn("325.00 ₪", md)       # סכום באיחור מהנתונים
        self.assertIn("650.00 ₪", md)       # שולם
        self.assertIn("חבילת 4", md)        # חבילה שנגמרת (נותר 1)

    def test_dashboard_empty_store(self):
        empty = Store(":memory:")
        try:
            md = dashboard_md(empty, as_of=AS_OF)
        finally:
            empty.close()
        self.assertIn("אין תשלומים באיחור", md)

    def test_parent_report_real_data_only(self):
        self.seed_report_data()
        md = parent_report_md(self.store, self.student["id"])
        self.assertIn('dir="rtl"', md)
        self.assertIn("משוואות ליניאריות", md)   # נושא שנלמד
        self.assertIn("90", md)                  # ממוצע (80+100)/2
        self.assertIn("3/4", md)                 # יתרת חבילה
        with self.assertRaises(NotFoundError):
            parent_report_md(self.store, 9999)

    def test_parent_report_no_invented_scores(self):
        md = parent_report_md(self.store, self.student["id"])
        self.assertIn("עדיין לא תועדו", md)

    def test_finance_by_month(self):
        self.seed_report_data()
        md = finance_md(self.store, as_of=AS_OF)
        self.assertIn('dir="rtl"', md)
        self.assertIn("2026-11", md)
        self.assertIn("650.00 ₪", md)
        self.assertIn("325.00 ₪", md)

    def test_markdown_escape_in_names(self):
        evil_student = self.store.add("students", {"name": EVIL})
        self.store.add("payments", {
            "student_id": evil_student["id"], "amount_agorot": 1000,
            "due_date": "2026-12-01"})
        for md in (dashboard_md(self.store, as_of=AS_OF),
                   finance_md(self.store, as_of=AS_OF),
                   parent_report_md(self.store, evil_student["id"])):
            self.assertNotIn("*כוכב*", md)
            self.assertIn("\\*כוכב\\*", md)
            self.assertNotIn("[קישור](x)", md)
            self.assertIn("\\|", md)


if __name__ == "__main__":
    unittest.main()
