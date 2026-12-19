"""Regression tests for the independent-review / QA findings.

Each test class maps to a numbered finding in the review.  All data is
fictional.  2026-12-21 is a Monday.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import io
import os
import re
import sqlite3
import stat
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from unittest import mock
from urllib.parse import urlencode

from shiftdesk import cli, reports
from shiftdesk.domain import (MAX_ID, Availability, Employee, Shift,
                              ShiftTemplate, TimeOff)
from shiftdesk.errors import ConflictError, NotFoundError, ValidationError
from shiftdesk.io_csv import (export_employees, export_templates,
                              import_employees, import_templates)
from shiftdesk.services import Scheduler
from shiftdesk.store import Store
from shiftdesk.web import MAX_SESSIONS, make_server

MONDAY = "2026-12-21"
TUESDAY = "2026-12-22"
SUNDAY = "2026-12-27"
TOKEN = "test-token-1234567890-abcdefghij"  # >= 32 chars


class Base(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.scheduler = Scheduler(self.store)
        self.addCleanup(self.store.close)

    def make_employee(self, name="Demo Worker", role="cashier",
                      skills=("pos",), rate=5000, cap=2400):
        emp = self.store.add_employee(Employee(
            id=None, name=name, role=role, skills=tuple(skills),
            hourly_rate_cents=rate, max_weekly_minutes=cap, active=True))
        self.store.set_availability(emp.id, [
            Availability(employee_id=emp.id, weekday=day, start_min=0,
                         end_min=1440) for day in range(7)])
        return emp

    def make_shift(self, day=MONDAY, role="cashier", headcount=1,
                   skill="pos", start=540, end=780, status="open"):
        return self.store.add_shift(Shift(
            id=None, date=day, template_id=None, role=role, start_min=start,
            end_min=end, headcount=headcount, required_skill=skill,
            status=status))

    def run_cli(self, *argv, db=":memory:"):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["--db", db, *argv])
        return code, out.getvalue(), err.getvalue()


class TestPublishCancelled(Base):
    """Finding 1: publish must not resurrect cancelled shifts; atomic."""

    def test_publish_range_skips_cancelled(self):
        open_shift = self.make_shift()
        cancelled = self.make_shift(day=TUESDAY, status="cancelled")
        result = self.scheduler.publish_range(MONDAY, SUNDAY)
        self.assertEqual(result["published"], 1)
        self.assertEqual(result["skipped_cancelled"], 1)
        self.assertEqual(self.store.get_shift(open_shift.id).status,
                         "published")
        self.assertEqual(self.store.get_shift(cancelled.id).status,
                         "cancelled")

    def test_publish_range_is_atomic(self):
        first = self.make_shift()
        second = self.make_shift(day=TUESDAY)
        original = self.store.set_shift_status
        calls = []

        def flaky(shift_id, status):
            calls.append(shift_id)
            if len(calls) == 2:
                raise RuntimeError("boom")
            return original(shift_id, status)

        with mock.patch.object(self.store, "set_shift_status", flaky):
            with self.assertRaises(RuntimeError):
                self.scheduler.publish_range(MONDAY, SUNDAY)
        self.assertEqual(self.store.get_shift(first.id).status, "open")
        self.assertEqual(self.store.get_shift(second.id).status, "open")

    def test_cli_publish_skips_cancelled(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "t.db")
            store = Store(db)
            scheduler = Scheduler(store)
            emp = store.add_employee(Employee(
                id=None, name="Demo A", role="cashier", skills=("pos",),
                hourly_rate_cents=1000, max_weekly_minutes=2400))
            open_shift = store.add_shift(Shift(
                id=None, date=MONDAY, template_id=None, role="cashier",
                start_min=540, end_min=780, headcount=1,
                required_skill="pos", status="open"))
            cancelled = store.add_shift(Shift(
                id=None, date=TUESDAY, template_id=None, role="cashier",
                start_min=540, end_min=780, headcount=1,
                required_skill="pos", status="cancelled"))
            store.close()
            code, out, _ = self.run_cli(
                "publish", "--from", MONDAY, "--to", SUNDAY, db=db)
            self.assertEqual(code, 0, out)
            self.assertIn("Published 1", out)
            store = Store(db)
            self.assertEqual(store.get_shift(open_shift.id).status,
                             "published")
            self.assertEqual(store.get_shift(cancelled.id).status,
                             "cancelled")
            store.close()


class TestSwapCancelled(Base):
    """Finding 2: swaps onto cancelled shifts are rejected."""

    def test_request_swap_on_cancelled_shift(self):
        emp = self.make_employee()
        shift = self.make_shift()
        assignment = self.scheduler.assign(shift.id, emp.id)
        self.store.set_shift_status(shift.id, "cancelled")
        with self.assertRaises(ConflictError):
            self.scheduler.request_swap(assignment.id)

    def test_approve_swap_on_cancelled_shift(self):
        emp = self.make_employee(name="Demo A")
        other = self.make_employee(name="Demo B")
        shift = self.make_shift()
        assignment = self.scheduler.assign(shift.id, emp.id)
        swap = self.scheduler.request_swap(assignment.id, other.id)
        self.store.set_shift_status(shift.id, "cancelled")
        with self.assertRaises(ConflictError):
            self.scheduler.approve_swap(swap.id)
        self.assertEqual(self.store.get_swap(swap.id).status, "pending")

    def test_eligibility_cancelled_reason(self):
        emp = self.make_employee()
        shift = self.make_shift(status="cancelled")
        ok, reason = self.scheduler.eligibility(emp, shift)
        self.assertFalse(ok)
        self.assertIn("cancelled", reason)


class TestDeclinedIsFinal(Base):
    """Finding 3: declined employees are not auto-reassigned."""

    def test_auto_assign_skips_declined(self):
        emp = self.make_employee()
        shift = self.make_shift()
        assignment = self.scheduler.assign(shift.id, emp.id)
        self.scheduler.decline_assignment(assignment.id)
        result = self.scheduler.auto_assign(MONDAY, SUNDAY)
        self.assertEqual(result["assigned"], 0)
        self.assertEqual(len(result["unfilled"]), 1)
        reasons = result["unfilled"][0]["reasons"]
        self.assertTrue(any("declined" in r for r in reasons), reasons)
        self.assertEqual(
            self.store.get_assignment(assignment.id).status, "declined")

    def test_manual_assign_declined_needs_force(self):
        emp = self.make_employee()
        shift = self.make_shift()
        assignment = self.scheduler.assign(shift.id, emp.id)
        self.scheduler.decline_assignment(assignment.id)
        with self.assertRaises(ConflictError):
            self.scheduler.assign(shift.id, emp.id)
        revived = self.scheduler.assign(shift.id, emp.id, force=True)
        self.assertEqual(revived.id, assignment.id)
        self.assertEqual(revived.status, "assigned")

    def test_open_swap_skips_declined(self):
        holder = self.make_employee(name="Demo Holder", rate=9000)
        declined = self.make_employee(name="Demo Declined", rate=1000)
        replacement = self.make_employee(name="Demo Replacement", rate=8000)
        shift = self.make_shift()
        first = self.scheduler.assign(shift.id, declined.id)
        self.scheduler.decline_assignment(first.id)
        assignment = self.scheduler.assign(shift.id, holder.id)
        swap = self.scheduler.request_swap(assignment.id)  # open swap
        created = self.scheduler.approve_swap(swap.id)
        self.assertEqual(created.employee_id, replacement.id)

    def test_directed_swap_to_declined_rejected(self):
        holder = self.make_employee(name="Demo Holder")
        declined = self.make_employee(name="Demo Declined")
        shift = self.make_shift()
        first = self.scheduler.assign(shift.id, declined.id)
        self.scheduler.decline_assignment(first.id)
        assignment = self.scheduler.assign(shift.id, holder.id)
        swap = self.scheduler.request_swap(assignment.id, declined.id)
        with self.assertRaises(ConflictError):
            self.scheduler.approve_swap(swap.id)


class TestReportRangeCap(Base):
    """Finding 4: report ranges are capped at 366 days."""

    def test_coverage_md_cap(self):
        with self.assertRaises(ValidationError):
            reports.coverage_md(self.store, "2026-01-01", "2027-01-02")
        md = reports.coverage_md(self.store, "2026-01-01", "2027-01-01")
        self.assertIn("# Coverage:", md)  # exactly 366 days is allowed

    def test_employee_hours_and_labor_cost_cap(self):
        emp = self.make_employee()
        with self.assertRaises(ValidationError):
            reports.employee_hours_md(
                self.store, emp.id, "2020-01-01", "2030-01-01")
        with self.assertRaises(ValidationError):
            reports.labor_cost_md(self.store, "2020-01-01", "2030-01-01")

    def test_cli_report_coverage_cap(self):
        code, _, err = self.run_cli(
            "report", "coverage", "--from", "2020-01-01", "--to",
            "2030-01-01")
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)
        self.assertNotIn("Traceback", err)


class TestCancelledExcludedFromTotals(Base):
    """Finding 5: cancelled shifts do not count as assigned minutes."""

    def test_weekly_assigned_minutes_excludes_cancelled(self):
        emp = self.make_employee()
        shift = self.make_shift()  # 240 minutes
        self.scheduler.assign(shift.id, emp.id)
        self.assertEqual(
            self.store.weekly_assigned_minutes(emp.id, MONDAY), 240)
        self.store.set_shift_status(shift.id, "cancelled")
        self.assertEqual(
            self.store.weekly_assigned_minutes(emp.id, MONDAY), 0)

    def test_weekly_schedule_totals_exclude_cancelled(self):
        emp = self.make_employee()
        shift = self.make_shift(headcount=1)
        self.scheduler.assign(shift.id, emp.id)
        self.make_shift(day=TUESDAY, headcount=5, status="cancelled")
        md = reports.weekly_schedule_md(self.store, MONDAY)
        self.assertIn("**Week total:** 1/1 slots filled, 0 missing.", md)


class TestNestedTransactionsAndLocks(Base):
    """Findings 8/9: savepoints, clean lock errors."""

    def test_inner_rollback_keeps_outer_work(self):
        with self.store.transaction():
            kept = self.store.add_employee(Employee(
                id=None, name="Demo Kept", role="cashier"))
            with self.assertRaises(RuntimeError):
                with self.store.transaction():
                    self.store.add_employee(Employee(
                        id=None, name="Demo Rolled Back", role="cashier"))
                    raise RuntimeError("boom")
        names = [e.name for e in self.store.list_employees()]
        self.assertEqual(names, ["Demo Kept"])
        self.assertIsNotNone(self.store.get_employee(kept.id))

    def test_outer_rollback_undoes_inner_commit(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                with self.store.transaction():
                    self.store.add_employee(Employee(
                        id=None, name="Demo Gone", role="cashier"))
                raise RuntimeError("boom")
        self.assertEqual(self.store.list_employees(), [])
        # Depth is reset: the store still works afterwards.
        self.store.add_employee(Employee(
            id=None, name="Demo After", role="cashier"))
        self.assertEqual(len(self.store.list_employees()), 1)

    def test_lock_contention_is_clean_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "locked.db")
            store = Store(db)
            store._conn.execute("PRAGMA busy_timeout = 100")
            other = sqlite3.connect(db, isolation_level=None)
            other.execute("BEGIN IMMEDIATE")
            try:
                with self.assertRaises(ConflictError) as ctx:
                    with store.transaction():
                        pass
                self.assertIn("busy", str(ctx.exception))
            finally:
                other.execute("ROLLBACK")
                other.close()
                store.close()


class TestNormalization(Base):
    """Finding 10: role/skill case normalization at the domain boundary."""

    def test_domain_normalizes_role_and_skills(self):
        emp = Employee(id=None, name=" Alice ", role=" Cashier ",
                       skills=("POS", " pos ", "Returns"))
        self.assertEqual(emp.name, "Alice")  # names keep case
        self.assertEqual(emp.role, "cashier")
        self.assertEqual(emp.skills, ("pos", "returns"))
        shift = Shift(id=None, date=MONDAY, template_id=None,
                      role="CASHIER", start_min=540, end_min=780,
                      required_skill=" PoS ")
        self.assertEqual(shift.role, "cashier")
        self.assertEqual(shift.required_skill, "pos")
        template = ShiftTemplate(id=None, name="T", role="Cook", weekday=0,
                                 start_min=540, end_min=780,
                                 required_skill="GRILL")
        self.assertEqual((template.role, template.required_skill),
                         ("cook", "grill"))

    def test_eligibility_across_entry_points(self):
        emp = self.make_employee(role="Cashier", skills=("POS",))
        shift = self.make_shift(role="CASHIER", skill="Pos")
        ok, reason = self.scheduler.eligibility(emp, shift)
        self.assertTrue(ok, reason)

    def test_csv_import_normalizes(self):
        text = ("name,role,skills,hourly_rate_cents,max_weekly_minutes,"
                "active\nDemo A,Cashier,POS;Returns,2000,2400,true\n")
        result = import_employees(self.store, text)
        self.assertEqual(result["imported"], 1)
        emp = self.store.list_employees()[0]
        self.assertEqual(emp.role, "cashier")
        self.assertEqual(emp.skills, ("pos", "returns"))


class TestBadInputNoTraceback(Base):
    """Finding 11: huge ids and calendar-edge dates fail cleanly."""

    def test_huge_ids(self):
        huge = MAX_ID + 1
        with self.assertRaises(ValidationError):
            Employee(id=huge, name="Demo A", role="cashier")
        with self.assertRaises(ValidationError):
            self.store.get_employee(huge)
        with self.assertRaises(ValidationError):
            self.store.get_shift(10**30)
        with self.assertRaises(ValidationError):
            self.scheduler.assign(huge, 1)
        code, _, err = self.run_cli(
            "assign", "--shift", str(huge), "--employee", "1")
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)
        self.assertNotIn("Traceback", err)

    def test_generate_at_calendar_edge(self):
        self.store.add_template(ShiftTemplate(
            id=None, name="Last", role="cashier", weekday=4,  # Friday
            start_min=540, end_min=780, headcount=1, required_skill="pos"))
        result = self.scheduler.generate_shifts("9999-12-31", "9999-12-31")
        self.assertEqual(result["created"], 1)

    def test_coverage_and_eligibility_at_calendar_edge(self):
        emp = self.make_employee()
        shift = self.make_shift(day="9999-12-31")
        ok, reason = self.scheduler.eligibility(emp, shift)
        self.assertTrue(ok, reason)
        md = reports.coverage_md(self.store, "9999-12-31", "9999-12-31")
        self.assertIn("9999-12-31", md)
        self.assertEqual(
            self.store.weekly_assigned_minutes(emp.id, "9999-12-31"), 0)

    def test_cli_import_invalid_utf8_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bad.csv")
            with open(path, "wb") as fh:
                fh.write(b"name,role\n\xff\xfe,cashier\n")
            code, _, err = self.run_cli(
                "import", "employees", "--in", path,
                db=os.path.join(tmp, "t.db"))
            self.assertEqual(code, 1)
            self.assertIn("Error:", err)
            self.assertNotIn("Traceback", err)


class TestControlCharacters(Base):
    """Finding 13: C0 controls rejected in name/role/skill/reason."""

    def test_domain_rejects_controls(self):
        for kwargs in (
                {"name": "Demo\x1b[31mRed", "role": "cashier"},
                {"name": "Demo\nName", "role": "cashier"},
                {"name": "Demo Name\t", "role": "cashier"},
                {"name": "Demo Name", "role": "cash\tier"},
                {"name": "Demo Name", "role": "cashier",
                 "skills": ("po\ns",)}):
            with self.assertRaises(ValidationError, msg=repr(kwargs)):
                Employee(id=None, **kwargs)
        with self.assertRaises(ValidationError):
            TimeOff(id=None, employee_id=1, start_date=MONDAY,
                    end_date=TUESDAY, reason="rest\x07now")
        with self.assertRaises(ValidationError):
            Shift(id=None, date=MONDAY, template_id=None, role="cashier",
                  start_min=540, end_min=780, required_skill="po\rs")


class TestCsvRoundTrip(Base):
    """Finding 14: ';' in skills rejected; quote-guard round-trips."""

    def test_semicolon_skill_rejected(self):
        with self.assertRaises(ValidationError):
            Employee(id=None, name="Demo A", role="cashier",
                     skills=("a;b",))
        with self.assertRaises(ValidationError):
            ShiftTemplate(id=None, name="T", role="cashier", weekday=0,
                          start_min=540, end_min=780, required_skill="a;b")

    def test_formula_and_quote_values_round_trip(self):
        originals = [
            ("=cmd", ("pos",)),
            ("'=cmd", ("pos",)),
            ("''=cmd", ("pos",)),
            ("Demo D", ("=cmd",)),
            ("Demo E", ("'=cmd",)),
            ("Demo F", ("pos", "'=cmd")),
            ("Demo G", ("pos", "=cmd")),
            ("+cmd", ("@cmd",)),
        ]
        for name, skills in originals:
            self.store.add_employee(Employee(
                id=None, name=name, role="cashier", skills=skills,
                hourly_rate_cents=1000, max_weekly_minutes=2400))
        exported = export_employees(self.store)
        fresh = Store(":memory:")
        self.addCleanup(fresh.close)
        result = import_employees(fresh, exported)
        self.assertEqual(result["errors"], [], exported)
        got = {(e.name, e.skills) for e in fresh.list_employees()}
        self.assertEqual(got, set(originals))

    def test_template_round_trip(self):
        self.store.add_template(ShiftTemplate(
            id=None, name="'=cmd", role="cashier", weekday=0, start_min=540,
            end_min=780, headcount=1, required_skill="'=cmd"))
        exported = export_templates(self.store)
        fresh = Store(":memory:")
        self.addCleanup(fresh.close)
        result = import_templates(fresh, exported)
        self.assertEqual(result["errors"], [], exported)
        template = fresh.list_templates()[0]
        self.assertEqual(template.name, "'=cmd")
        self.assertEqual(template.required_skill, "'=cmd")


class TestHardening(Base):
    """Finding 15 (non-web parts)."""

    def test_db_file_created_owner_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "private.db")
            with Store(db):
                pass
            mode = stat.S_IMODE(os.stat(db).st_mode)
            self.assertEqual(mode, 0o600)

    def test_cli_import_size_cap_before_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "big.csv")
            with open(path, "wb") as fh:
                fh.write(b"x" * 5_000_001)
            code, _, err = self.run_cli(
                "import", "employees", "--in", path,
                db=os.path.join(tmp, "t.db"))
            self.assertEqual(code, 1)
            self.assertIn("too large", err)

    def test_employee_hours_md_not_found_and_overtime_pay(self):
        with self.assertRaises(NotFoundError):
            reports.employee_hours_md(self.store, 9999, MONDAY, SUNDAY)
        emp = self.make_employee(rate=2000, cap=0)  # $20/h, no cap
        monday = date(2026, 12, 21)
        for offset in range(5):  # Mon-Fri, 9h each = 45h, 5h overtime
            shift = self.make_shift(
                day=(monday + timedelta(days=offset)).isoformat(),
                start=540, end=1080)
            self.scheduler.assign(shift.id, emp.id)
        md = reports.employee_hours_md(self.store, emp.id, MONDAY, SUNDAY)
        # 40h * $20 + 5h * $30 = $950, consistent with labor_cost.
        self.assertIn("$950.00", md)
        self.assertIn("overtime", md)

    def test_cli_serve_short_token_refused(self):
        with mock.patch.dict(os.environ, {"SHIFT_DESK_TOKEN": "short"}):
            code, _, err = self.run_cli("serve")
        self.assertEqual(code, 1)
        self.assertIn("32", err)
        self.assertNotIn("Traceback", err)


class TestCliShiftsOverlay(Base):
    """QA defect: declined assignments excluded from shifts list overlay."""

    def test_declined_not_in_assigned_overlay(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "t.db")
            store = Store(db)
            scheduler = Scheduler(store)
            emp = store.add_employee(Employee(
                id=None, name="Demo A", role="cashier", skills=("pos",),
                hourly_rate_cents=1000, max_weekly_minutes=2400))
            store.set_availability(emp.id, [
                Availability(employee_id=emp.id, weekday=day, start_min=0,
                             end_min=1440) for day in range(7)])
            shift = store.add_shift(Shift(
                id=None, date=MONDAY, template_id=None, role="cashier",
                start_min=540, end_min=780, headcount=1,
                required_skill="pos", status="open"))
            assignment = scheduler.assign(shift.id, emp.id)
            scheduler.decline_assignment(assignment.id)
            store.close()
            code, out, _ = self.run_cli(
                "shifts", "list", "--from", MONDAY, "--to", SUNDAY, db=db)
            self.assertEqual(code, 0, out)
            self.assertIn("assigned_employee_ids=-", out)
            self.assertNotIn(f"assigned_employee_ids={emp.id}", out)


class WebBase(Base):
    def setUp(self):
        super().setUp()
        self.emp = self.make_employee(name="Demo Alice")
        self.shift = self.make_shift()
        self.server = make_server(self.store, "127.0.0.1", 0, TOKEN)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()

    def request(self, method, path, body=None, headers=None,
                content_type="application/x-www-form-urlencoded"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=10)
        payload = None
        final = dict(headers or {})
        if body is not None:
            payload = body if isinstance(body, (bytes, str)) \
                else urlencode(body)
            if content_type is not None:
                final.setdefault("Content-Type", content_type)
        try:
            conn.request(method, path, body=payload, headers=final)
            response = conn.getresponse()
            text = response.read().decode("utf-8", "replace")
            header_map = {k.lower(): v for k, v in response.getheaders()}
            return response.status, header_map, text
        finally:
            conn.close()

    def login(self):
        status, headers, body = self.request("GET", "/login")
        self.assertEqual(status, 200)
        cookie = headers["set-cookie"].split(";", 1)[0]
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', body).group(1)
        status, headers, _ = self.request(
            "POST", "/login", body={"token": TOKEN, "csrf_token": csrf},
            headers={"Cookie": cookie})
        self.assertEqual(status, 303)
        session = headers["set-cookie"].split(";", 1)[0]
        status, _, body = self.request(
            "GET", "/", headers={"Cookie": session})
        self.assertEqual(status, 200)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', body).group(1)
        return session, csrf


class TestWebTokenAndCsrf(WebBase):
    """Findings 6/7: token length, CSRF secret, Bearer behavior."""

    def test_short_token_refused(self):
        for bad in ("x", "a" * 31):
            with self.assertRaises(ValueError) as ctx:
                make_server(self.store, "127.0.0.1", 0, bad)
            self.assertIn("32", str(ctx.exception))
        server = make_server(self.store, "127.0.0.1", 0, "a" * 32)
        server.server_close()

    def test_csrf_not_derived_from_auth_token(self):
        session, csrf = self.login()
        session_id = session.split("=", 1)[1]
        forged = hmac.new(TOKEN.encode(), b"csrf:" + session_id.encode(),
                          hashlib.sha256).hexdigest()
        self.assertNotEqual(csrf, forged)
        expected = hmac.new(self.server.csrf_secret,
                            b"csrf:" + session_id.encode(),
                            hashlib.sha256).hexdigest()
        self.assertEqual(csrf, expected)

    def test_bearer_post_no_csrf_no_session(self):
        before = len(self.server.sessions)
        status, headers, body = self.request(
            "GET", "/", headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 200)
        self.assertNotIn("set-cookie", headers)
        status, headers, _ = self.request(
            "POST", "/employees",
            body={"name": "Demo Bearer", "role": "Cashier",
                  "skills": "POS", "hourly_rate_cents": "2000",
                  "max_weekly_minutes": "2400", "active": "on"},
            headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 303)
        self.assertNotIn("set-cookie", headers)
        self.assertEqual(len(self.server.sessions), before)
        added = [e for e in self.store.list_employees()
                 if e.name == "Demo Bearer"]
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0].role, "cashier")  # normalized (finding 10)
        self.assertEqual(added[0].skills, ("pos",))

    def test_session_cap_and_expiry(self):
        now = time.monotonic()
        with self.server.lock:
            for i in range(MAX_SESSIONS + 50):
                self.server.sessions[f"fake-{i}"] = now + 3600
        session, _ = self.login()
        self.assertLessEqual(len(self.server.sessions), MAX_SESSIONS)
        # Expire the real session: next request redirects to login.
        session_id = session.split("=", 1)[1]
        with self.server.lock:
            self.server.sessions[session_id] = time.monotonic() - 1
        status, headers, _ = self.request(
            "GET", "/", headers={"Cookie": session})
        self.assertEqual(status, 303)
        self.assertEqual(headers.get("location"), "/login")


class TestWebHardening(WebBase):
    """Findings 4/11/12/15 (web parts)."""

    def test_reports_range_cap_400(self):
        session, _ = self.login()
        status, _, body = self.request(
            "GET", "/reports?from=2020-01-01&to=2030-01-01",
            headers={"Cookie": session})
        self.assertEqual(status, 400)
        self.assertNotIn("Traceback", body)

    def test_huge_id_form_400_not_500(self):
        session, csrf = self.login()
        status, _, body = self.request(
            "POST", "/shifts/assign",
            body={"csrf_token": csrf, "shift_id": str(10**30),
                  "employee_id": str(self.emp.id)},
            headers={"Cookie": session})
        self.assertEqual(status, 400)
        self.assertNotIn("Traceback", body)

    def test_post_requires_form_content_type(self):
        status, _, _ = self.request(
            "POST", "/login", body="token=x", content_type="text/plain")
        self.assertEqual(status, 415)
        status, _, _ = self.request(
            "POST", "/login", body="token=x", content_type=None)
        self.assertEqual(status, 415)

    def test_time_off_approval_surfaces_conflicts(self):
        assignment = self.scheduler.assign(self.shift.id, self.emp.id)
        request = self.scheduler.request_time_off(
            self.emp.id, MONDAY, TUESDAY, "rest")
        session, csrf = self.login()
        status, headers, _ = self.request(
            "POST", "/time-off/approve",
            body={"csrf_token": csrf, "time_off_id": str(request.id)},
            headers={"Cookie": session})
        self.assertEqual(status, 303)
        location = headers.get("location", "")
        self.assertIn(f"conflicts={assignment.id}", location)
        status, _, body = self.request(
            "GET", location, headers={"Cookie": session})
        self.assertEqual(status, 200)
        self.assertIn("Warning", body)
        self.assertIn(str(assignment.id), body)


if __name__ == "__main__":
    unittest.main()
