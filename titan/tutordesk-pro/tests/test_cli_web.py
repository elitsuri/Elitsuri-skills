"""בדיקות CLI E2E (main עם argv) ו-Web API על פורט 0."""
import contextlib
import http.client
import io
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

from tutordesk.cli import main
from tutordesk.store import Store
from tutordesk.web import make_handler, render_dashboard


class CliBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self._tmp.name) / "cli.db")

    def tearDown(self):
        self._tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--db", self.db, *args])
        return code, out.getvalue(), err.getvalue()

    def run_json(self, *args):
        code, out, err = self.run_cli(*args)
        self.assertEqual(code, 0, f"{args} -> stderr: {err}")
        return json.loads(out)


class TestCliFlow(CliBase):
    def test_init_and_seed_demo_idempotent(self):
        result = self.run_json("init")
        self.assertTrue(result["ok"])
        created = self.run_json("seed-demo")
        self.assertGreater(created["students"], 0)
        again = self.run_json("seed-demo")
        self.assertTrue(all(v == 0 for v in again.values()))
        students = self.run_json("list", "students")
        self.assertEqual(len(students), created["students"])
        self.assertTrue(students[0]["name"].startswith("דמו —"))

    def test_crud_cycle(self):
        student = self.run_json("add", "students", "--json",
                                json.dumps({"name": "תלמיד CLI",
                                            "subject": "מתמטיקה"},
                                           ensure_ascii=False))
        sid = student["id"]
        fetched = self.run_json("get", "students", str(sid))
        self.assertEqual(fetched["name"], "תלמיד CLI")
        filtered = self.run_json("list", "students", "--filter", "status=active")
        self.assertEqual(len(filtered), 1)
        updated = self.run_json("update", "students", str(sid), "--json",
                                json.dumps({"notes": "הערה"}, ensure_ascii=False))
        self.assertEqual(updated["notes"], "הערה")
        deleted = self.run_json("delete", "students", str(sid))
        self.assertTrue(deleted["deleted"])
        code, _, err = self.run_cli("get", "students", str(sid))
        self.assertEqual(code, 2)
        self.assertTrue(err.strip())

    def test_schedule_complete_balance_pay(self):
        student = self.run_json("add", "students", "--json", '{"name": "א"}')
        tutor = self.run_json("add", "tutors", "--json", '{"name": "ב"}')
        pkg = self.run_json("add", "packages", "--json", json.dumps({
            "student_id": student["id"], "title": "חבילה", "total_sessions": 2}))
        lesson = self.run_json("schedule", "--json", json.dumps({
            "student_id": student["id"], "tutor_id": tutor["id"],
            "package_id": pkg["id"], "starts_at": "2027-01-05T16:00:00Z"}))
        # קונפליקט לאותו מורה -> יציאה 2
        code, _, err = self.run_cli("schedule", "--json", json.dumps({
            "student_id": student["id"], "tutor_id": tutor["id"],
            "starts_at": "2027-01-05T16:30:00Z"}))
        self.assertEqual(code, 2)
        self.assertTrue(err.strip())
        done = self.run_json("complete", str(lesson["id"]), "--topic", "שברים")
        self.assertEqual(done["status"], "completed")
        balance = self.run_json("balance", str(pkg["id"]))
        self.assertEqual(balance["used"], 1)
        self.assertEqual(balance["remaining"], 1)
        pay = self.run_json("add", "payments", "--json", json.dumps({
            "student_id": student["id"], "amount_agorot": 10000,
            "due_date": "2020-01-01"}))
        overdue = self.run_json("overdue")
        self.assertEqual([p["id"] for p in overdue], [pay["id"]])
        paid = self.run_json("pay", str(pay["id"]), "--method", "העברה")
        self.assertEqual(paid["status"], "paid")
        self.assertEqual(self.run_json("overdue"), [])

    def test_reports_and_kpis_output(self):
        self.run_json("seed-demo")
        kpis = self.run_json("kpis")
        self.assertEqual(kpis["students_active"], 1)
        self.assertIn("revenue_paid_agorot", kpis)
        code, out, _ = self.run_cli("dashboard")
        self.assertEqual(code, 0)
        self.assertIn('dir="rtl"', out)
        self.assertIn("דשבורד", out)
        students = self.run_json("list", "students")
        code, out, _ = self.run_cli("parent-report", str(students[0]["id"]))
        self.assertEqual(code, 0)
        self.assertIn("דוח התקדמות", out)
        code, out, _ = self.run_cli("finance")
        self.assertEqual(code, 0)
        self.assertIn("דוח כספי", out)
        reminders = self.run_json("reminders", "--days", "2")
        self.assertIsInstance(reminders, list)
        for draft in reminders:
            self.assertIn("הסרה", draft["text"])
        upcoming = self.run_json("upcoming", "--days", "7")
        self.assertIsInstance(upcoming, list)

    def test_export_import_and_csv_and_backup(self):
        self.run_json("seed-demo")
        export_path = str(Path(self._tmp.name) / "export.json")
        self.run_json("export", "--out", export_path)
        data = json.loads(Path(export_path).read_text(encoding="utf-8"))
        self.assertIn("students", data)

        other_db = str(Path(self._tmp.name) / "other.db")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--db", other_db, "import", export_path])
        self.assertEqual(code, 0, err.getvalue())
        imported = json.loads(out.getvalue())
        self.assertEqual(imported["students"], len(data["students"]))

        code, csv_text, _ = self.run_cli("export-csv", "students")
        self.assertEqual(code, 0)
        self.assertIn("name", csv_text.splitlines()[0])
        csv_path = Path(self._tmp.name) / "students.csv"
        csv_path.write_text("name,status\nמיובא,active\nרע,banana\n",
                            encoding="utf-8")
        dry = self.run_json("import-csv", "students", str(csv_path), "--dry-run")
        self.assertEqual(dry["imported"], 1)
        self.assertEqual(len(dry["errors"]), 1)
        before = len(self.run_json("list", "students"))
        real = self.run_json("import-csv", "students", str(csv_path))
        self.assertEqual(real["imported"], 1)
        self.assertEqual(len(self.run_json("list", "students")), before + 1)

        backup_path = str(Path(self._tmp.name) / "backup.db")
        result = self.run_json("backup", backup_path)
        self.assertTrue(result["ok"])
        with Store(backup_path) as copy:
            self.assertGreater(copy.counts()["students"], 0)

    def test_errors_exit_2(self):
        # JSON פגום
        code, _, err = self.run_cli("add", "students", "--json", "{לא json")
        self.assertEqual(code, 2)
        self.assertTrue(err.strip())
        # ולידציה
        code, _, _ = self.run_cli("add", "students", "--json", "{}")
        self.assertEqual(code, 2)
        # לא נמצא
        code, _, _ = self.run_cli("get", "students", "9999")
        self.assertEqual(code, 2)
        # קובץ ייבוא חסר
        code, _, _ = self.run_cli("import", str(Path(self._tmp.name) / "אין.json"))
        self.assertEqual(code, 2)

    def test_argparse_errors_exit_2(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(["--db", self.db, "add", "secrets", "--json", "{}"])
            self.assertEqual(ctx.exception.code, 2)
            with self.assertRaises(SystemExit) as ctx:
                main(["--db", self.db])  # בלי פקודה
            self.assertEqual(ctx.exception.code, 2)


class WebBase(unittest.TestCase):
    token = None

    def setUp(self):
        self.store = Store(":memory:")
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.store, token=self.token))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.store.close()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        payload = None
        hdrs = dict(headers or {})
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=payload, headers=hdrs)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        return response.status, raw.decode("utf-8")


