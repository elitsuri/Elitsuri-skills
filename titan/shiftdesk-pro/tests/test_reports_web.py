"""Tests for shiftdesk.reports and shiftdesk.web.

Web tests run against a real HTTP server on an ephemeral port.  All data
is fictional and seeded through the public store / scheduler API.
"""

from __future__ import annotations

import http.client
import re
import threading
import unittest
from datetime import date, timedelta
from urllib.parse import urlencode

from shiftdesk import reports
from shiftdesk.domain import (Availability, Employee, Shift, ShiftTemplate,
                              fmt_money)
from shiftdesk.services import Scheduler
from shiftdesk.store import Store
from shiftdesk.web import MAX_BODY_BYTES, make_server

TOKEN = "test-token-1234567890-abcdefghij"  # >= 32 chars (enforced)


def _csrf_from(body: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', body)
    assert match, "no CSRF token found in page"
    return match.group(1)


def _cookie_from(headers: dict) -> str:
    raw = headers.get("set-cookie", "")
    assert raw, "no Set-Cookie header"
    return raw.split(";", 1)[0].strip()


class SeededStoreMixin:
    """Three employees, two shifts (one short-staffed), pending requests."""

    def seed(self) -> None:
        self.store = Store(":memory:")
        self.scheduler = Scheduler(self.store)
        self.today = date.today()
        self.week = self.today - timedelta(days=self.today.weekday())

        def add_employee(name, role, skills, rate):
            emp = self.store.add_employee(Employee(
                id=None, name=name, role=role, skills=tuple(skills),
                hourly_rate_cents=rate, max_weekly_minutes=2400,
                active=True))
            self.store.set_availability(emp.id, [
                Availability(employee_id=emp.id, weekday=day,
                             start_min=0, end_min=1440)
                for day in range(7)])
            return emp

        self.alice = add_employee("Alice Example", "cashier", ["pos"], 2000)
        self.bob = add_employee("Bob Example", "cashier", ["pos"], 2000)
        self.carol = add_employee("Carol Example", "cook", ["grill"], 3000)

        self.shift1 = self.store.add_shift(Shift(
            id=None, date=self.today.isoformat(), template_id=None,
            role="cashier", start_min=540, end_min=780, headcount=2,
            required_skill="pos", status="open"))
        self.shift2 = self.store.add_shift(Shift(
            id=None, date=(self.today + timedelta(days=1)).isoformat(),
            template_id=None, role="cook", start_min=600, end_min=900,
            headcount=1, required_skill="grill", status="open"))
        self.alice_assignment = self.scheduler.assign(
            self.shift1.id, self.alice.id)
        self.scheduler.assign(self.shift2.id, self.carol.id)
        self.swap = self.scheduler.request_swap(
            self.alice_assignment.id, self.bob.id)
        self.time_off = self.scheduler.request_time_off(
            self.bob.id, (self.today + timedelta(days=3)).isoformat(),
            (self.today + timedelta(days=4)).isoformat(), "family trip")


class ReportTests(SeededStoreMixin, unittest.TestCase):
    def setUp(self):
        self.seed()
        self.addCleanup(self.store.close)

    def test_escape_md_escapes_all_specials_and_newlines(self):
        raw = "a|b`c*d_e[f]g<h>i#j\\k\nl"
        escaped = reports.escape_md(raw)
        for token in (r"a\|b", r"\`c", r"\*d", r"\_e", r"\[f\]", r"\<h\>",
                      r"\#j", r"\\k", "<br>"):
            self.assertIn(token, escaped)
        self.assertNotIn("\n", escaped)

    def test_weekly_schedule_md(self):
        md = reports.weekly_schedule_md(self.store, self.today)
        self.assertIn(f"# Weekly schedule: {self.week.isoformat()}", md)
        self.assertIn("Alice Example", md)
        self.assertIn("1/2", md)          # shift1 filled/headcount
        self.assertIn("| 1 | open |", md)  # one missing, status open
        self.assertIn("**Week total:**", md)

    def test_coverage_md(self):
        md = reports.coverage_md(self.store, self.today,
                                 self.today + timedelta(days=1))
        self.assertIn("# Coverage:", md)
        # 3 slots, 2 filled, 1 missing -> 67%
        self.assertIn("| **Total** | **2** | **3** | **2** | **1** | "
                      "**67%** |", md)

    def test_labor_cost_md_uses_scheduler_totals(self):
        md = reports.labor_cost_md(self.store, self.week,
                                   self.week + timedelta(days=13))
        self.assertIn("Alice Example", md)
        self.assertIn("$80.00", md)    # 4h x $20
        self.assertIn("$150.00", md)   # Carol: 5h x $30
        self.assertIn("**$230.00**", md)

    def test_employee_hours_md(self):
        md = reports.employee_hours_md(
            self.store, self.alice.id, self.week,
            self.week + timedelta(days=13))
        self.assertIn("Hours for Alice Example", md)
        self.assertIn("**4.00**", md)
        self.assertIn("$80.00", md)

    def test_dashboard_md_numbers(self):
        summary = reports.dashboard_summary(self.store, self.today)
        self.assertEqual(summary["headcount"], 3)
        self.assertEqual(summary["shifts_next_7_days"], 2)
        self.assertEqual(summary["open_shifts_next_7_days"], 1)
        self.assertEqual(summary["unfilled_slots_next_7_days"], 1)
        self.assertEqual(summary["pending_swaps"], 1)
        self.assertEqual(summary["pending_time_off"], 1)
        expected = self.scheduler.labor_cost(
            self.week, self.week + timedelta(days=6))["totals"]["cost_cents"]
        self.assertEqual(summary["projected_weekly_cost_cents"], expected)
        md = reports.dashboard_md(self.store, self.today)
        self.assertIn("| Active employees | 3 |", md)
        self.assertIn("| Unfilled slots in next 7 days | 1 |", md)
        self.assertIn(fmt_money(expected), md)

    def test_markdown_escaping_of_employee_names(self):
        eve = self.store.add_employee(Employee(
            id=None, name="Eve | *Star* [x] <b> #tag", role="cashier",
            skills=("pos",), hourly_rate_cents=2000,
            max_weekly_minutes=2400, active=True))
        self.store.set_availability(eve.id, [
            Availability(employee_id=eve.id, weekday=day, start_min=0,
                         end_min=1440) for day in range(7)])
        self.scheduler.assign(self.shift1.id, eve.id)
        md = reports.weekly_schedule_md(self.store, self.today)
        self.assertIn(r"Eve \| \*Star\* \[x\] \<b\> \#tag", md)
        self.assertNotIn("Eve | *Star*", md)

    def test_empty_range_reports(self):
        past = self.today - timedelta(days=60)
        md = reports.labor_cost_md(self.store, past,
                                   past + timedelta(days=6))
        self.assertIn("No assigned shifts", md)
        self.assertIn("$0.00", md)


class WebTests(SeededStoreMixin, unittest.TestCase):
    def setUp(self):
        self.seed()
        self.server = make_server(self.store, "127.0.0.1", 0, TOKEN)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.05},
                                       daemon=True)
        self.thread.start()
        self.addCleanup(self._stop, self.server)
        self.addCleanup(self.store.close)

    @staticmethod
    def _stop(server):
        server.shutdown()
        server.server_close()

    # -- HTTP helpers -------------------------------------------------------
    def request(self, method, path, body=None, headers=None, port=None):
        conn = http.client.HTTPConnection("127.0.0.1", port or self.port,
                                          timeout=10)
        payload = None
        final_headers = dict(headers or {})
        if body is not None:
            payload = body if isinstance(body, (bytes, str)) \
                else urlencode(body)
            final_headers.setdefault(
                "Content-Type", "application/x-www-form-urlencoded")
        try:
            conn.request(method, path, body=payload, headers=final_headers)
            response = conn.getresponse()
            text = response.read().decode("utf-8", "replace")
            header_map = {k.lower(): v for k, v in response.getheaders()}
            return response.status, header_map, text
        finally:
            conn.close()

    def login(self, token=TOKEN, port=None):
        status, headers, body = self.request("GET", "/login", port=port)
        self.assertEqual(status, 200)
        cookie = _cookie_from(headers)
        status, headers, body = self.request(
            "POST", "/login",
            body={"token": token, "csrf_token": _csrf_from(body)},
            headers={"Cookie": cookie}, port=port)
        self.assertEqual(status, 303, body)
        self.assertEqual(headers.get("location"), "/")
        session_cookie = _cookie_from(headers)
        status, headers, body = self.request(
            "GET", "/", headers={"Cookie": session_cookie}, port=port)
        self.assertEqual(status, 200)
        return session_cookie, _csrf_from(body)

    # -- auth ---------------------------------------------------------------
    def test_empty_token_refused(self):
        for bad in ("", None):
            with self.assertRaises(ValueError):
                make_server(self.store, "127.0.0.1", 0, bad)

    def test_auth_required(self):
        status, headers, _ = self.request("GET", "/")
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("location"), "/login")
        status, _, body = self.request(
            "POST", "/employees", body={"name": "X", "role": "cashier"})
        self.assertEqual(status, 401)
        self.assertNotIn("Traceback", body)

    def test_bearer_auth_and_security_headers(self):
        status, headers, body = self.request(
            "GET", "/", headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 200)
        self.assertIn("Dashboard", body)
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(headers.get("x-frame-options"), "DENY")
        self.assertEqual(headers.get("referrer-policy"), "no-referrer")
        self.assertIn("default-src 'self'",
                      headers.get("content-security-policy", ""))
        status, _, _ = self.request(
            "GET", "/", headers={"Authorization": "Bearer wrong-token"})
        self.assertEqual(status, 401)

    def test_login_cookie_flow_and_logout(self):
        status, headers, body = self.request("GET", "/login")
        self.assertEqual(status, 200)
        self.assertNotIn(TOKEN, body)  # token never rendered / in URLs
        cookie = _cookie_from(headers)
        csrf = _csrf_from(body)
        # Wrong token -> 401, still on the login page.
        status, _, body = self.request(
            "POST", "/login",
            body={"token": "nope", "csrf_token": csrf},
            headers={"Cookie": cookie})
        self.assertEqual(status, 401)
        self.assertIn("Invalid access token", body)
        # Correct token -> 303 with a hardened session cookie.
        status, headers, _ = self.request(
            "POST", "/login",
            body={"token": TOKEN, "csrf_token": csrf},
            headers={"Cookie": cookie})
        self.assertEqual(status, 303)
        set_cookie = headers.get("set-cookie", "")
        for attribute in ("HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(attribute, set_cookie)
        session = _cookie_from(headers)
        status, _, body = self.request("GET", "/employees",
                                       headers={"Cookie": session})
        self.assertEqual(status, 200)
        self.assertIn("Alice Example", body)
        # Logout invalidates the session server-side.
        status, headers, _ = self.request(
            "POST", "/logout",
            body={"csrf_token": _csrf_from(body)},
            headers={"Cookie": session})
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("location"), "/login")
        status, headers, _ = self.request("GET", "/",
                                          headers={"Cookie": session})
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("location"), "/login")

    def test_non_ascii_token_does_not_crash(self):
        token = "tökén-✓-secret-1234567890-abcdefghij"
        server = make_server(self.store, "127.0.0.1", 0, token)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  kwargs={"poll_interval": 0.05},
                                  daemon=True)
        thread.start()
        self.addCleanup(self._stop, server)
        cookie, _ = self.login(token=token, port=port)
        self.assertTrue(cookie.startswith("sd_session="))
        # A wrong non-ASCII token is a clean 401, not a 500.
        status, headers, body = self.request("GET", "/login", port=port)
        status, _, _ = self.request(
            "POST", "/login",
            body={"token": "wröng-✗", "csrf_token": _csrf_from(body)},
            headers={"Cookie": _cookie_from(headers)}, port=port)
        self.assertEqual(status, 401)

    def test_host_allowlist(self):
        status, _, _ = self.request(
            "GET", "/", headers={"Authorization": f"Bearer {TOKEN}",
                                 "Host": "evil.example"})
        self.assertEqual(status, 403)
        # Explicitly configured hosts are accepted (e.g. Docker setups).
        server = make_server(self.store, "127.0.0.1", 0, TOKEN,
                             allowed_hosts=["shiftdesk.local"])
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  kwargs={"poll_interval": 0.05},
                                  daemon=True)
        thread.start()
        self.addCleanup(self._stop, server)
        status, _, body = self.request(
            "GET", "/", port=port,
            headers={"Authorization": f"Bearer {TOKEN}",
                     "Host": f"shiftdesk.local:{port}"})
        self.assertEqual(status, 200)
        self.assertIn("Dashboard", body)

    # -- CSRF / limits --------------------------------------------------------
    def test_csrf_required_on_posts(self):
        cookie, csrf = self.login()
        form = {"name": "Mallory Example", "role": "cashier",
                "skills": "pos", "hourly_rate_cents": "2000",
                "max_weekly_minutes": "2400", "active": "on"}
        status, _, _ = self.request("POST", "/employees", body=form,
                                    headers={"Cookie": cookie})
        self.assertEqual(status, 403)  # missing CSRF token
        status, _, _ = self.request(
            "POST", "/employees",
            body={**form, "csrf_token": "forged"},
            headers={"Cookie": cookie})
        self.assertEqual(status, 403)  # wrong CSRF token
        names = [e.name for e in self.store.list_employees()]
        self.assertNotIn("Mallory Example", names)
        self.assertTrue(csrf)

    def test_body_cap_and_method_not_allowed(self):
        big = b"x=" + b"A" * (MAX_BODY_BYTES + 1024)
        status, _, body = self.request("POST", "/login", body=big)
        self.assertEqual(status, 413)
        self.assertNotIn("Traceback", body)
        status, headers, _ = self.request(
            "PUT", "/", headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 405)
        self.assertIn("GET", headers.get("allow", ""))

    # -- workflows ------------------------------------------------------------
    def test_add_employee_via_post_prg(self):
        cookie, csrf = self.login()
        status, headers, _ = self.request(
            "POST", "/employees",
            body={"csrf_token": csrf, "name": "Dana Example",
                  "role": "cashier", "skills": "pos, returns",
                  "hourly_rate_cents": "2100", "max_weekly_minutes": "2400",
                  "active": "on"},
            headers={"Cookie": cookie})
        self.assertEqual(status, 303)  # Post/Redirect/Get
        self.assertEqual(headers.get("location"), "/employees?msg=added")
        status, _, body = self.request(
            "GET", headers["location"], headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn("Dana Example", body)
        self.assertIn("Employee added.", body)
        self.assertIn("Dana Example",
                      [e.name for e in self.store.list_employees()])
        # Invalid input re-renders with a safe error, no traceback.
        status, _, body = self.request(
            "POST", "/employees",
            body={"csrf_token": csrf, "name": "", "role": "cashier",
                  "hourly_rate_cents": "not-a-number",
                  "max_weekly_minutes": "2400"},
            headers={"Cookie": cookie})
        self.assertEqual(status, 400)
        self.assertNotIn("Traceback", body)

    def test_xss_name_escaped_in_html(self):
        self.store.add_employee(Employee(
            id=None, name="<script>alert(1)</script>", role="cashier",
            skills=(), hourly_rate_cents=1000, max_weekly_minutes=2400,
            active=True))
        status, _, body = self.request(
            "GET", "/employees",
            headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 200)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body)
        self.assertNotIn("<script>alert(1)</script>", body)

    def test_schedule_generate_auto_assign_publish(self):
        self.store.add_template(ShiftTemplate(
            id=None, name="Monday cashier", role="cashier", weekday=0,
            start_min=540, end_min=780, headcount=1, required_skill="pos"))
        cookie, csrf = self.login()
        week = (self.week + timedelta(days=14)).isoformat()
        for action in ("generate", "auto-assign", "publish"):
            status, headers, body = self.request(
                "POST", f"/schedule/{action}",
                body={"csrf_token": csrf, "week": week},
                headers={"Cookie": cookie})
            self.assertEqual(status, 303, (action, body))
            self.assertIn(f"week={week}", headers.get("location", ""))
        monday = self.week + timedelta(days=14)
        shifts = self.store.list_shifts(monday.isoformat(),
                                        monday.isoformat())
        self.assertEqual(len(shifts), 1)
        self.assertEqual(shifts[0].status, "published")
        self.assertEqual(len(self.store.list_assignments(shifts[0].id)), 1)
        status, _, body = self.request(
            "GET", f"/schedule?week={week}", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn("published", body)

    def test_assign_and_unassign_via_web(self):
        cookie, csrf = self.login()
        status, headers, body = self.request(
            "POST", "/shifts/assign",
            body={"csrf_token": csrf, "shift_id": str(self.shift1.id),
                  "employee_id": str(self.bob.id)},
            headers={"Cookie": cookie})
        self.assertEqual(status, 303, body)
        assignments = self.store.list_assignments(self.shift1.id)
        self.assertEqual({a.employee_id for a in assignments},
                         {self.alice.id, self.bob.id})
        bob_assignment = next(a for a in assignments
                              if a.employee_id == self.bob.id)
        status, _, body = self.request(
            "POST", "/shifts/unassign",
            body={"csrf_token": csrf,
                  "assignment_id": str(bob_assignment.id),
                  "shift_id": str(self.shift1.id),
                  "employee_id": str(self.bob.id)},
            headers={"Cookie": cookie})
        self.assertEqual(status, 303, body)
        self.assertEqual(
            {a.employee_id
             for a in self.store.list_assignments(self.shift1.id)},
            {self.alice.id})

    def test_swap_and_time_off_decisions_via_web(self):
        cookie, csrf = self.login()
        status, _, body = self.request("GET", "/swaps",
                                       headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn("Alice Example", body)
        status, _, body = self.request(
            "POST", "/swaps/approve",
            body={"csrf_token": csrf, "swap_id": str(self.swap.id)},
            headers={"Cookie": cookie})
        self.assertEqual(status, 303, body)
        self.assertEqual(self.store.get_swap(self.swap.id).status,
                         "approved")
        # Approval declines the old assignment and creates Bob's.
        self.assertEqual(
            self.store.get_assignment(self.alice_assignment.id).status,
            "declined")
        active = [a for a in self.store.list_assignments(self.shift1.id)
                  if a.status in ("assigned", "confirmed")]
        self.assertEqual({a.employee_id for a in active}, {self.bob.id})
        # Request then approve time off through the UI.
        status, _, body = self.request(
            "POST", "/time-off/request",
            body={"csrf_token": csrf, "employee_id": str(self.carol.id),
                  "start_date": (self.today + timedelta(days=10)).isoformat(),
                  "end_date": (self.today + timedelta(days=11)).isoformat(),
                  "reason": "rest"},
            headers={"Cookie": cookie})
        self.assertEqual(status, 303, body)
        status, _, body = self.request(
            "POST", "/time-off/approve",
            body={"csrf_token": csrf,
                  "time_off_id": str(self.time_off.id)},
            headers={"Cookie": cookie})
        self.assertEqual(status, 303, body)
        self.assertEqual(self.store.get_time_off(self.time_off.id).status,
                         "approved")
        status, _, body = self.request("GET", "/time-off",
                                       headers={"Cookie": cookie})
        self.assertIn("Carol Example", body)

    def test_reports_page_and_dashboard_numbers(self):
        cookie, _ = self.login()
        status, _, body = self.request("GET", "/", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn("Active employees", body)
        self.assertIn("Pending swap", body)
        start = self.week.isoformat()
        end = (self.week + timedelta(days=13)).isoformat()
        status, _, body = self.request(
            "GET", f"/reports?from={start}&to={end}"
                   f"&employee_id={self.alice.id}",
            headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        for expected in ("Coverage", "Labor cost", "$230.00",
                         "Hours for Alice Example", "Weekly schedule"):
            self.assertIn(expected, body)

    def test_unknown_page_clean_404(self):
        status, _, body = self.request(
            "GET", "/no-such-page",
            headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 404)
        self.assertNotIn("Traceback", body)


if __name__ == "__main__":
    unittest.main()
