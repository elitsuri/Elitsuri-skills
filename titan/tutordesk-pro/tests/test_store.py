"""בדיקות Store: CRUD, FK, audit בלי ערכים, import/export/backup/rollback."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tutordesk.domain import TABLES
from tutordesk.errors import ConflictError, NotFoundError, ValidationError
from tutordesk.store import Store


class StoreTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self._tmp.name) / "test.db")
        self.store = Store(self.db_path)

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def add_student(self, name="תלמיד בדיקה", **kw):
        return self.store.add("students", {"name": name, **kw})

    def audit_rows(self):
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(
                "SELECT table_name, record_id, action, fields, at "
                "FROM audit_log ORDER BY id"
            ).fetchall()
        finally:
            conn.close()


class TestCrud(StoreTestBase):
    def test_add_get_roundtrip_with_meta(self):
        row = self.add_student(subject="מתמטיקה")
        self.assertIsInstance(row["id"], int)
        self.assertEqual(row["status"], "active")
        self.assertTrue(row["created_at"].endswith("Z"))
        self.assertEqual(self.store.get("students", row["id"]), row)

    def test_get_missing_raises_not_found(self):
        with self.assertRaises(NotFoundError):
            self.store.get("students", 9999)
        with self.assertRaises(ValidationError):
            self.store.get("students", 0)
        with self.assertRaises(ValidationError):
            self.store.get("nope", 1)

    def test_add_validates(self):
        with self.assertRaises(ValidationError):
            self.store.add("students", {})
        with self.assertRaises(ValidationError):
            self.store.add("students", {"name": "א", "unknown": 1})
        self.assertEqual(self.store.counts()["students"], 0)

    def test_list_filters_and_limit(self):
        self.add_student("א", status="active")
        self.add_student("ב", status="paused")
        self.add_student("ג", status="active")
        active = self.store.list("students", filters={"status": "active"})
        self.assertEqual([r["name"] for r in active], ["א", "ג"])
        self.assertEqual(len(self.store.list("students", limit=2)), 2)
        with self.assertRaises(ValidationError):
            self.store.list("students", filters={"password": "x"})
        with self.assertRaises(ValidationError):
            self.store.list("students", limit=-1)

    def test_update_partial_and_not_found(self):
        row = self.add_student()
        updated = self.store.update("students", row["id"], {"notes": "  הערה "})
        self.assertEqual(updated["notes"], "הערה")
        self.assertEqual(updated["name"], row["name"])  # לא נמחק
        self.assertGreaterEqual(updated["updated_at"], row["updated_at"])
        with self.assertRaises(NotFoundError):
            self.store.update("students", 9999, {"notes": "x"})
        with self.assertRaises(ValidationError):
            self.store.update("students", row["id"], {"status": "banana"})
        with self.assertRaises(ValidationError):
            self.store.update("students", row["id"], {})

    def test_update_cross_field_validation_on_merged_record(self):
        student = self.add_student()
        pkg = self.store.add("packages", {
            "student_id": student["id"], "title": "חבילה",
            "total_sessions": 4, "used_sessions": 3,
        })
        # הקטנת total מתחת ל-used חייבת להיכשל גם בעדכון חלקי.
        with self.assertRaises(ValidationError):
            self.store.update("packages", pkg["id"], {"total_sessions": 2})
        self.assertEqual(self.store.get("packages", pkg["id"])["total_sessions"], 4)

    def test_delete_and_delete_missing(self):
        row = self.add_student()
        self.assertIsNone(self.store.delete("students", row["id"]))
        with self.assertRaises(NotFoundError):
            self.store.get("students", row["id"])
        with self.assertRaises(NotFoundError):
            self.store.delete("students", row["id"])


class TestForeignKeys(StoreTestBase):
    def test_fk_missing_is_validation_error_not_integrity(self):
        with self.assertRaises(ValidationError):
            self.store.add("packages", {
                "student_id": 4242, "title": "ח", "total_sessions": 1})
        with self.assertRaises(ValidationError):
            self.store.add("lessons", {
                "student_id": 4242, "starts_at": "2026-12-20T16:00:00Z"})
        student = self.add_student()
        with self.assertRaises(ValidationError):  # tutor לא קיים
            self.store.add("lessons", {
                "student_id": student["id"], "tutor_id": 4242,
                "starts_at": "2026-12-20T16:00:00Z"})
        # שום דבר חלקי לא נכתב
        self.assertEqual(self.store.counts()["packages"], 0)
        self.assertEqual(self.store.counts()["lessons"], 0)

    def test_delete_referenced_record_conflicts(self):
        student = self.add_student()
        self.store.add("packages", {
            "student_id": student["id"], "title": "ח", "total_sessions": 1})
        with self.assertRaises(ConflictError):
            self.store.delete("students", student["id"])
        self.assertEqual(self.store.counts()["students"], 1)

    def test_update_fk_to_missing_rejected(self):
        student = self.add_student()
        pkg = self.store.add("packages", {
            "student_id": student["id"], "title": "ח", "total_sessions": 1})
        with self.assertRaises(ValidationError):
            self.store.update("packages", pkg["id"], {"student_id": 4242})


class TestAudit(StoreTestBase):
    def test_audit_records_field_names_without_values(self):
        secret = "שם-סודי-מאוד-12345"
        row = self.add_student(name=secret, notes="הערה-סודית-67890")
        self.store.update("students", row["id"], {"notes": "עוד-סוד-111"})
        self.store.delete("students", row["id"])
        rows = self.audit_rows()
        self.assertEqual([r[2] for r in rows], ["add", "update", "delete"])
        blob = json.dumps(rows, ensure_ascii=False)
        self.assertNotIn(secret, blob)
        self.assertNotIn("הערה-סודית-67890", blob)
        self.assertNotIn("עוד-סוד-111", blob)
        # שמות שדות כן נרשמים
        add_fields = json.loads(rows[0][3])
        self.assertIn("name", add_fields)
        self.assertEqual(json.loads(rows[1][3]), ["notes"])


class TestImportExportBackup(StoreTestBase):
    def seed_some(self):
        student = self.add_student()
        tutor = self.store.add("tutors", {"name": "מורה בדיקה"})
        pkg = self.store.add("packages", {
            "student_id": student["id"], "title": "חבילה", "total_sessions": 4})
        self.store.add("lessons", {
            "student_id": student["id"], "tutor_id": tutor["id"],
            "package_id": pkg["id"], "starts_at": "2026-12-20T16:00:00Z"})
        self.store.add("payments", {
            "student_id": student["id"], "package_id": pkg["id"],
            "amount_agorot": 65000})
        return student, tutor, pkg

    def test_counts_and_export_shape(self):
        self.seed_some()
        counts = self.store.counts()
        self.assertEqual(set(counts), set(TABLES))
        self.assertEqual(counts["students"], 1)
        data = self.store.export_all()
        self.assertEqual(set(data), set(TABLES))
        self.assertEqual(len(data["lessons"]), 1)

    def test_export_import_roundtrip_preserves_ids(self):
        self.seed_some()
        data = self.store.export_all()
        other_path = str(Path(self._tmp.name) / "other.db")
        with Store(other_path) as other:
            imported = other.import_all(data)
            self.assertEqual(imported["students"], 1)
            self.assertEqual(imported["lessons"], 1)
            self.assertEqual(other.export_all(), data)

    def test_import_replace_clears_first(self):
        self.seed_some()
        data = self.store.export_all()
        self.add_student("נוסף")
        self.assertEqual(self.store.counts()["students"], 2)
        self.store.import_all(data, replace=True)
        self.assertEqual(self.store.counts()["students"], 1)

    def test_import_rollback_on_bad_row(self):
        student = self.add_student()
        before = self.store.counts()
        bad = {
            "students": [{"name": "חדש"}],
            "packages": [{"student_id": 9999, "title": "ח", "total_sessions": 1}],
        }
        with self.assertRaises(ValidationError):
            self.store.import_all(bad)
        # טרנזקציה אחת: גם התלמיד התקין לא נכתב.
        self.assertEqual(self.store.counts(), before)
        self.assertEqual(self.store.get("students", student["id"])["name"],
                         "תלמיד בדיקה")

    def test_import_replace_rollback_keeps_old_data(self):
        self.seed_some()
        before = self.store.export_all()
        with self.assertRaises(ValidationError):
            self.store.import_all(
                {"students": [{"name": "א", "status": "banana"}]}, replace=True)
        self.assertEqual(self.store.export_all(), before)

    def test_import_rejects_unknown_table_and_non_dict(self):
        with self.assertRaises(ValidationError):
            self.store.import_all({"secrets": []})
        with self.assertRaises(ValidationError):
            self.store.import_all([1, 2])

    def test_backup_creates_openable_copy(self):
        self.seed_some()
        dest = str(Path(self._tmp.name) / "sub" / "backup.db")
        returned = self.store.backup(dest)
        self.assertEqual(returned, dest)
        with Store(dest) as copy:
            self.assertEqual(copy.counts(), self.store.counts())
            self.assertEqual(copy.export_all(), self.store.export_all())

    def test_backup_onto_itself_rejected(self):
        with self.assertRaises(ValidationError):
            self.store.backup(self.db_path)


class TestStoreLifecycle(unittest.TestCase):
    def test_context_manager_and_memory(self):
        with Store(":memory:") as store:
            store.add("students", {"name": "א"})
            self.assertEqual(store.counts()["students"], 1)

    def test_wal_mode_for_file_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "wal.db")
            with Store(path):
                pass
            conn = sqlite3.connect(path)
            try:
                mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(mode.lower(), "wal")


if __name__ == "__main__":
    unittest.main()