class TestWebApi(WebBase):
    def test_health_and_dashboard(self):
        status, body = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])
        status, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn('dir="rtl"', body)
        self.assertIn("TutorDesk", body)

    def test_kpis_and_crud_cycle(self):
        status, body = self.request("GET", "/api/kpis")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["students_active"], 0)

        status, body = self.request("POST", "/api/students",
                                    {"name": "תלמיד Web", "subject": "אנגלית"})
        self.assertEqual(status, 201)
        student = json.loads(body)
        sid = student["id"]

        status, body = self.request("GET", f"/api/students/{sid}")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["name"], "תלמיד Web")

        status, body = self.request("GET", "/api/students")
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(body)), 1)

        status, body = self.request("PATCH", f"/api/students/{sid}",
                                    {"notes": "עודכן"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["notes"], "עודכן")

        status, body = self.request("DELETE", f"/api/students/{sid}")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["deleted"])
        status, _ = self.request("GET", f"/api/students/{sid}")
        self.assertEqual(status, 404)

    def test_error_statuses(self):
        status, body = self.request("POST", "/api/students", {})
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(body))
        status, _ = self.request("GET", "/api/students/9999")
        self.assertEqual(status, 404)
        status, _ = self.request("GET", "/api/secrets")
        self.assertEqual(status, 404)
        status, _ = self.request("GET", "/nope")
        self.assertEqual(status, 404)
        # מחיקת רשומה מופנית -> 409
        _, body = self.request("POST", "/api/students", {"name": "א"})
        sid = json.loads(body)["id"]
        self.request("POST", "/api/packages", {
            "student_id": sid, "title": "ח", "total_sessions": 1})
        status, body = self.request("DELETE", f"/api/students/{sid}")
        self.assertEqual(status, 409)
        self.assertIn("error", json.loads(body))

    def test_oversized_body_rejected(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        big = b'{"name": "' + b"x" * (1024 * 1024) + b'"}'
        conn.request("POST", "/api/students", body=big,
                     headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        response.read()
        conn.close()
        self.assertEqual(response.status, 413)
        self.assertEqual(self.store.counts()["students"], 0)

    def test_reminders_endpoint(self):
        status, body = self.request("GET", "/api/reminders")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), [])

    def test_dashboard_escapes_html(self):
        evil = "<script>alert(1)</script>"
        student = self.store.add("students", {"name": evil})
        soon = datetime.now(timezone.utc) + timedelta(hours=1)
        self.store.add("lessons", {
            "student_id": student["id"],
            "starts_at": soon.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "subject": evil})
        html = render_dashboard(self.store)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)
        status, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertNotIn("<script>alert(1)</script>", body)


class TestWebToken(WebBase):
    token = "test-token-123"

    def test_api_requires_token_health_and_root_open(self):
        status, _ = self.request("GET", "/api/kpis")
        self.assertEqual(status, 401)
        status, _ = self.request("GET", "/api/kpis",
                                 headers={"X-TutorDesk-Token": "wrong"})
        self.assertEqual(status, 401)
        status, body = self.request(
            "GET", "/api/kpis", headers={"X-TutorDesk-Token": self.token})
        self.assertEqual(status, 200)
        self.assertIn("students_active", json.loads(body))
        status, _ = self.request("POST", "/api/students", {"name": "א"})
        self.assertEqual(status, 401)
        status, _ = self.request(
            "POST", "/api/students", {"name": "א"},
            headers={"X-TutorDesk-Token": self.token})
        self.assertEqual(status, 201)
        # health ודשבורד לא דורשים טוקן (רק /api מוגן לפי SPEC)
        status, _ = self.request("GET", "/health")
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
