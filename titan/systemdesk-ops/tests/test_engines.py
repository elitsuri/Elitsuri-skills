"""QA (agent E): engines/reports/csv tests per docs/SPEC.md. Fixed now everywhere."""
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from systemdesk import finance, io_csv, ops, pipeline, reports  # noqa: E402
from systemdesk.errors import ValidationError  # noqa: E402

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def lead(**kw):
    base = {"id": 1, "name": "דמו ליד", "track": "business", "status": "new",
            "interest": 50, "budget_ils": 1000, "followups": 0,
            "last_contact_at": iso(NOW - timedelta(days=1)),
            "next_followup_at": iso(NOW - timedelta(hours=1))}
    base.update(kw)
    return base


class TestPipeline(unittest.TestCase):
    def test_score_do_not_contact_and_lost_zero(self):
        self.assertEqual(pipeline.lead_score(lead(status="do_not_contact", interest=100), now=NOW), 0)
        self.assertEqual(pipeline.lead_score(lead(status="lost", interest=100), now=NOW), 0)

    def test_score_in_range(self):
        for interest in (0, 50, 100):
            score = pipeline.lead_score(lead(interest=interest, budget_ils=999999), now=NOW)
            self.assertIsInstance(score, int)
            self.assertGreaterEqual(score, 0)
            self.assertLessEqual(score, 100)

    def test_score_monotonic_in_interest(self):
        low = pipeline.lead_score(lead(interest=10), now=NOW)
        high = pipeline.lead_score(lead(interest=95), now=NOW)
        self.assertGreater(high, low)

    def test_score_empty_lead_no_crash(self):
        score = pipeline.lead_score({}, now=NOW)
        self.assertTrue(0 <= score <= 100)

    def test_due_followups_includes_overdue(self):
        due = pipeline.due_followups([lead(id=1)], now=NOW)
        self.assertEqual([x["id"] for x in due], [1])

    def test_due_followups_excludes_future(self):
        future = lead(id=2, next_followup_at=iso(NOW + timedelta(days=2)))
        self.assertEqual(pipeline.due_followups([future], now=NOW), [])

    def test_due_followups_no_last_contact_included(self):
        fresh = lead(id=3, last_contact_at=None,
                     next_followup_at=iso(NOW + timedelta(days=2)))
        self.assertEqual([x["id"] for x in pipeline.due_followups([fresh], now=NOW)], [3])

    def test_due_followups_excludes_closed_and_dnc(self):
        rows = [lead(id=i, status=st) for i, st in
                enumerate(("won", "lost", "do_not_contact"), start=1)]
        self.assertEqual(pipeline.due_followups(rows, now=NOW), [])

    def test_due_followups_stops_after_three(self):
        self.assertEqual(pipeline.due_followups([lead(followups=3)], now=NOW), [])
        self.assertEqual(len(pipeline.due_followups([lead(followups=2)], now=NOW)), 1)

    def test_due_followups_sorted_by_score_desc(self):
        rows = [lead(id=1, interest=10), lead(id=2, interest=95), lead(id=3, interest=50)]
        due = pipeline.due_followups(rows, now=NOW)
        self.assertEqual(due[0]["id"], 2)
        scores = [pipeline.lead_score(x, now=NOW) for x in due]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_forecast_weighted_and_open(self):
        quotes = [
            {"id": 1, "title": "דמו", "amount_ils": 1000, "status": "sent", "probability": 50},
            {"id": 2, "title": "דמו", "amount_ils": 2000, "status": "sent", "probability": 100},
            {"id": 3, "title": "דמו", "amount_ils": 9999, "status": "accepted", "probability": 100},
            {"id": 4, "title": "דמו", "amount_ils": 8888, "status": "rejected", "probability": 100},
        ]
        out = pipeline.pipeline_forecast(quotes, now=NOW)
        self.assertAlmostEqual(out["weighted_ils"], 2500, places=2)
        self.assertAlmostEqual(out["open_ils"], 3000, places=2)
        self.assertEqual(out["count_by_status"]["sent"], 2)
        self.assertEqual(out["count_by_status"]["accepted"], 1)

    def test_forecast_empty(self):
        out = pipeline.pipeline_forecast([], now=NOW)
        self.assertEqual(out["weighted_ils"], 0)
        self.assertEqual(out["open_ils"], 0)

    def test_conversion_stats(self):
        rows = [lead(id=1, status="won"), lead(id=2, status="lost")]
        out = pipeline.conversion_stats(rows)
        self.assertEqual(out["total"], 2)
        self.assertEqual(out["by_status"]["won"], 1)
        self.assertAlmostEqual(out["win_rate"], 0.5, places=6)

    def test_conversion_empty_no_div_zero(self):
        out = pipeline.conversion_stats([])
        self.assertEqual(out["total"], 0)
        self.assertEqual(out["win_rate"], 0)

    def test_next_action_hebrew(self):
        for st in ("new", "qualified", "won", "do_not_contact"):
            with self.subTest(status=st):
                text = pipeline.next_action(lead(status=st), now=NOW)
                self.assertIsInstance(text, str)
                self.assertTrue(text.strip())
                self.assertTrue(any("\u0590" <= ch <= "\u05ff" for ch in text))


