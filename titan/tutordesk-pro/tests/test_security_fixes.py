"""בדיקות רגרסיה לתיקוני האבטחה (ממצאי מבקר TITAN).

מכסה: טוקן על הדשבורד, CSRF (Content-Type), DNS-rebinding (Host),
טוקן לא-ASCII, נטרול נוסחאות CSV + סבב ייצוא→ייבוא, דוח הורה בלי
שיעור עתידי, וסירוב serve על host לא-מקומי בלי טוקן.
"""
import contextlib
import csv
import io
import os
import socket
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tutordesk import cli
from tutordesk.io_csv import export_csv, import_csv
from tutordesk.reports import parent_report_md
from tutordesk.store import Store
from tutordesk.web import make_handler

SECRET = "test-secret-123"


def raw_request(port, method, path, headers=None, body=b""):
    """בקשת HTTP גולמית (שליטה מלאה ב-Host ובבתי כותרות). מחזיר (סטטוס, גוף)."""
    if isinstance(body, str):
        body = body.encode("utf-8")
    hdrs = dict(headers or {})
    lines = [f"{method} {path} HTTP/1.0".encode("ascii")]
    for name, value in hdrs.items():
        if isinstance(value, str):
            value = value.encode("utf-8")
        lines.append(name.encode("ascii") + b": " + value)
    if body:
        lines.append(f"Content-Length: {len(body)}".encode("ascii"))
    payload = b"\r\n".join(lines) + b"\r\n\r\n" + body
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(payload)
        chunks = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    raw = b"".join(chunks)
    status = int(raw.split(b" ", 2)[1])
    _, _, response_body = raw.partition(b"\r\n\r\n")
    return status, response_body.decode("utf-8", errors="replace")


class WebFixture(unittest.TestCase):
    token = None

    def setUp(self):
        self.store = Store(":memory:")
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.store, token=self.token))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.store.close()

    def request(self, method, path, headers=None, body=b""):
        hdrs = {"Host": f"127.0.0.1:{self.port}"}
        hdrs.update(headers or {})
        return raw_request(self.port, method, path, hdrs, body)


class TestDashboardRequiresToken(WebFixture):
    token = SECRET

    def test_dashboard_401_without_token_200_with(self):
        status, body = self.request("GET", "/")
        self.assertEqual(status, 401)
        self.assertNotIn("דשבורד", body)  # לא דולף תוכן עם שמות
        status, _ = self.request(
            "GET", "/", headers={"X-TutorDesk-Token": "wrong"})
        self.assertEqual(status, 401)
        status, body = self.request(
            "GET", "/", headers={"X-TutorDesk-Token": SECRET})
        self.assertEqual(status, 200)
        self.assertIn('dir="rtl"', body)

    def test_health_stays_open(self):
        status, _ = self.request("GET", "/health")
        self.assertEqual(status, 200)


class TestForeignHostRejected(WebFixture):
    # בלי טוקן מוגדר בכלל: Host זר עדיין נדחה (DNS-rebinding).
    def test_foreign_host_without_token_rejected(self):
        for method, path in (("GET", "/"), ("GET", "/api/kpis"),
                             ("GET", "/api/students")):
            status, _ = self.request(
                method, path, headers={"Host": "evil.example.com"})
            self.assertEqual(status, 403, f"{method} {path}")
        status, _ = self.request(
            "POST", "/api/students",
            headers={"Host": "evil.example.com",
                     "Content-Type": "application/json"},
            body='{"name": "x"}')
        self.assertEqual(status, 403)
        self.assertEqual(self.store.counts()["students"], 0)

    def test_local_host_variants_allowed(self):
        for host in (f"localhost:{self.port}", f"[::1]:{self.port}",
                     "127.0.0.1", "localhost"):
            status, _ = self.request("GET", "/", headers={"Host": host})
            self.assertEqual(status, 200, host)


class TestForeignHostWithToken(WebFixture):
    token = SECRET

    def test_foreign_host_with_valid_token_allowed(self):
        status, _ = self.request(
            "GET", "/",
            headers={"Host": "evil.example.com",
                     "X-TutorDesk-Token": SECRET})
        self.assertEqual(status, 200)
        status, _ = self.request(
            "GET", "/api/kpis",
            headers={"Host": "evil.example.com",
                     "X-TutorDesk-Token": SECRET})
        self.assertEqual(status, 200)

    def test_foreign_host_without_valid_token_rejected(self):
        status, _ = self.request(
            "GET", "/", headers={"Host": "evil.example.com"})
        self.assertIn(status, (401, 403))
        status, _ = self.request(
            "GET", "/api/kpis",
            headers={"Host": "evil.example.com",
                     "X-TutorDesk-Token": "wrong"})
        self.assertIn(status, (401, 403))


class TestContentTypeCsrf(WebFixture):
    def test_post_patch_require_application_json(self):
        status, _ = self.request(
            "POST", "/api/students",
            headers={"Content-Type": "text/plain"},
            body='{"name": "x"}')
        self.assertEqual(status, 415)
        # בלי Content-Type בכלל (טופס cross-site פשוט)
        status, _ = self.request(
            "POST", "/api/students", body='{"name": "x"}')
        self.assertEqual(status, 415)
        self.assertEqual(self.store.counts()["students"], 0)

        student = self.store.add("students", {"name": "א"})
        status, _ = self.request(
            "PATCH", f"/api/students/{student['id']}",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            body='{"notes": "y"}')
        self.assertEqual(status, 415)
        self.assertNotEqual(
            self.store.get("students", student["id"]).get("notes"), "y")

    def test_application_json_with_charset_accepted(self):
        status, _ = self.request(
            "POST", "/api/students",
            headers={"Content-Type": "application/json; charset=utf-8"},
            body='{"name": "תקין"}')
        self.assertEqual(status, 201)


