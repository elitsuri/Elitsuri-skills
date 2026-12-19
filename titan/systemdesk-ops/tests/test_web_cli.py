"""QA (agent E): web (port 0) + CLI tests per docs/SPEC.md."""
import contextlib
import http.client
import io
import json
import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from systemdesk import cli, web  # noqa: E402
from systemdesk.store import Store  # noqa: E402


class WebBase(unittest.TestCase):
    token = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "web.db")
        with Store(self.db) as s:
            self.lead = s.add("leads", {"name": "דמו ליד", "status": "new", "interest": 60})
        self.server = web.create_server(self.db, host="127.0.0.1", port=0, token=self.token)
        self.port = self.server.server_address[1]
        self.assertNotEqual(self.port, 0)  # OS assigned a real ephemeral port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def req(self, method, path, body=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        data = raw
        hdrs = dict(headers or {})
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        payload = resp.read()
        result = (resp.status, {k.lower(): v for k, v in resp.getheaders()},
                  payload.decode("utf-8", "replace"))
        conn.close()
        return result


class TestWeb(WebBase):
    def test_health_open(self):
        status, _, body = self.req("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertIn("ok", body.lower())

    def test_dashboard_html_hebrew_rtl(self):
        status, headers, body = self.req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("content-type", ""))
        self.assertTrue('dir="rtl"' in body or "dir='rtl'" in body or 'lang="he"' in body)
        self.assertTrue(any("\u0590" <= ch <= "\u05ff" for ch in body))

    def test_dashboard_escapes_xss(self):
        status, _, _ = self.req("POST", "/api/leads",
                                {"name": "<script>alert(1)</script>", "status": "new"})
        self.assertIn(status, (200, 201))
        _, _, body = self.req("GET", "/")
        self.assertNotIn("<script>alert(1)</script>", body)

    def test_security_headers_present(self):
        _, headers, _ = self.req("GET", "/api/health")
        present = [h for h in ("x-content-type-options", "x-frame-options",
                               "content-security-policy", "referrer-policy")
                   if h in headers]
        self.assertTrue(present, f"no security headers in {sorted(headers)}")

    def test_api_dashboard_and_report(self):
        status, _, body = self.req("GET", "/api/dashboard")
        self.assertEqual(status, 200)
        self.assertIsInstance(json.loads(body), dict)
        status, _, body = self.req("GET", "/api/report")
        self.assertEqual(status, 200)
        self.assertTrue(body.strip())

    def test_api_list_and_get(self):
        status, _, body = self.req("GET", "/api/leads")
        self.assertEqual(status, 200)
        rows = json.loads(body)
        if isinstance(rows, dict):  # tolerate {"items": [...]} envelope
            rows = rows.get("items") or rows.get("leads") or []
        self.assertEqual(len(rows), 1)
        status, _, body = self.req("GET", f"/api/leads/{self.lead['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["name"], "דמו ליד")

    def test_api_post_patch_delete(self):
        status, _, body = self.req("POST", "/api/clients",
                                   {"name": "דמו לקוח", "status": "active",
                                    "monthly_value_ils": 1000})
        self.assertIn(status, (200, 201))
        cid = json.loads(body)["id"]
        status, _, body = self.req("PATCH", f"/api/clients/{cid}",
                                   {"monthly_value_ils": 2000})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["monthly_value_ils"], 2000)
        status, _, _ = self.req("DELETE", f"/api/clients/{cid}")
        self.assertIn(status, (200, 204))
        status, _, _ = self.req("GET", f"/api/clients/{cid}")
        self.assertEqual(status, 404)

    def test_api_get_missing_404_json_error(self):
        status, _, body = self.req("GET", "/api/leads/999999")
        self.assertEqual(status, 404)
        self.assertIn("error", json.loads(body))

    def test_api_unknown_table_rejected(self):
        status, _, body = self.req("GET", "/api/no_such_table")
        self.assertIn(status, (400, 404))
        self.assertIn("error", json.loads(body))

    def test_api_validation_error_json(self):
        status, _, body = self.req("POST", "/api/leads",
                                   {"name": "x", "status": "banana"})
        self.assertIn(status, (400, 422))
        self.assertIn("error", json.loads(body))

    def test_api_invalid_json_rejected(self):
        status, _, body = self.req("POST", "/api/leads", raw=b"{not json",
                                   headers={"Content-Type": "application/json"})
        self.assertIn(status, (400, 422))
        self.assertIn("error", json.loads(body))

    def test_api_audit_log_not_writable(self):
        status, _, _ = self.req("POST", "/api/audit_log",
                                {"table_name": "leads", "action": "hack"})
        self.assertIn(status, (400, 403, 404, 405, 422))

    def test_api_body_too_large_rejected(self):
        big = json.dumps({"name": "x" * (1024 * 1024 + 100)}).encode()
        status, _, _ = self.req("POST", "/api/leads", raw=big,
                                headers={"Content-Type": "application/json"})
        self.assertIn(status, (400, 413, 422))

    def test_unknown_route_404(self):
        status, _, _ = self.req("GET", "/definitely-not-here")
        self.assertEqual(status, 404)