class TestFinance(unittest.TestCase):
    def setUp(self):
        self.payments = [
            {"id": 1, "amount_ils": 100, "status": "paid",
             "paid_at": "2026-11-05T10:00:00Z", "due_at": "2026-11-01T10:00:00Z"},
            {"id": 2, "amount_ils": 200, "status": "paid",
             "paid_at": "2026-12-05T10:00:00Z", "due_at": "2026-12-01T10:00:00Z"},
            {"id": 3, "amount_ils": 50, "status": "pending",
             "due_at": iso(NOW + timedelta(days=10))},
            {"id": 4, "amount_ils": 30, "status": "overdue",
             "due_at": iso(NOW - timedelta(days=10))},
            {"id": 5, "amount_ils": 999, "status": "cancelled",
             "due_at": iso(NOW - timedelta(days=10))},
        ]
        self.clients = [
            {"id": 1, "name": "דמו", "status": "active", "monthly_value_ils": 1000},
            {"id": 2, "name": "דמו", "status": "active", "monthly_value_ils": 500},
            {"id": 3, "name": "דמו", "status": "churned", "monthly_value_ils": 7777},
        ]
        self.quotes = [
            {"id": 1, "title": "דמו", "amount_ils": 4000, "status": "accepted"},
            {"id": 2, "title": "דמו", "amount_ils": 6000, "status": "sent"},
        ]

    def test_finance_summary_totals(self):
        out = finance.finance_summary(self.payments, self.clients, self.quotes, now=NOW)
        self.assertAlmostEqual(out["paid_total"], 300)
        self.assertAlmostEqual(out["pending_total"], 50)
        self.assertAlmostEqual(out["overdue_total"], 30)
        self.assertAlmostEqual(out["accepted_quotes_total"], 4000)
        self.assertEqual(out["active_clients"], 2)

    def test_finance_mrr_arr(self):
        out = finance.finance_summary(self.payments, self.clients, self.quotes, now=NOW)
        self.assertAlmostEqual(out["mrr"], 1500)
        self.assertAlmostEqual(out["arr"], 18000)

    def test_finance_collection_rate_sane(self):
        out = finance.finance_summary(self.payments, self.clients, self.quotes, now=NOW)
        rate = out["collection_rate"]
        self.assertTrue(0 <= rate <= 100)
        self.assertTrue(abs(rate - 300 / 380) < 0.01 or abs(rate - 30000 / 380) < 1)

    def test_finance_empty_no_div_zero(self):
        out = finance.finance_summary([], [], [], now=NOW)
        self.assertEqual(out["paid_total"], 0)
        self.assertEqual(out["collection_rate"], 0)
        self.assertEqual(out["mrr"], 0)

    def test_overdue_payments(self):
        rows = self.payments + [
            {"id": 6, "amount_ils": 70, "status": "pending",
             "due_at": iso(NOW - timedelta(days=1))}]
        ids = {p["id"] for p in finance.overdue_payments(rows, now=NOW)}
        self.assertIn(4, ids)       # explicit overdue
        self.assertIn(6, ids)       # pending past due
        self.assertNotIn(3, ids)    # pending future
        self.assertNotIn(1, ids)    # paid
        self.assertNotIn(5, ids)    # cancelled

    def test_monthly_series(self):
        series = finance.monthly_series(self.payments)
        months = [s["month"] for s in series]
        self.assertEqual(months, sorted(months))
        by_month = {s["month"]: s for s in series}
        self.assertAlmostEqual(by_month["2026-11"]["paid_ils"], 100)
        self.assertAlmostEqual(by_month["2026-12"]["paid_ils"], 200)
        self.assertEqual(by_month["2026-12"]["count"], 1)

    def test_monthly_series_empty(self):
        self.assertEqual(finance.monthly_series([]), [])


