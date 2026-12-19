"""CLI tests for GymDesk Pro (Builder D).

Every test drives ``gymdesk.cli.main`` in-process against a fresh
temporary SQLite database and asserts on exit codes, stdout, and
stderr. Dates are pinned with explicit flags so nothing depends on
the wall clock except where a default is itself under test.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from gymdesk import __version__  # noqa: E402
from gymdesk.cli import build_parser, main  # noqa: E402


def _parse_id(output: str) -> int:
    match = re.search(r"(?:^|\s)id=(\d+)", output)
    assert match, f"no id= in output: {output!r}"
    return int(match.group(1))


class CliTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = str(Path(self._tmp.name) / "gym.db")

    def run_cli(self, *args, stdin_text=None, env=None):
        """Run main() with --db prepended; return (code, out, err)."""
        out, err = io.StringIO(), io.StringIO()
        argv = ["--db", self.db, *args]
        patches = []
        if stdin_text is not None:
            patches.append(mock.patch.object(
                sys, "stdin", io.StringIO(stdin_text)))
        if env is not None:
            patches.append(mock.patch.dict(os.environ, env, clear=False))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        try:
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                code = main(argv)
        except SystemExit as exc:  # argparse usage errors / --help
            code = exc.code if isinstance(exc.code, int) else 2
        return code, out.getvalue(), err.getvalue()

    def ok(self, *args, **kwargs):
        code, out, err = self.run_cli(*args, **kwargs)
        self.assertEqual(code, 0, f"{args} -> {code}, stderr={err!r}")
        self.assertEqual(err, "")
        return out

    def fails(self, *args, code=1, **kwargs):
        got, out, err = self.run_cli(*args, **kwargs)
        self.assertEqual(got, code, f"{args} -> {got}, out={out!r} err={err!r}")
        self.assertNotIn("Traceback", err)
        return out, err

    # -- shared fixtures -------------------------------------------------

    def add_plan(self, name="Monthly", days="30", price="5000", **extra):
        args = ["plan-add", "--name", name, "--duration-days", days,
                "--price-cents", price]
        for key, value in extra.items():
            args += [f"--{key.replace('_', '-')}", str(value)]
        return _parse_id(self.ok(*args))

    def add_member(self, name="Sam Member", **extra):
        args = ["member-add", "--name", name,
                "--joined-on", extra.pop("joined_on", "2026-01-01")]
        for key, value in extra.items():
            args += [f"--{key.replace('_', '-')}", str(value)]
        return _parse_id(self.ok(*args))

    def add_trainer(self, name="Alex Coach", specialty="Spin"):
        return _parse_id(self.ok(
            "trainer-add", "--name", name, "--specialty", specialty))

    def add_subscription(self, member_id, plan_id, start="2026-01-01"):
        out = self.ok("subscription-add", "--member-id", str(member_id),
                      "--plan-id", str(plan_id), "--start-on", start)
        return _parse_id(out), out

    def basic_gym(self):
        """Plan 1 (30d/5000), member 1, trainer 1, subscription 1."""
        plan_id = self.add_plan()
        member_id = self.add_member()
        trainer_id = self.add_trainer()
        sub_id, _ = self.add_subscription(member_id, plan_id)
        return plan_id, member_id, trainer_id, sub_id

    def add_session(self, trainer_id=1, capacity="1", on="2026-01-05",
                    start="18:30", title="Spin"):
        out = self.ok("session-add", "--trainer-id", str(trainer_id),
                      "--title", title, "--session-on", on,
                      "--start-time", start, "--duration-min", "45",
                      "--capacity", capacity, "--room", "Studio")
        return _parse_id(out)


class TestInitDemoDashboard(CliTestCase):
    def test_init_creates_schema_and_shows_zero_counts(self):
        out = self.ok("init")
        self.assertIn("Initialized GymDesk database at", out)
        for table in ("members", "plans", "trainers", "subscriptions",
                      "class_sessions", "bookings", "checkins", "payments"):
            self.assertIn(f"{table}=0", out)

    def test_init_is_idempotent_and_keeps_data(self):
        self.ok("init")
        self.add_member()
        out = self.ok("init")
        self.assertIn("members=1", out)

    def test_demo_seeds_labelled_fictional_data(self):
        out = self.ok("demo")
        self.assertIn("DEMO", out)
        self.assertIn("members=6", out)
        self.assertIn("plans=3", out)
        self.assertIn("trainers=2", out)
        members = self.ok("member-list")
        self.assertEqual(members.count("DEMO"), 6)
        self.assertIn("DEMO", self.ok("plan-list"))
        self.assertIn("DEMO", self.ok("trainer-list"))
        sessions = self.ok("session-list")
        self.assertEqual(len(sessions.strip().splitlines()), 4)

    def test_demo_refuses_non_empty_database(self):
        self.add_member()
        _out, err = self.fails("demo")
        self.assertTrue(err.startswith("error: "), err)

    def test_demo_twice_refused(self):
        self.ok("demo")
        self.fails("demo")

    def test_dashboard_empty(self):
        out = self.ok("dashboard", "--as-of", "2026-01-15")
        self.assertIn("counts.members=0", out)
        self.assertIn("active_subscriptions=0", out)

    def test_dashboard_after_activity(self):
        self.basic_gym()
        self.ok("checkin", "--member-id", "1", "--on", "2026-01-10")
        out = self.ok("dashboard", "--as-of", "2026-01-10")
        self.assertIn("counts.members=1", out)
        self.assertIn("active_subscriptions=1", out)
        # Full price due at start and unpaid: arrears of 50.00.
        self.assertIn("arrears_total_cents=5000", out)


class TestMembersPlansTrainers(CliTestCase):
    def test_member_add_and_list(self):
        out = self.ok("member-add", "--name", "Sam Member",
                      "--email", "sam@example.invalid",
                      "--phone", "+1 555 0100",
                      "--joined-on", "2026-01-01")
        self.assertIn("id=1", out)
        self.assertIn("name=Sam Member", out)
        self.assertIn("status=active", out)
        self.assertIn("joined_on=2026-01-01", out)
        self.assertIn("Sam Member", self.ok("member-list"))
        self.assertIn("Sam Member",
                      self.ok("member-list", "--status", "active"))
        self.assertIn("No members.",
                      self.ok("member-list", "--status", "archived"))

    def test_member_list_empty(self):
        self.assertIn("No members.", self.ok("member-list"))

    def test_member_invalid_email_rejected(self):
        _out, err = self.fails(
            "member-add", "--name", "Sam", "--email", "not-an-email")
        self.assertTrue(err.startswith("error: "), err)

    def test_member_invalid_phone_rejected(self):
        self.fails("member-add", "--name", "Sam", "--phone", "call-me!")

    def test_member_blank_name_rejected(self):
        self.fails("member-add", "--name", "   ")

    def test_member_newline_name_rejected_not_forged(self):
        _out, err = self.fails("member-add", "--name", "Sam\nid=999")
        self.assertEqual(len(err.strip().splitlines()), 1)

    def test_member_surrogate_name_rejected_cleanly(self):
        _out, err = self.fails("member-add", "--name", "Sam\ud800")
        self.assertTrue(err.startswith("error: "), err)

    def test_member_backslash_escaped_in_output(self):
        out = self.ok("member-add", "--name", r"Sam\Member",
                      "--joined-on", "2026-01-01")
        self.assertIn(r"name=Sam\\Member", out)

    def test_plan_add_shows_formatted_and_raw_cents(self):
        out = self.ok("plan-add", "--name", "Monthly",
                      "--duration-days", "30", "--price-cents", "5000")
        self.assertIn("price=50.00", out)
        self.assertIn("price_cents=5000", out)
        self.assertIn("max_checkins=0", out)  # unlimited by default
        self.assertIn("Monthly", self.ok("plan-list"))

    def test_plan_duplicate_name_conflict(self):
        self.add_plan()
        _out, err = self.fails("plan-add", "--name", "Monthly",
                               "--duration-days", "30",
                               "--price-cents", "6000")
        self.assertTrue(err.startswith("error: "), err)

    def test_plan_price_must_be_positive(self):
        self.fails("plan-add", "--name", "Free", "--duration-days", "30",
                   "--price-cents", "0")
        self.fails("plan-add", "--name", "Free", "--duration-days", "30",
                   "--price-cents", "-100")

    def test_plan_duration_bounds(self):
        self.fails("plan-add", "--name", "Zero", "--duration-days", "0",
                   "--price-cents", "100")
        self.fails("plan-add", "--name", "Long", "--duration-days", "731",
                   "--price-cents", "100")
        self.add_plan(name="Max", days="730", price="100")

    def test_plan_max_checkins(self):
        out = self.ok("plan-add", "--name", "Punch", "--duration-days",
                      "60", "--price-cents", "6000", "--max-checkins", "10")
        self.assertIn("max_checkins=10", out)

    def test_trainer_add_and_list(self):
        out = self.ok("trainer-add", "--name", "Alex Coach",
                      "--specialty", "Spin")
        self.assertIn("specialty=Spin", out)
        self.assertIn("Alex Coach", self.ok("trainer-list"))
        self.assertIn("No trainers.",
                      self.ok("trainer-list", "--status", "archived"))


class TestSubscriptions(CliTestCase):
    def test_subscription_snapshots_price_and_computes_end(self):
        plan_id = self.add_plan(days="30", price="5000")
        member_id = self.add_member()
        _sub_id, out = self.add_subscription(member_id, plan_id,
                                             start="2026-01-01")
        self.assertIn("start_on=2026-01-01", out)
        self.assertIn("end_on=2026-01-30", out)  # start + 30 - 1
        self.assertIn("price_cents=5000", out)
        self.assertIn("status=active", out)
        self.assertIn("frozen_days_total=0", out)

    def test_subscription_overlap_conflict(self):
        plan_id, member_id, _t, _s = self.basic_gym()
        _out, err = self.fails(
            "subscription-add", "--member-id", str(member_id),
            "--plan-id", str(plan_id), "--start-on", "2026-01-15")
        self.assertTrue(err.startswith("error: "), err)
        # A term starting the day after the first ends is fine.
        self.add_subscription(member_id, plan_id, start="2026-01-31")

    def test_subscription_unknown_member_or_plan(self):
        plan_id = self.add_plan()
        member_id = self.add_member()
        self.fails("subscription-add", "--member-id", "999",
                   "--plan-id", str(plan_id), "--start-on", "2026-01-01")
        self.fails("subscription-add", "--member-id", str(member_id),
                   "--plan-id", "999", "--start-on", "2026-01-01")

    def test_subscription_list_filters(self):
        self.basic_gym()
        self.assertIn("id=1", self.ok("subscription-list"))
        self.assertIn("id=1", self.ok(
            "subscription-list", "--member-id", "1", "--status", "active"))
        self.assertIn("No subscriptions.", self.ok(
            "subscription-list", "--status", "cancelled"))

    def test_freeze_extends_end_and_unfreeze(self):
        self.basic_gym()
        out = self.ok("subscription-freeze", "--id", "1", "--days", "14")
        self.assertIn("status=frozen", out)
        self.assertIn("end_on=2026-02-13", out)  # 2026-01-30 + 14
        self.assertIn("frozen_days_total=14", out)
        out = self.ok("subscription-unfreeze", "--id", "1")
        self.assertIn("status=active", out)
        self.assertIn("end_on=2026-02-13", out)

    def test_freeze_day_bounds(self):
        self.basic_gym()
        self.fails("subscription-freeze", "--id", "1", "--days", "0")
        self.fails("subscription-freeze", "--id", "1", "--days", "91")
        self.fails("subscription-freeze", "--id", "999", "--days", "7")

    def test_unfreeze_active_rejected(self):
        self.basic_gym()
        self.fails("subscription-unfreeze", "--id", "1")

    def test_cancel_then_cancel_again_rejected(self):
        self.basic_gym()
        out = self.ok("subscription-cancel", "--id", "1")
        self.assertIn("status=cancelled", out)
        self.fails("subscription-cancel", "--id", "1")
        self.fails("subscription-freeze", "--id", "1", "--days", "7")

    def test_expire_counts_and_skips_frozen(self):
        plan_id = self.add_plan()
        m1 = self.add_member("Member One")
        m2 = self.add_member("Member Two")
        self.add_subscription(m1, plan_id, start="2026-01-01")
        sub2, _ = self.add_subscription(m2, plan_id, start="2026-01-01")
        self.ok("subscription-freeze", "--id", str(sub2), "--days", "10")
        out = self.ok("expire", "--as-of", "2026-02-15")
        self.assertIn("expired=1", out)
        self.assertIn("as_of=2026-02-15", out)
        listing = self.ok("subscription-list")
        self.assertIn("status=expired", listing)
        self.assertIn("status=frozen", listing)
        # Expiring again changes nothing.
        self.assertIn("expired=0", self.ok("expire", "--as-of", "2026-02-15"))


class TestSessionsBookingsCheckins(CliTestCase):
    def test_session_add_and_list(self):
        self.basic_gym()
        session_id = self.add_session(capacity="12")
        out = self.ok("session-list", "--on", "2026-01-05")
        self.assertIn(f"id={session_id}", out)
        self.assertIn("start_time=18:30", out)
        self.assertIn("capacity=12", out)
        self.assertIn("No class sessions.",
                      self.ok("session-list", "--on", "2026-01-06"))
        self.assertIn("Spin", self.ok("session-list", "--trainer-id", "1"))

    def test_session_trainer_overlap_conflict(self):
        self.basic_gym()
        self.add_session(start="18:30")  # 45 minutes: 18:30-19:15
        self.fails("session-add", "--trainer-id", "1", "--title", "Core",
                   "--session-on", "2026-01-05", "--start-time", "19:00",
                   "--duration-min", "30", "--capacity", "5")
        # Back-to-back is allowed.
        self.ok("session-add", "--trainer-id", "1", "--title", "Core",
                "--session-on", "2026-01-05", "--start-time", "19:15",
                "--duration-min", "30", "--capacity", "5")

    def test_session_invalid_time_and_capacity(self):
        self.basic_gym()
        self.fails("session-add", "--trainer-id", "1", "--title", "Spin",
                   "--session-on", "2026-01-05", "--start-time", "25:00",
                   "--duration-min", "45", "--capacity", "5")
        self.fails("session-add", "--trainer-id", "1", "--title", "Spin",
                   "--session-on", "2026-01-05", "--start-time", "18:30",
                   "--duration-min", "45", "--capacity", "0")
        self.fails("session-add", "--trainer-id", "999", "--title", "Spin",
                   "--session-on", "2026-01-05", "--start-time", "18:30",
                   "--duration-min", "45", "--capacity", "5")

    def test_book_waitlist_and_promotion_on_cancel(self):
        plan_id, m1, _t, _s = self.basic_gym()
        m2 = self.add_member("Second Member")
        self.add_subscription(m2, plan_id)
        session_id = self.add_session(capacity="1")
        first = self.ok("book", "--session-id", str(session_id),
                        "--member-id", str(m1))
        self.assertIn("status=booked", first)
        second = self.ok("book", "--session-id", str(session_id),
                         "--member-id", str(m2))
        self.assertIn("status=waitlisted", second)
        out = self.ok("booking-cancel", "--id", str(_parse_id(first)))
        self.assertIn("status=cancelled", out)
        listing = self.ok("booking-list", "--session-id", str(session_id),
                          "--status", "booked")
        self.assertIn(f"member_id={m2}", listing)

    def test_book_duplicate_rejected(self):
        _p, m1, _t, _s = self.basic_gym()
        session_id = self.add_session(capacity="5")
        self.ok("book", "--session-id", str(session_id),
                "--member-id", str(m1))
        self.fails("book", "--session-id", str(session_id),
                   "--member-id", str(m1))

    def test_book_without_covering_subscription_rejected(self):
        self.basic_gym()
        outsider = self.add_member("No Subscription")
        session_id = self.add_session(capacity="5")
        self.fails("book", "--session-id", str(session_id),
                   "--member-id", str(outsider))

    def test_booking_attend_and_no_show(self):
        plan_id, m1, _t, _s = self.basic_gym()
        m2 = self.add_member("Second Member")
        self.add_subscription(m2, plan_id)
        session_id = self.add_session(capacity="5")
        b1 = _parse_id(self.ok("book", "--session-id", str(session_id),
                               "--member-id", str(m1)))
        b2 = _parse_id(self.ok("book", "--session-id", str(session_id),
                               "--member-id", str(m2)))
        self.assertIn("status=attended",
                      self.ok("booking-attend", "--id", str(b1)))
        self.assertIn("status=no_show",
                      self.ok("booking-attend", "--id", str(b2),
                              "--no-show"))
        # Terminal states cannot be re-marked or cancelled.
        self.fails("booking-attend", "--id", str(b1))
        self.fails("booking-cancel", "--id", str(b1))

    def test_checkin_success_and_duplicate_day(self):
        self.basic_gym()
        out = self.ok("checkin", "--member-id", "1", "--on", "2026-01-05",
                      "--method", "card")
        self.assertIn("checked_on=2026-01-05", out)
        self.assertIn("method=card", out)
        self.fails("checkin", "--member-id", "1", "--on", "2026-01-05")
        self.ok("checkin", "--member-id", "1", "--on", "2026-01-06")

    def test_checkin_without_covering_subscription(self):
        self.basic_gym()
        # Subscription covers 2026-01-01..2026-01-30 only.
        self.fails("checkin", "--member-id", "1", "--on", "2026-03-01")
        outsider = self.add_member("No Subscription")
        self.fails("checkin", "--member-id", str(outsider),
                   "--on", "2026-01-05")

    def test_checkin_plan_cap_enforced(self):
        plan_id = self.add_plan(name="Punch", days="60", price="6000",
                                max_checkins="2")
        member_id = self.add_member()
        self.add_subscription(member_id, plan_id)
        self.ok("checkin", "--member-id", "1", "--on", "2026-01-02")
        self.ok("checkin", "--member-id", "1", "--on", "2026-01-03")
        self.fails("checkin", "--member-id", "1", "--on", "2026-01-04")

    def test_checkin_invalid_method_is_usage_error(self):
        self.basic_gym()
        self.fails("checkin", "--member-id", "1", "--method", "fingerprint",
                   code=2)


class TestPaymentsAndInsights(CliTestCase):
    def test_payment_balance_and_credit(self):
        _p, _m, _t, sub_id = self.basic_gym()
        out = self.ok("balance", "--subscription-id", str(sub_id))
        self.assertIn("price_cents=5000", out)
        self.assertIn("paid_cents=0", out)
        self.assertIn("arrears_cents=5000", out)
        pay = self.ok("payment-add", "--subscription-id", str(sub_id),
                      "--amount-cents", "2000", "--paid-on", "2026-01-01",
                      "--method", "cash", "--reference", "front desk")
        self.assertIn("amount=20.00", pay)
        self.assertIn("amount_cents=2000", pay)
        out = self.ok("balance", "--subscription-id", str(sub_id))
        self.assertIn("paid_cents=2000", out)
        self.assertIn("balance_cents=-3000", out)
        self.assertIn("arrears_cents=3000", out)
        # Overpayment is allowed and shows as credit.
        self.ok("payment-add", "--subscription-id", str(sub_id),
                "--amount-cents", "4000", "--paid-on", "2026-01-02")
        out = self.ok("balance", "--subscription-id", str(sub_id))
        self.assertIn("balance_cents=1000", out)
        self.assertIn("arrears_cents=0", out)

    def test_payment_list_filters(self):
        _p, _m, _t, sub_id = self.basic_gym()
        self.ok("payment-add", "--subscription-id", str(sub_id),
                "--amount-cents", "5000", "--paid-on", "2026-01-10")
        self.assertIn("amount_cents=5000", self.ok("payment-list"))
        self.assertIn("amount_cents=5000",
                      self.ok("payment-list", "--period", "2026-01"))
        self.assertIn("No payments.",
                      self.ok("payment-list", "--period", "2026-02"))

    def test_payment_validation(self):
        _p, _m, _t, sub_id = self.basic_gym()
        self.fails("payment-add", "--subscription-id", str(sub_id),
                   "--amount-cents", "0", "--paid-on", "2026-01-01")
        self.fails("payment-add", "--subscription-id", "999",
                   "--amount-cents", "100", "--paid-on", "2026-01-01")
        self.ok("subscription-cancel", "--id", str(sub_id))
        self.fails("payment-add", "--subscription-id", str(sub_id),
                   "--amount-cents", "100", "--paid-on", "2026-01-01")

    def test_arrears_lists_owing_member(self):
        self.basic_gym()
        self.ok("payment-add", "--subscription-id", "1",
                "--amount-cents", "2000", "--paid-on", "2026-01-01")
        out = self.ok("arrears", "--as-of", "2026-01-15")
        self.assertIn("Sam Member", out)
        self.assertIn("arrears_cents=3000", out)
        self.ok("payment-add", "--subscription-id", "1",
                "--amount-cents", "3000", "--paid-on", "2026-01-16")
        self.assertIn("No arrears.", self.ok("arrears",
                                             "--as-of", "2026-01-20"))

    def test_expiring_window(self):
        self.basic_gym()  # ends 2026-01-30
        out = self.ok("expiring", "--as-of", "2026-01-15",
                      "--within-days", "30")
        self.assertIn("end_on=2026-01-30", out)
        self.assertIn("Sam Member", out)
        self.assertIn("No subscriptions expiring",
                      self.ok("expiring", "--as-of", "2026-01-15",
                              "--within-days", "7"))

    def test_utilization_fill_rate(self):
        _p, m1, _t, _s = self.basic_gym()
        session_id = self.add_session(capacity="4")
        self.ok("book", "--session-id", str(session_id),
                "--member-id", str(m1))
        out = self.ok("utilization", "--on", "2026-01-05")
        self.assertIn("capacity=4", out)
        self.assertIn("booked=1", out)
        self.assertIn("fill_pct=25.0", out)
        self.assertIn("No class sessions.",
                      self.ok("utilization", "--on", "2026-01-06"))

    def test_inactive_members_retention_list(self):
        self.basic_gym()
        out = self.ok("inactive", "--as-of", "2026-01-20", "--days", "30")
        self.assertIn("Sam Member", out)
        self.ok("checkin", "--member-id", "1", "--on", "2026-01-19")
        self.assertIn("No inactive members.",
                      self.ok("inactive", "--as-of", "2026-01-20",
                              "--days", "30"))

    def test_revenue_period_range(self):
        self.basic_gym()
        self.ok("payment-add", "--subscription-id", "1",
                "--amount-cents", "5000", "--paid-on", "2026-01-10")
        out = self.ok("revenue", "--from", "2026-01", "--to", "2026-01")
        self.assertIn("collected_cents=5000", out)
        self.assertIn("payment_count=1", out)
        self.assertIn("subscriptions_started=1", out)
        self.assertIn("contracted_cents=5000", out)
        out = self.ok("revenue", "--from", "2026-02", "--to", "2026-03")
        self.assertIn("collected_cents=0", out)

    def test_revenue_invalid_period(self):
        self.fails("revenue", "--from", "2026-13", "--to", "2026-12")
        self.fails("revenue", "--from", "Jan", "--to", "2026-12")


class TestReports(CliTestCase):
    def test_all_report_kinds_render_markdown(self):
        self.basic_gym()
        self.add_session(capacity="4")
        for kind in ("dashboard", "arrears", "expiring", "utilization",
                     "inactive"):
            with self.subTest(kind=kind):
                out = self.ok("report", kind, "--as-of", "2026-01-15")
                self.assertTrue(out.startswith("#"), out[:80])
                self.assertTrue(out.endswith("\n"))

    def test_arrears_report_shows_member_and_amount(self):
        self.basic_gym()
        out = self.ok("report", "arrears", "--as-of", "2026-01-15")
        self.assertIn("Sam Member", out)
        self.assertIn("50.00", out)

    def test_report_invalid_kind_is_usage_error(self):
        self.fails("report", "everything", code=2)


class TestCsv(CliTestCase):
    def test_export_members_to_stdout(self):
        self.add_member()
        out = self.ok("export", "members")
        lines = out.strip().splitlines()
        self.assertEqual(lines[0], "id,name,email,phone,status,joined_on")
        self.assertIn("Sam Member", lines[1])

    def test_export_all_entities_have_exact_headers(self):
        headers = {
            "members": "id,name,email,phone,status,joined_on",
            "plans": "id,name,duration_days,price_cents,max_checkins,status",
            "trainers": "id,name,specialty,status",
            "payments":
                "id,subscription_id,amount_cents,paid_on,method,reference",
        }
        for entity, header in headers.items():
            with self.subTest(entity=entity):
                out = self.ok("export", entity)
                self.assertEqual(out.strip().splitlines()[0], header)

    def test_export_to_file_is_owner_only(self):
        self.add_member()
        target = Path(self._tmp.name) / "members.csv"
        out = self.ok("export", "members", "--out", str(target))
        self.assertIn("Exported members", out)
        self.assertIn("Sam Member", target.read_text(encoding="utf-8"))
        if os.name == "posix":
            mode = stat.S_IMODE(target.stat().st_mode)
            self.assertEqual(mode, 0o600)

    def test_export_unknown_entity_is_usage_error(self):
        self.fails("export", "subscriptions", code=2)

    def test_import_members_from_file(self):
        path = Path(self._tmp.name) / "in.csv"
        path.write_text(
            "id,name,email,phone,status,joined_on\n"
            "99,Imported One,one@example.invalid,,active,2026-01-01\n"
            "98,Imported Two,,,archived,2026-01-02\n",
            encoding="utf-8")
        out = self.ok("import", "members", str(path))
        self.assertIn("imported=2", out)
        listing = self.ok("member-list")
        self.assertIn("Imported One", listing)
        self.assertIn("Imported Two", listing)
        # File ids are ignored; new ids are assigned.
        self.assertNotIn("id=99", listing)

    def test_import_from_stdin(self):
        out = self.ok(
            "import", "trainers", "-",
            stdin_text="id,name,specialty,status\n"
                       "1,Stdin Coach,Yoga,active\n")
        self.assertIn("imported=1", out)
        self.assertIn("Stdin Coach", self.ok("trainer-list"))

    def test_import_row_errors_partial_success_exit_1(self):
        path = Path(self._tmp.name) / "in.csv"
        path.write_text(
            "id,name,email,phone,status,joined_on\n"
            "1,Good Row,,,active,2026-01-01\n"
            "2,Bad Row,not-an-email,,active,2026-01-01\n",
            encoding="utf-8")
        out, err = self.fails("import", "members", str(path))
        self.assertIn("imported=1", out)
        self.assertIn("error: row", err)
        self.assertIn("Good Row", self.ok("member-list"))

    def test_import_wrong_header_fails(self):
        path = Path(self._tmp.name) / "in.csv"
        path.write_text("name,email\nSam,sam@example.invalid\n",
                        encoding="utf-8")
        self.fails("import", "members", str(path))

    def test_import_duplicate_payment_is_row_error(self):
        self.basic_gym()
        self.ok("payment-add", "--subscription-id", "1",
                "--amount-cents", "5000", "--paid-on", "2026-01-01",
                "--method", "card", "--reference", "desk")
        path = Path(self._tmp.name) / "payments.csv"
        path.write_text(
            "id,subscription_id,amount_cents,paid_on,method,reference\n"
            "1,1,5000,2026-01-01,card,desk\n",
            encoding="utf-8")
        out, err = self.fails("import", "payments", str(path))
        self.assertIn("imported=0", out)
        self.assertIn("error: row", err)
        # Money was not doubled.
        self.assertIn("paid_cents=5000",
                      self.ok("balance", "--subscription-id", "1"))

    def test_import_missing_file_clean_error(self):
        _out, err = self.fails("import", "members",
                               str(Path(self._tmp.name) / "nope.csv"))
        self.assertTrue(err.startswith("error: "), err)

    def test_import_invalid_utf8_clean_error(self):
        path = Path(self._tmp.name) / "bad.csv"
        path.write_bytes(b"id,name,email,phone,status,joined_on\n"
                         b"1,\xff\xfe,,,active,2026-01-01\n")
        _out, err = self.fails("import", "members", str(path))
        self.assertIn("error:", err)


class TestServeGuards(CliTestCase):
    def test_serve_non_loopback_without_token_refused(self):
        env = {k: v for k, v in os.environ.items()
               if k != "GYMDESK_TOKEN"}
        with mock.patch.dict(os.environ, env, clear=True):
            _out, err = self.fails("serve", "--host", "0.0.0.0",
                                   "--port", "8765")
        self.assertIn("GYMDESK_TOKEN", err)

    def test_serve_custom_token_env_named_in_error(self):
        env = {k: v for k, v in os.environ.items()
               if k != "MY_GYM_TOKEN"}
        with mock.patch.dict(os.environ, env, clear=True):
            _out, err = self.fails("serve", "--host", "0.0.0.0",
                                   "--token-env", "MY_GYM_TOKEN")
        self.assertIn("MY_GYM_TOKEN", err)

    def test_serve_bad_port_rejected(self):
        self.fails("serve", "--port", "0")
        self.fails("serve", "--port", "65536")
        self.fails("serve", "--port", "-1")

    def test_serve_bad_token_env_name_rejected(self):
        self.fails("serve", "--token-env", "not a var!")
        self.fails("serve", "--token-env", "1BAD")

    def test_serve_token_flag_never_accepted(self):
        # --token must not be read as an abbreviation of --token-env.
        self.fails("serve", "--token", "<your-token>", code=2)

    def test_serve_blank_host_rejected(self):
        self.fails("serve", "--host", "   ")


class TestParserAndErrors(CliTestCase):
    def test_help_documents_cents_and_commands(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        text = out.getvalue()
        self.assertIn("cents", text)
        for command in ("member-add", "subscription-freeze", "book",
                        "checkin", "arrears", "serve"):
            self.assertIn(command, text)

    def test_no_command_is_usage_error(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                main(["--db", self.db])
        self.assertEqual(ctx.exception.code, 2)

    def test_unknown_command_is_usage_error(self):
        self.fails("teleport", code=2)

    def test_invalid_integer_arguments(self):
        self.fails("plan-add", "--name", "X", "--duration-days", "thirty",
                   "--price-cents", "5000", code=2)
        self.fails("plan-add", "--name", "X", "--duration-days", "30",
                   "--price-cents", "50.00", code=2)

    def test_huge_integer_argument_is_usage_error_not_crash(self):
        _out, err = self.fails(
            "plan-add", "--name", "X", "--duration-days", "9" * 5000,
            "--price-cents", "5000", code=2)
        self.assertNotIn("Traceback", err)

    def test_missing_required_argument_is_usage_error(self):
        self.fails("member-add", code=2)
        self.fails("subscription-freeze", "--id", "1", code=2)
        self.fails("revenue", "--from", "2026-01", code=2)

    def test_invalid_as_of_date_clean_error(self):
        _out, err = self.fails("dashboard", "--as-of", "2026-02-30")
        self.assertTrue(err.startswith("error: "), err)
        self.fails("arrears", "--as-of", "15-01-2026")

    def test_db_path_that_is_a_directory_clean_error(self):
        out, err = io.StringIO(), io.StringIO()
        bad = self._tmp.name  # a directory, not a database file
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = main(["--db", bad, "init"])
        self.assertEqual(code, 1)
        self.assertIn("error:", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_version_and_parser_shape(self):
        self.assertEqual(__version__, "1.0.0")
        parser = build_parser()
        self.assertEqual(parser.prog, "gymdesk")

    def test_end_to_end_front_desk_day(self):
        plan_id = self.add_plan()
        trainer_id = self.add_trainer()
        member_id = self.add_member()
        sub_id, _ = self.add_subscription(member_id, plan_id)
        self.ok("payment-add", "--subscription-id", str(sub_id),
                "--amount-cents", "5000", "--paid-on", "2026-01-01")
        session_id = self.add_session(trainer_id=trainer_id, capacity="10")
        booking_id = _parse_id(self.ok(
            "book", "--session-id", str(session_id),
            "--member-id", str(member_id)))
        self.ok("checkin", "--member-id", str(member_id),
                "--on", "2026-01-05", "--method", "app")
        self.ok("booking-attend", "--id", str(booking_id))
        self.assertIn("No arrears.", self.ok("arrears",
                                             "--as-of", "2026-01-05"))
        dashboard = self.ok("dashboard", "--as-of", "2026-01-05")
        self.assertIn("active_subscriptions=1", dashboard)
        self.assertIn("arrears_total_cents=0", dashboard)


if __name__ == "__main__":
    unittest.main()