class TestWebToken(WebBase):
    token = "test-token-123"

    def test_health_open_with_token_configured(self):
        status, _, _ = self.req("GET", "/api/health")
        self.assertEqual(status, 200)

    def test_missing_token_401(self):
        status, _, _ = self.req("GET", "/api/leads")
        self.assertEqual(status, 401)

    def test_wrong_token_401(self):
        status, _, _ = self.req("GET", "/api/leads", headers={"X-Token": "wrong"})
        self.assertEqual(status, 401)

    def test_x_token_ok(self):
        status, _, _ = self.req("GET", "/api/leads", headers={"X-Token": self.token})
        self.assertEqual(status, 200)

    def test_bearer_ok(self):
        status, _, _ = self.req("GET", "/api/leads",
                                headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(status, 200)

    def test_write_without_token_401_and_no_effect(self):
        status, _, _ = self.req("POST", "/api/leads", {"name": "דמו"})
        self.assertEqual(status, 401)
        with Store(self.db) as s:
            self.assertEqual(s.count("leads"), 1)  # only the seeded one


class TestCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "cli.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--db", self.db, *args])
        return code, out.getvalue(), err.getvalue()

    def test_init(self):
        code, _, _ = self.run_cli("init")
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(self.db))

    def test_add_list_get_update_delete(self):
        self.run_cli("init")
        code, out, _ = self.run_cli(
            "add", "leads", "--json",
            json.dumps({"name": "דמו ליד", "status": "new", "interest": 55},
                       ensure_ascii=False))
        self.assertEqual(code, 0)
        lead_id = json.loads(out)["id"]
        code, out, _ = self.run_cli("list", "leads")
        self.assertEqual(code, 0)
        self.assertIn("דמו ליד", out)
        code, out, _ = self.run_cli("get", "leads", str(lead_id))
        self.assertEqual(json.loads(out)["interest"], 55)
        code, out, _ = self.run_cli("update", "leads", str(lead_id),
                                    "--json", '{"interest": 80}')
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["interest"], 80)
        code, _, _ = self.run_cli("delete", "leads", str(lead_id))
        self.assertEqual(code, 0)
        code, _, _ = self.run_cli("get", "leads", str(lead_id))
        self.assertNotEqual(code, 0)

    def test_validation_error_exit_2(self):
        self.run_cli("init")
        code, _, _ = self.run_cli("add", "leads", "--json", '{"status": "banana"}')
        self.assertEqual(code, 2)

    def test_unknown_table_nonzero(self):
        self.run_cli("init")
        code, _, _ = self.run_cli("list", "no_such_table")
        self.assertNotEqual(code, 0)

    def test_dashboard_due_alerts(self):
        self.run_cli("seed-demo")
        for cmd in ("dashboard", "due", "alerts"):
            with self.subTest(cmd=cmd):
                code, out, _ = self.run_cli(cmd)
                self.assertEqual(code, 0)
                self.assertTrue(out.strip())

    def test_report_to_file(self):
        self.run_cli("seed-demo")
        dest = os.path.join(self.tmp.name, "report.md")
        code, _, _ = self.run_cli("report", "--out", dest)
        self.assertEqual(code, 0)
        with open(dest, encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(any("\u0590" <= ch <= "\u05ff" for ch in text))

    def test_seed_demo_marked_as_demo(self):
        code, _, _ = self.run_cli("seed-demo")
        self.assertEqual(code, 0)
        with Store(self.db) as s:
            data = s.all_data()
        blob = json.dumps(data, ensure_ascii=False).lower()
        self.assertTrue("דמו" in blob or "demo" in blob)
        total = sum(len(v) for k, v in data.items() if k != "audit_log")
        self.assertGreater(total, 0)

    def test_export_import_backup(self):
        self.run_cli("seed-demo")
        export_path = os.path.join(self.tmp.name, "export.json")
        code, _, _ = self.run_cli("export", "--out", export_path)
        self.assertEqual(code, 0)
        with open(export_path, encoding="utf-8") as fh:
            self.assertIsInstance(json.load(fh), dict)
        other_db = os.path.join(self.tmp.name, "imported.db")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["--db", other_db, "import", export_path])
        self.assertEqual(code, 0)
        with Store(other_db) as s:
            self.assertGreater(s.count("leads"), 0)
        backup_path = os.path.join(self.tmp.name, "backup.db")
        code, _, _ = self.run_cli("backup", backup_path)
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(backup_path))

    def test_import_replace_flag(self):
        self.run_cli("seed-demo")
        payload = os.path.join(self.tmp.name, "in.json")
        with open(payload, "w", encoding="utf-8") as fh:
            json.dump({"leads": [{"name": "דמו יחיד", "status": "new"}]}, fh,
                      ensure_ascii=False)
        code, _, _ = self.run_cli("import", payload, "--replace")
        self.assertEqual(code, 0)
        with Store(self.db) as s:
            self.assertEqual([r["name"] for r in s.list("leads")], ["דמו יחיד"])


if __name__ == "__main__":
    unittest.main()