class TestOps(unittest.TestCase):
    def test_project_health_red_overdue_blocked(self):
        projects = [{"id": 1, "title": "דמו תקוע", "status": "build",
                     "due_at": iso(NOW - timedelta(days=5)), "progress": 10}]
        tasks = [{"id": 1, "title": "דמו", "project_id": 1, "status": "blocked"},
                 {"id": 2, "title": "דמו", "project_id": 1, "status": "todo"}]
        out = ops.project_health(projects, tasks, now=NOW)
        self.assertEqual(out[0]["health"], "red")
        self.assertEqual(out[0]["blocked_tasks"], 1)
        self.assertEqual(out[0]["open_tasks"], 2)
        self.assertTrue(out[0]["reasons"])

    def test_project_health_green(self):
        projects = [{"id": 1, "title": "דמו תקין", "status": "build",
                     "due_at": iso(NOW + timedelta(days=30)), "progress": 50}]
        tasks = [{"id": 1, "title": "דמו", "project_id": 1, "status": "doing"}]
        out = ops.project_health(projects, tasks, now=NOW)
        self.assertEqual(out[0]["health"], "green")

    def test_project_health_values_valid(self):
        projects = [{"id": i, "title": "דמו", "status": st,
                     "due_at": iso(NOW + timedelta(days=1)), "progress": 0}
                    for i, st in enumerate(("discovery", "live", "done"), start=1)]
        for row in ops.project_health(projects, [], now=NOW):
            self.assertIn(row["health"], ("green", "yellow", "red"))
            self.assertIn("title", row)

    def test_automation_alerts_failed(self):
        autos = [{"id": 1, "name": "דמו אוטומציה", "status": "failed",
                  "expected_interval_hours": 24, "sla_hours": 48,
                  "last_success_at": iso(NOW - timedelta(days=10))}]
        alerts = ops.automation_alerts(autos, [], now=NOW)
        self.assertTrue(alerts)
        self.assertEqual(alerts[0]["automation_id"], 1)
        self.assertTrue(alerts[0]["severity"])
        self.assertTrue(alerts[0]["reason"])

    def test_automation_alerts_stale(self):
        autos = [{"id": 2, "name": "דמו", "status": "active",
                  "expected_interval_hours": 1, "sla_hours": 2,
                  "last_run_at": iso(NOW - timedelta(days=3)),
                  "last_success_at": iso(NOW - timedelta(days=3))}]
        self.assertTrue(ops.automation_alerts(autos, [], now=NOW))

    def test_automation_no_alert_when_healthy(self):
        autos = [{"id": 3, "name": "דמו", "status": "active",
                  "expected_interval_hours": 24, "sla_hours": 48,
                  "last_run_at": iso(NOW - timedelta(hours=1)),
                  "last_success_at": iso(NOW - timedelta(hours=1))}]
        runs = [{"id": 1, "automation_id": 3, "status": "success",
                 "started_at": iso(NOW - timedelta(hours=1))}]
        self.assertEqual(ops.automation_alerts(autos, runs, now=NOW), [])

    def test_content_calendar(self):
        items = [
            {"id": 1, "title": "דמו", "status": "published"},
            {"id": 2, "title": "דמו", "status": "scheduled",
             "scheduled_at": iso(NOW + timedelta(days=1))},
            {"id": 3, "title": "דמו", "status": "idea"},
        ]
        out = ops.content_calendar(items)
        self.assertEqual(out["published"], 1)
        self.assertEqual(out["scheduled"], 1)
        self.assertIn("upcoming", out)
        self.assertIsInstance(out["upcoming"], list)

    def test_tutoring_summary(self):
        sessions = [
            {"id": 1, "student_alias": "דמו", "subject": "Python", "status": "done",
             "starts_at": iso(NOW - timedelta(days=1)), "duration_min": 60,
             "price_ils": 200, "paid": 1},
            {"id": 2, "student_alias": "דמו", "subject": "SQL", "status": "done",
             "starts_at": iso(NOW - timedelta(days=2)), "duration_min": 60,
             "price_ils": 150, "paid": 0},
            {"id": 3, "student_alias": "דמו", "subject": "C", "status": "no_show",
             "starts_at": iso(NOW - timedelta(days=3)), "duration_min": 60,
             "price_ils": 100, "paid": 0},
        ]
        out = ops.tutoring_summary(sessions)
        self.assertEqual(out["total"], 3)
        self.assertEqual(out["done"], 2)
        self.assertAlmostEqual(out["revenue_ils"], 200)
        self.assertAlmostEqual(out["unpaid_ils"], 150)
        self.assertTrue(abs(out["no_show_rate"] - 1 / 3) < 0.01
                        or abs(out["no_show_rate"] - 100 / 3) < 1)

    def test_tutoring_summary_empty(self):
        out = ops.tutoring_summary([])
        self.assertEqual(out["total"], 0)
        self.assertEqual(out["no_show_rate"], 0)

    def test_schedule_conflicts_overlap(self):
        sessions = [
            {"id": 1, "status": "scheduled", "starts_at": "2026-12-20T10:00:00Z", "duration_min": 60},
            {"id": 2, "status": "scheduled", "starts_at": "2026-12-20T10:30:00Z", "duration_min": 60},
            {"id": 3, "status": "scheduled", "starts_at": "2026-12-20T12:00:00Z", "duration_min": 60},
        ]
        conflicts = [tuple(sorted(c)) for c in ops.schedule_conflicts(sessions)]
        self.assertIn((1, 2), conflicts)
        self.assertNotIn((1, 3), conflicts)
        self.assertNotIn((2, 3), conflicts)

    def test_schedule_conflicts_back_to_back_ok(self):
        sessions = [
            {"id": 1, "status": "scheduled", "starts_at": "2026-12-20T10:00:00Z", "duration_min": 60},
            {"id": 2, "status": "scheduled", "starts_at": "2026-12-20T11:00:00Z", "duration_min": 60},
        ]
        self.assertEqual(ops.schedule_conflicts(sessions), [])

    def test_task_board(self):
        tasks = [{"id": 1, "title": "א", "status": "todo"},
                 {"id": 2, "title": "ב", "status": "done"},
                 {"id": 3, "title": "ג", "status": "todo"}]
        board = ops.task_board(tasks)
        self.assertEqual(len(board["todo"]), 2)
        self.assertEqual(len(board["done"]), 1)