class TestNonAsciiToken(WebFixture):
    token = SECRET

    def test_non_ascii_supplied_token_is_401_not_500(self):
        status, _ = self.request(
            "GET", "/api/kpis",
            headers={"X-TutorDesk-Token": "טוקן-לא-תקין".encode("utf-8")})
        self.assertEqual(status, 401)
        status, _ = self.request(
            "GET", "/",
            headers={"X-TutorDesk-Token": "טוקן-לא-תקין".encode("utf-8")})
        self.assertEqual(status, 401)


class TestNonAsciiConfiguredToken(WebFixture):
    token = "סוד-123"

    def test_non_ascii_configured_token_matches_utf8_bytes(self):
        status, _ = self.request(
            "GET", "/api/kpis",
            headers={"X-TutorDesk-Token": "סוד-123".encode("utf-8")})
        self.assertEqual(status, 200)


class TestCsvFormulaInjection(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    def test_export_neutralizes_formula_cells(self):
        names = ["=2+5+cmd", "+SUM(A1:A2)", "-2+3", "@cmd", "רגיל"]
        for name in names:
            self.store.add("students", {"name": name})
        text = export_csv(self.store, "students")
        rows = list(csv.DictReader(io.StringIO(text)))
        exported = {row["name"] for row in rows}
        self.assertEqual(
            exported,
            {"'=2+5+cmd", "'+SUM(A1:A2)", "'-2+3", "'@cmd", "רגיל"})
        # מזהים מספריים אינם מקבלים גרש
        for row in rows:
            self.assertFalse(row["id"].startswith("'"))

    def test_export_import_roundtrip_preserves_values(self):
        names = ["=2+5+cmd", "+SUM(A1:A2)", "-2+3", "@cmd",
                 "'=כבר-עם-גרש", "רגיל"]
        for name in names:
            self.store.add("students", {"name": name})
        text = export_csv(self.store, "students")
        other = Store(":memory:")
        try:
            result = import_csv(other, "students", text)
            self.assertEqual(result["errors"], [])
            self.assertEqual(result["imported"], len(names))
            self.assertEqual(
                {row["name"] for row in other.list("students")}, set(names))
        finally:
            other.close()

    def test_import_strips_neutralizing_quote(self):
        result = import_csv(self.store, "students", "name\n'=2+5\n")
        self.assertEqual(result["errors"], [])
        self.assertEqual(self.store.list("students")[0]["name"], "=2+5")


class TestParentReportNextLesson(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.student = self.store.add("students", {"name": "תלמיד"})

    def tearDown(self):
        self.store.close()

    def test_past_scheduled_lesson_is_not_next(self):
        self.store.add("lessons", {
            "student_id": self.student["id"],
            "starts_at": "2020-01-01T16:00:00Z",
            "subject": "מתמטיקה"})  # scheduled אבל בעבר
        md = parent_report_md(self.store, self.student["id"])
        self.assertIn("אין שיעור עתידי מתוכנן", md)
        next_section = md.split("## השיעור הבא", 1)[1]
        self.assertNotIn("01/01/2020", next_section)

    def test_future_scheduled_lesson_is_next(self):
        future = datetime.now(timezone.utc) + timedelta(days=3)
        self.store.add("lessons", {
            "student_id": self.student["id"],
            "starts_at": future.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "subject": "מתמטיקה"})
        md = parent_report_md(self.store, self.student["id"])
        self.assertNotIn("אין שיעור עתידי מתוכנן", md)
        self.assertIn(future.strftime("%d/%m/%Y"), md)


class TestServeNonLocalHost(unittest.TestCase):
    def run_main(self, args, env=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli, "serve_web") as serve_mock, \
                mock.patch.dict(os.environ, env or {}, clear=False), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = cli.main(args)
        return code, err.getvalue(), serve_mock

    def test_non_local_host_without_token_exits_2_no_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "t.db")
            for host in ("0.0.0.0", "192.168.1.10", "example.com"):
                code, err, serve_mock = self.run_main(
                    ["--db", db, "serve", "--host", host, "--port", "8000"])
                self.assertEqual(code, 2, host)
                self.assertIn("לא-מקומי", err)
                serve_mock.assert_not_called()

    def test_non_local_host_with_token_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "t.db")
            code, _, serve_mock = self.run_main(
                ["--db", db, "serve", "--host", "0.0.0.0", "--port", "8000",
                 "--token-env", "TD_TEST_TOKEN"],
                env={"TD_TEST_TOKEN": SECRET})
            self.assertEqual(code, 0)
            serve_mock.assert_called_once()

    def test_local_host_without_token_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "t.db")
            code, _, serve_mock = self.run_main(
                ["--db", db, "serve", "--host", "127.0.0.1",
                 "--port", "8000"])
            self.assertEqual(code, 0)
            serve_mock.assert_called_once()


class TestDockerfileRequiresToken(unittest.TestCase):
    def test_dockerfile_cmd_requires_token_env(self):
        dockerfile = (Path(__file__).resolve().parent.parent
                      / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("--token-env", dockerfile)
        self.assertIn("TUTORDESK_TOKEN", dockerfile)
        self.assertIn('-z \\"$TUTORDESK_TOKEN\\"', dockerfile)


if __name__ == "__main__":
    unittest.main()
