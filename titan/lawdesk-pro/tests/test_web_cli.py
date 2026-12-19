import json
import sys
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lawdesk.cli import main
from lawdesk.demo import seed_demo
from lawdesk.services import LawDesk
from lawdesk.store import Store
from lawdesk.web import make_handler, render_dashboard

TOKEN = "test-token-123"


class WebTests(unittest.TestCase):
    def setUp(self):
        self.svc = LawDesk(Store(":memory:"))
        seed_demo(self.svc)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.svc, TOKEN))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def fetch(self, path, data=None, headers=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data,
            headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def test_dashboard_requires_token(self):
        status, _ = self.fetch("/")
        self.assertEqual(status, 401)
        status, body = self.fetch(f"/?token={TOKEN}")
        self.assertEqual(status, 200)
        self.assertIn('dir="rtl"', body)
        self.assertIn("LawDesk Pro", body)

    def test_api_dashboard(self):
        status, body = self.fetch("/api/dashboard",
                                  headers={"X-LawDesk-Token": TOKEN})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["clients"], 2)

    def test_post_client_and_xss_escape(self):
        data = urllib.parse.urlencode(
            {"token": TOKEN, "name": "<script>alert(1)</script>",
             "phone": "", "email": ""}).encode()
        status, _ = self.fetch("/clients", data=data)
        self.assertIn(status, (200, 303))
        html = render_dashboard(self.svc, TOKEN)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_post_without_token_rejected(self):
        data = urllib.parse.urlencode({"name": "x"}).encode()
        status, _ = self.fetch("/clients", data=data)
        self.assertEqual(status, 401)

    def test_404(self):
        status, _ = self.fetch(f"/nope?token={TOKEN}")
        self.assertEqual(status, 404)


class CliTests(unittest.TestCase):
    def test_cli_flow(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "test.db")
            self.assertEqual(main(["--db", db, "demo"]), 0)
            self.assertEqual(main(["--db", db, "dashboard"]), 0)
            self.assertEqual(main(["--db", db, "add-client", "לקוח CLI"]), 0)
            self.assertEqual(main(["--db", db, "clients"]), 0)
            self.assertEqual(main(["--db", db, "deadlines"]), 0)
            self.assertEqual(main(["--db", db, "arrears"]), 0)
            self.assertEqual(main(["--db", db, "export", "clients"]), 0)
            self.assertEqual(
                main(["--db", db, "conflict-check", "דנה לוי (דוגמה)"]), 0)

    def test_cli_error_exit_code(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "test.db")
            self.assertEqual(main(["--db", db, "balance", "999"]), 1)


if __name__ == "__main__":
    unittest.main()