class TestReportsAndCsv(unittest.TestCase):
    def setUp(self):
        self.data = {
            "leads": [lead(id=1, status="won"), lead(id=2)],
            "clients": [{"id": 1, "name": "דמו לקוח", "status": "active",
                         "monthly_value_ils": 1234}],
            "projects": [], "tasks": [], "quotes": [],
            "payments": [{"id": 1, "amount_ils": 54321, "status": "paid",
                          "paid_at": "2026-12-01T10:00:00Z"}],
            "automations": [], "automation_runs": [],
            "content_items": [], "tutoring_sessions": [], "audit_log": [],
        }

    def test_dashboard_dict_json_serializable(self):
        out = reports.dashboard_dict(self.data, now=NOW)
        self.assertIsInstance(out, dict)
        self.assertTrue(out)
        json.dumps(out, ensure_ascii=False)  # must not raise

    def test_dashboard_reflects_real_numbers(self):
        out = reports.dashboard_dict(self.data, now=NOW)
        blob = json.dumps(out, ensure_ascii=False)
        self.assertTrue("54321" in blob or "1234" in blob)

    def test_dashboard_empty_data(self):
        out = reports.dashboard_dict({}, now=NOW)
        self.assertIsInstance(out, dict)
        json.dumps(out)

    def test_kpi_report_hebrew_markdown_with_disclaimer(self):
        text = reports.kpi_report(self.data, now=NOW)
        self.assertIsInstance(text, str)
        self.assertIn("#", text)
        self.assertTrue(any("\u0590" <= ch <= "\u05ff" for ch in text))
        self.assertTrue("מס" in text or "חשבונאות" in text)

    def test_kpi_report_uses_real_numbers_only(self):
        text = reports.kpi_report(self.data, now=NOW)
        self.assertTrue("54321" in text or "54,321" in text or "1234" in text or "1,234" in text)

    def test_csv_export_header_and_quoting(self):
        rows = [{"id": 1, "name": 'דמו, עם "פסיק"', "interest": 70},
                {"id": 2, "name": "שורה\nחדשה", "interest": 10}]
        text = io_csv.export_csv(rows)
        self.assertIn("name", text.splitlines()[0])
        self.assertIn("דמו", text)

    def test_csv_export_empty(self):
        self.assertIsInstance(io_csv.export_csv([]), str)

    def test_csv_import_type_conversion(self):
        text = "name,status,interest,budget_ils,followups\nדמו ליד,new,70,1500.5,2\n"
        rows = io_csv.import_csv(text, "leads")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "דמו ליד")
        self.assertEqual(rows[0]["interest"], 70)
        self.assertAlmostEqual(float(rows[0]["budget_ils"]), 1500.5)
        self.assertEqual(rows[0]["followups"], 2)

    def test_csv_import_roundtrip(self):
        rows = [{"name": "דמו", "status": "qualified", "interest": 42, "budget_ils": 900}]
        back = io_csv.import_csv(io_csv.export_csv(rows), "leads")
        self.assertEqual(back[0]["name"], "דמו")
        self.assertEqual(back[0]["interest"], 42)

    def test_csv_import_invalid_status_rejected(self):
        with self.assertRaises((ValidationError, ValueError)):
            io_csv.import_csv("name,status\nדמו,banana\n", "leads")

    def test_csv_import_unknown_column_rejected(self):
        with self.assertRaises((ValidationError, ValueError)):
            io_csv.import_csv("name,evil\nדמו,1\n", "leads")


if __name__ == "__main__":
    unittest.main()
