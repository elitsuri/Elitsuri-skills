"""Tests for cleaningdesk.reports and cleaningdesk.io_csv.

Rows are inserted directly through store.insert so these tests depend
only on the SPEC schema, not on services timing. All expected numbers
below were computed by hand from the fixture data.
"""

import csv
import io
import unittest

from cleaningdesk import io_csv, reports
from cleaningdesk.errors import NotFoundError, StateError, ValidationError
from cleaningdesk.store import TABLES, Store

TS = "2026-01-01T00:00:00+00:00"
TODAY = "2026-06-15"


def make_csv(table, rows):
    """Build CSV text for a table from a list of field dicts."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(TABLES[table])
    for row in rows:
        writer.writerow([row.get(column, "") for column in TABLES[table]])
    return buffer.getvalue()


class FixtureMixin:
    """Direct-insert helpers with SPEC-shaped defaults."""

    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def client(self, name="Client", active=1, **kw):
        fields = {
            "name": name, "email": "", "phone": "", "address": "",
            "notes": "", "active": active,
            "created_at": TS, "updated_at": TS,
        }
        fields.update(kw)
        return self.store.insert("clients", fields)

    def site(self, client_id, name="Site", active=1, **kw):
        fields = {
            "client_id": client_id, "name": name, "address": "",
            "area_sqm": 0, "access_notes": "", "active": active,
            "created_at": TS, "updated_at": TS,
        }
        fields.update(kw)
        return self.store.insert("sites", fields)

    def cleaner(self, name="Cleaner", rate=6000, max_daily=600, active=1):
        return self.store.insert("cleaners", {
            "name": name, "phone": "", "email": "",
            "hourly_rate_cents": rate, "active": active,
            "max_daily_minutes": max_daily,
            "created_at": TS, "updated_at": TS,
        })

    def job(self, site_id, date, status="scheduled", cleaner_id=None,
            duration=60, price=10000, start="09:00", plan_id=None):
        return self.store.insert("jobs", {
            "plan_id": plan_id, "site_id": site_id,
            "cleaner_id": cleaner_id, "scheduled_date": date,
            "start_time": start, "duration_minutes": duration,
            "status": status, "price_cents": price, "notes": "",
            "completed_at": TS if status == "completed" else None,
            "created_at": TS, "updated_at": TS,
        })

    def charge(self, client_id, total, due, issued="2026-06-01",
               status="open", job_id=None):
        return self.store.insert("charges", {
            "client_id": client_id, "job_id": job_id,
            "description": "Cleaning", "net_cents": total,
            "discount_cents": 0, "tax_rate_bp": 0,
            "total_cents": total, "status": status,
            "issued_date": issued, "due_date": due,
            "created_at": TS, "updated_at": TS,
        })

    def payment(self, charge_id, amount, paid="2026-06-05"):
        return self.store.insert("payments", {
            "charge_id": charge_id, "amount_cents": amount,
            "method": "transfer", "paid_date": paid, "reference": "",
            "created_at": TS, "updated_at": TS,
        })

    def supply(self, name="Soap", stock=10, reorder=2, cost=250, active=1):
        return self.store.insert("supplies", {
            "name": name, "unit": "pcs", "stock_qty": stock,
            "reorder_level": reorder, "unit_cost_cents": cost,
            "active": active, "created_at": TS, "updated_at": TS,
        })

    def movement(self, supply_id, delta, job_id=None, reason="use"):
        return self.store.insert("supply_movements", {
            "supply_id": supply_id, "job_id": job_id, "delta": delta,
            "reason": reason, "created_at": TS,
        })

    def inspection(self, job_id, score, inspector="Inspector"):
        return self.store.insert("inspections", {
            "job_id": job_id, "inspector": inspector, "score": score,
            "notes": "", "created_at": TS, "updated_at": TS,
        })

    def issue(self, site_id, status="open", severity="medium", job_id=None):
        return self.store.insert("issues", {
            "site_id": site_id, "job_id": job_id, "severity": severity,
            "description": "Something", "status": status,
            "resolved_at": TS if status == "resolved" else None,
            "created_at": TS, "updated_at": TS,
        })


class DashboardTests(FixtureMixin, unittest.TestCase):
    def test_empty_dashboard(self):
        result = reports.dashboard(self.store, today=TODAY)
        self.assertEqual(result["clients"], 0)
        self.assertEqual(result["jobs_today"], 0)
        self.assertEqual(result["outstanding_cents"], 0)
        self.assertEqual(result["overdue_cents"], 0)
        self.assertIsNone(result["completion_rate_30d"])
        self.assertIsNone(result["avg_inspection_score_90d"])

    def test_dashboard_hand_checked(self):
        c1 = self.client("Alpha")
        self.client("Beta", active=0)  # counts are totals: 2 clients
        s1 = self.site(c1, "Alpha HQ")
        self.site(c1, "Alpha Annex")
        c2 = self.store.one("SELECT id FROM clients WHERE name='Beta'")["id"]
        self.site(c2, "Beta Office")  # 3 sites
        cleaner = self.cleaner("Ann")
        self.cleaner("Bob")  # 2 cleaners

        # Jobs around today = 2026-06-15.
        self.job(s1, TODAY, cleaner_id=cleaner)                # today
        self.job(s1, TODAY, status="cancelled", start="11:00")  # ignored
        self.job(s1, "2026-06-21")                            # in 7d window
        self.job(s1, "2026-06-22")                            # outside window
        done_recent = self.job(s1, "2026-06-14", status="completed",
                               cleaner_id=cleaner)
        done_edge = self.job(s1, "2026-05-17", status="completed",
                             cleaner_id=cleaner)  # today-29, inclusive
        self.job(s1, "2026-06-10", status="no_access", cleaner_id=cleaner)
        self.job(s1, "2026-06-09", status="cancelled", cleaner_id=cleaner)
        old = self.job(s1, "2026-03-17", status="completed",
                       cleaner_id=cleaner)  # today-90, outside 90d

        self.inspection(done_recent, 80)
        self.inspection(done_edge, 100)
        self.inspection(old, 0)  # excluded from the 90-day average

        self.issue(s1)
        self.issue(s1, severity="high")
        self.issue(s1, status="resolved")  # 2 open issues

        self.supply("Low", stock=2, reorder=2)              # low (<=)
        self.supply("Fine", stock=5, reorder=1)             # not low
        self.supply("Dead", stock=0, reorder=0, active=0)   # inactive

        ch1 = self.charge(c1, 10000, due="2026-06-10", issued="2026-06-01")
        self.payment(ch1, 3000, paid="2026-06-05")   # out 7000, overdue
        self.charge(c1, 5000, due="2026-06-20", issued="2026-05-20")
        ch3 = self.charge(c1, 20000, due="2026-06-01", issued="2026-06-02",
                          status="paid")
        self.payment(ch3, 20000, paid="2026-06-03")
        self.charge(c1, 9999, due="2026-06-01", issued="2026-06-03",
                    status="void")  # excluded everywhere
        ch5 = self.charge(c1, 4000, due=TODAY, issued="2026-06-10")
        self.payment(ch5, 1000, paid="2026-05-30")  # last month's revenue

        result = reports.dashboard(self.store, today=TODAY)
        self.assertEqual(result["clients"], 2)
        self.assertEqual(result["sites"], 3)
        self.assertEqual(result["cleaners"], 2)
        self.assertEqual(result["jobs_today"], 1)
        self.assertEqual(result["jobs_next_7_days"], 2)
        self.assertEqual(result["unassigned_next_7_days"], 1)
        self.assertEqual(result["open_issues"], 2)
        self.assertEqual(result["low_stock_count"], 1)
        # Outstanding: 7000 + 5000 + 3000; overdue: only the first.
        self.assertEqual(result["outstanding_cents"], 15000)
        self.assertEqual(result["overdue_cents"], 7000)
        # June revenue 3000 + 20000; June billed 10000 + 20000 + 4000.
        self.assertEqual(result["revenue_this_month_cents"], 23000)
        self.assertEqual(result["billed_this_month_cents"], 34000)
        # 30d window non-cancelled: today, 06-14, 05-17, 06-10 = 4 jobs,
        # 2 completed.
        self.assertEqual(result["completion_rate_30d"], 0.5)
        self.assertEqual(result["avg_inspection_score_90d"], 90.0)
        self.assertEqual(result["counts"]["clients"], 2)
        self.assertEqual(result["money"]["outstanding_cents"], 15000)


class ScheduleWorkloadTests(FixtureMixin, unittest.TestCase):
    def test_schedule_enrichment_and_order(self):
        client = self.client("Alpha")
        site = self.site(client, "Alpha HQ")
        cleaner = self.cleaner("Ann")
        late = self.job(site, "2026-06-16", start="13:00",
                        cleaner_id=cleaner)
        early = self.job(site, "2026-06-16", start="08:00")
        first = self.job(site, "2026-06-15", start="23:00",
                         cleaner_id=cleaner)
        self.job(site, "2026-06-20")  # outside range

        rows = reports.schedule(self.store, "2026-06-15", "2026-06-16")
        self.assertEqual([r["id"] for r in rows], [first, early, late])
        self.assertEqual(rows[0]["site_name"], "Alpha HQ")
        self.assertEqual(rows[0]["client_name"], "Alpha")
        self.assertEqual(rows[0]["cleaner_name"], "Ann")
        self.assertIsNone(rows[1]["cleaner_name"])  # unassigned

    def test_schedule_reversed_range(self):
        with self.assertRaises(ValidationError):
            reports.schedule(self.store, "2026-06-16", "2026-06-15")

    def test_workload(self):
        client = self.client("Alpha")
        site = self.site(client, "Alpha HQ")
        ann = self.cleaner("Ann", max_daily=480)
        self.cleaner("Bob", max_daily=600)  # no jobs, still listed
        self.job(site, "2026-06-15", status="completed", cleaner_id=ann,
                 duration=120)
        self.job(site, "2026-06-16", cleaner_id=ann, duration=60)
        self.job(site, "2026-06-17", status="cancelled", cleaner_id=ann,
                 duration=300)  # excluded
        self.job(site, "2026-06-25", cleaner_id=ann, duration=60)  # outside

        rows = reports.cleaner_workload(
            self.store, "2026-06-15", "2026-06-21")  # 7 days
        self.assertEqual([r["cleaner_name"] for r in rows], ["Ann", "Bob"])
        ann_row, bob_row = rows
        self.assertEqual(ann_row["jobs"], 2)
        self.assertEqual(ann_row["minutes"], 180)
        self.assertEqual(ann_row["completed"], 1)
        self.assertEqual(ann_row["capacity_minutes"], 480 * 7)
        self.assertAlmostEqual(ann_row["utilization"], 180 / 3360)
        self.assertEqual(bob_row["jobs"], 0)
        self.assertEqual(bob_row["utilization"], 0.0)


class RevenueArrearsTests(FixtureMixin, unittest.TestCase):
    def test_revenue_zero_fill(self):
        client = self.client("Alpha")
        feb = self.charge(client, 9999, due="2026-03-01",
                          issued="2026-02-10")  # outside window
        mar = self.charge(client, 1000, due="2026-04-01",
                          issued="2026-03-05")
        self.charge(client, 2000, due="2026-06-01", issued="2026-05-05")
        jun = self.charge(client, 3000, due="2026-07-01",
                          issued="2026-06-05")
        self.charge(client, 8888, due="2026-07-01", issued="2026-06-06",
                    status="void")  # excluded from billed
        self.payment(feb, 111, paid="2026-02-15")
        self.payment(mar, 500, paid="2026-03-20")
        self.payment(jun, 1500, paid="2026-06-10")

        rows = reports.revenue_by_month(self.store, months=4, today=TODAY)
        self.assertEqual(rows, [
            {"month": "2026-03", "billed_cents": 1000,
             "collected_cents": 500},
            {"month": "2026-04", "billed_cents": 0, "collected_cents": 0},
            {"month": "2026-05", "billed_cents": 2000,
             "collected_cents": 0},
            {"month": "2026-06", "billed_cents": 3000,
             "collected_cents": 1500},
        ])

    def test_revenue_year_boundary_and_bad_months(self):
        rows = reports.revenue_by_month(self.store, months=3,
                                        today="2026-01-10")
        self.assertEqual([r["month"] for r in rows],
                         ["2025-11", "2025-12", "2026-01"])
        for bad in (0, -1, 121, "3", True, 2.5):
            with self.assertRaises(ValidationError):
                reports.revenue_by_month(self.store, months=bad, today=TODAY)

    def test_arrears_bucket_boundaries(self):
        client = self.client("Alpha")
        # (due date, total, paid) with today = 2026-06-15.
        cases = [
            ("2026-06-16", 100, 0),      # not yet due -> current
            ("2026-06-15", 200, 0),      # due today -> current
            ("2026-06-14", 1000, 600),   # 1 day, outstanding 400
            ("2026-05-16", 800, 0),      # exactly 30 -> 1_30
            ("2026-05-15", 1600, 0),     # 31 -> 31_60
            ("2026-04-16", 3200, 0),     # exactly 60 -> 31_60
            ("2026-04-15", 6400, 0),     # 61 -> 61_90
            ("2026-03-17", 12800, 0),    # exactly 90 -> 61_90
            ("2026-03-16", 25600, 0),    # 91 -> over_90
        ]
        for due, total, paid in cases:
            charge = self.charge(client, total, due=due,
                                 issued="2026-01-01")
            if paid:
                self.payment(charge, paid, paid="2026-06-01")
        settled = self.charge(client, 5000, due="2026-01-01",
                              issued="2025-12-01", status="paid")
        self.payment(settled, 5000, paid="2026-01-02")  # excluded
        self.charge(client, 7000, due="2026-01-01", issued="2025-12-01",
                    status="void")  # excluded

        result = reports.arrears(self.store, today=TODAY)
        buckets = result["buckets"]
        self.assertEqual(buckets["current"],
                         {"count": 2, "outstanding_cents": 300})
        self.assertEqual(buckets["1_30"],
                         {"count": 2, "outstanding_cents": 1200})
        self.assertEqual(buckets["31_60"],
                         {"count": 2, "outstanding_cents": 4800})
        self.assertEqual(buckets["61_90"],
                         {"count": 2, "outstanding_cents": 19200})
        self.assertEqual(buckets["over_90"],
                         {"count": 1, "outstanding_cents": 25600})
        self.assertEqual(result["total_count"], 9)
        self.assertEqual(result["total_outstanding_cents"], 51100)
        # Charges sorted by due date; days_overdue never negative.
        self.assertEqual(
            [c["days_overdue"] for c in result["charges"]],
            [91, 90, 61, 60, 31, 30, 1, 0, 0],
        )
        partial = [c for c in result["charges"]
                   if c["due_date"] == "2026-06-14"][0]
        self.assertEqual(partial["paid_cents"], 600)
        self.assertEqual(partial["outstanding_cents"], 400)
        self.assertEqual(partial["client_name"], "Alpha")


class ProfitabilityQualityTests(FixtureMixin, unittest.TestCase):
    def test_site_profitability_math(self):
        client = self.client("Alpha")
        site = self.site(client, "Alpha HQ")
        self.site(client, "Empty Site")
        ann = self.cleaner("Ann", rate=6000)   # 60.00/hour
        ben = self.cleaner("Ben", rate=1000)   # 10.00/hour

        j1 = self.job(site, "2026-06-10", status="completed",
                      cleaner_id=ann, duration=90)   # labor 9000
        j2 = self.job(site, "2026-06-11", status="completed",
                      cleaner_id=ben, duration=25)   # 25000/60 -> 417
        j3 = self.job(site, "2026-06-12", status="completed",
                      duration=60)                   # unassigned: 0
        j4 = self.job(site, "2026-06-13", cleaner_id=ann, duration=600)
        old = self.job(site, "2026-05-31", status="completed",
                       cleaner_id=ann, duration=600)  # outside range

        self.charge(client, 20000, due="2026-07-10", job_id=j1)
        self.charge(client, 5000, due="2026-07-11", job_id=j2)
        self.charge(client, 7000, due="2026-07-13", job_id=j4)
        self.charge(client, 9999, due="2026-07-12", job_id=j3,
                    status="void")                   # excluded
        self.charge(client, 12345, due="2026-07-01")  # no job: excluded
        self.charge(client, 8888, due="2026-06-30", issued="2026-05-31",
                    job_id=old)                      # outside range

        soap = self.supply("Soap", cost=250)
        cloth = self.supply("Cloth", cost=100)
        self.movement(soap, -3, job_id=j1)     # 750
        self.movement(soap, 1, job_id=j1, reason="return")  # -250
        self.movement(cloth, -2, job_id=j2)    # 200
        self.movement(soap, -10, job_id=j4)    # not completed: excluded
        self.movement(soap, -5)                # no job: excluded

        rows = reports.site_profitability(
            self.store, "2026-06-01", "2026-06-30")
        by_name = {r["site_name"]: r for r in rows}
        hq = by_name["Alpha HQ"]
        self.assertEqual(hq["completed_jobs"], 3)
        # Revenue is net of VAT (net - discount) over non-void charges
        # for completed jobs only: 20000 + 5000.  The 7000 charge sits
        # on a merely scheduled job and does not count.
        self.assertEqual(hq["revenue_cents"], 25000)
        self.assertEqual(hq["labor_cost_cents"], 9417)
        self.assertEqual(hq["supply_cost_cents"], 700)
        self.assertEqual(hq["profit_cents"], 25000 - 9417 - 700)
        empty = by_name["Empty Site"]
        self.assertEqual(empty["completed_jobs"], 0)
        self.assertEqual(empty["profit_cents"], 0)

    def test_quality_averages_and_low_scores(self):
        client = self.client("Alpha")
        s1 = self.site(client, "Alpha HQ")
        s2 = self.site(client, "Alpha Annex")
        ann = self.cleaner("Ann")
        ben = self.cleaner("Ben")
        j1 = self.job(s1, "2026-06-10", status="completed", cleaner_id=ann)
        j2 = self.job(s1, "2026-06-11", status="completed", cleaner_id=ann)
        j3 = self.job(s2, "2026-06-12", status="completed", cleaner_id=ben)
        j4 = self.job(s1, "2026-06-13", status="completed")  # unassigned
        old = self.job(s1, "2026-05-20", status="completed", cleaner_id=ann)
        self.inspection(j1, 80)
        self.inspection(j2, 60)
        self.inspection(j3, 90)
        self.inspection(j4, 50)
        self.inspection(old, 10)  # outside range

        result = reports.quality(self.store, "2026-06-01", "2026-06-30")
        self.assertEqual(result["inspection_count"], 4)
        self.assertEqual(result["avg_score"], 70.0)
        per_cleaner = {r["cleaner_name"]: r for r in result["per_cleaner"]}
        self.assertEqual(per_cleaner["Ann"]["inspections"], 2)
        self.assertEqual(per_cleaner["Ann"]["avg_score"], 70.0)
        self.assertEqual(per_cleaner["Ben"]["avg_score"], 90.0)
        self.assertEqual(per_cleaner[None]["avg_score"], 50.0)
        per_site = {r["site_name"]: r for r in result["per_site"]}
        self.assertEqual(per_site["Alpha HQ"]["inspections"], 3)
        self.assertAlmostEqual(per_site["Alpha HQ"]["avg_score"], 190 / 3)
        self.assertEqual(per_site["Alpha Annex"]["avg_score"], 90.0)
        self.assertEqual([r["score"] for r in result["low_scores"]],
                         [50, 60])
        self.assertEqual(result["low_scores"][0]["site_name"], "Alpha HQ")

    def test_quality_empty_range(self):
        result = reports.quality(self.store, "2026-06-01", "2026-06-30")
        self.assertEqual(result["inspection_count"], 0)
        self.assertIsNone(result["avg_score"])
        self.assertEqual(result["per_cleaner"], [])
        self.assertEqual(result["low_scores"], [])


class StatementTests(FixtureMixin, unittest.TestCase):
    def test_client_statement_totals(self):
        client = self.client("Alpha")
        other = self.client("Beta")
        ch1 = self.charge(client, 10000, due="2026-07-01",
                          issued="2026-06-01", status="partial")
        self.payment(ch1, 3000, paid="2026-06-05")
        self.payment(ch1, 2000, paid="2026-06-06")
        ch2 = self.charge(client, 4000, due="2026-07-02",
                          issued="2026-06-02", status="paid")
        self.payment(ch2, 4000, paid="2026-06-07")
        self.charge(client, 9999, due="2026-07-03", issued="2026-06-03",
                    status="void")
        self.charge(other, 7777, due="2026-07-01", issued="2026-06-01")

        result = reports.client_statement(self.store, client)
        self.assertEqual(result["client"]["name"], "Alpha")
        self.assertEqual(len(result["charges"]), 3)
        first = result["charges"][0]
        self.assertEqual(first["paid_cents"], 5000)
        self.assertEqual(first["outstanding_cents"], 5000)
        self.assertEqual(len(first["payments"]), 2)
        self.assertEqual(result["totals"], {
            "charge_count": 3,
            "billed_cents": 14000,
            "paid_cents": 9000,
            "outstanding_cents": 5000,
        })

    def test_statement_unknown_client(self):
        with self.assertRaises(NotFoundError):
            reports.client_statement(self.store, 424242)


class CsvTests(FixtureMixin, unittest.TestCase):
    def fresh(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        return store

    def test_formula_injection_round_trip(self):
        values = ["=2+2", "'+x", "@handle", "-minus", "+plus",
                  "\ttabbed", "''=double", "plain", "'quoted"]
        for value in values:
            self.client(value, notes=value)
        text = io_csv.export_csv(self.store, "clients")
        self.assertIn("'=2+2", text)
        self.assertIn("''+x", text)       # original quote preserved
        self.assertIn("'@handle", text)
        self.assertIn("'-minus", text)
        self.assertIn("'+plus", text)
        self.assertIn("'\ttabbed", text)

        other = self.fresh()
        imported = io_csv.import_csv(other, "clients", text)
        self.assertEqual(imported, len(values))
        # Byte-identical re-export and identical stored values.
        self.assertEqual(io_csv.export_csv(other, "clients"), text)
        stored = [r["name"] for r in other.all(
            "SELECT name FROM clients ORDER BY id")]
        self.assertEqual(stored, values)

    def test_export_header_and_negative_int_not_quoted(self):
        client = self.client("Alpha")
        site = self.site(client, "Alpha HQ")
        job = self.job(site, TODAY, status="completed")
        soap = self.supply("Soap")
        self.movement(soap, -5, job_id=job)
        text = io_csv.export_csv(self.store, "supply_movements")
        lines = text.splitlines()
        self.assertEqual(lines[0], ",".join(TABLES["supply_movements"]))
        self.assertIn(",-5,", lines[1])
        self.assertNotIn("'-5", text)

    def test_import_nullable_and_explicit_ids(self):
        client = self.client("Alpha")
        site = self.site(client, "Alpha HQ")
        text = make_csv("jobs", [{
            "id": 77, "plan_id": "", "site_id": site, "cleaner_id": "",
            "scheduled_date": TODAY, "start_time": "09:00",
            "duration_minutes": 60, "status": "scheduled",
            "price_cents": 10000, "notes": "", "completed_at": "",
            "created_at": TS, "updated_at": TS,
        }])
        self.assertEqual(io_csv.import_csv(self.store, "jobs", text), 1)
        row = self.store.one("SELECT * FROM jobs WHERE id = 77")
        self.assertIsNone(row["plan_id"])
        self.assertIsNone(row["cleaner_id"])
        self.assertIsNone(row["completed_at"])
        # Re-exporting and re-importing elsewhere is byte-identical.
        exported = io_csv.export_csv(self.store, "jobs")
        other = self.fresh()
        io_csv.import_csv(other, "clients",
                          io_csv.export_csv(self.store, "clients"))
        io_csv.import_csv(other, "sites",
                          io_csv.export_csv(self.store, "sites"))
        io_csv.import_csv(other, "jobs", exported)
        self.assertEqual(io_csv.export_csv(other, "jobs"), exported)

    def test_import_atomic_rollback_on_bad_fk(self):
        client = self.client("Alpha")
        self.site(client, "Existing")
        before = io_csv.export_csv(self.store, "sites")
        text = make_csv("sites", [
            {"id": 90, "client_id": client, "name": "Good",
             "address": "", "area_sqm": 10, "access_notes": "",
             "active": 1, "created_at": TS, "updated_at": TS},
            {"id": 91, "client_id": 999999, "name": "Bad FK",
             "address": "", "area_sqm": 10, "access_notes": "",
             "active": 1, "created_at": TS, "updated_at": TS},
        ])
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "sites", text)
        # The good row was rolled back too.
        self.assertEqual(io_csv.export_csv(self.store, "sites"), before)

    def test_import_atomic_rollback_on_bad_int(self):
        text = make_csv("clients", [
            {"id": 90, "name": "Good", "email": "", "phone": "",
             "address": "", "notes": "", "active": 1,
             "created_at": TS, "updated_at": TS},
            {"id": 91, "name": "Bad", "email": "", "phone": "",
             "address": "", "notes": "", "active": "yes",
             "created_at": TS, "updated_at": TS},
        ])
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "clients", text)
        self.assertEqual(
            self.store.one("SELECT COUNT(*) AS n FROM clients")["n"], 0)

    def test_import_rejects_bad_input(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "nope", "a,b\n1,2\n")
        with self.assertRaises(ValidationError):
            io_csv.export_csv(self.store, "nope")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "clients", "")
        with self.assertRaises(ValidationError):  # wrong header
            io_csv.import_csv(self.store, "clients", "id,name\n1,Alpha\n")
        header = ",".join(TABLES["clients"])
        with self.assertRaises(ValidationError):  # wrong column count
            io_csv.import_csv(self.store, "clients",
                              header + "\n1,Alpha\n")
        for bad_int in ("1.0", "+5", " 5", "5 ", "five", ""):
            row = {"id": 5, "name": "Alpha", "email": "", "phone": "",
                   "address": "", "notes": "", "active": bad_int,
                   "created_at": TS, "updated_at": TS}
            with self.assertRaises(ValidationError, msg=bad_int):
                io_csv.import_csv(self.store, "clients",
                                  make_csv("clients", [row]))

    def test_import_duplicate_id_rolls_back(self):
        client = self.client("Alpha")
        text = make_csv("clients", [
            {"id": client, "name": "Copy", "email": "", "phone": "",
             "address": "", "notes": "", "active": 1,
             "created_at": TS, "updated_at": TS},
        ])
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "clients", text)
        names = [r["name"] for r in self.store.all(
            "SELECT name FROM clients ORDER BY id")]
        self.assertEqual(names, ["Alpha"])

    def build_rich_database(self):
        self.store.set_setting("company_name", "=Formula Co")
        client = self.client("=Alpha", notes="'+note")
        site = self.site(client, "Alpha HQ", area_sqm=120)
        cleaner = self.cleaner("Ann")
        plan = self.store.insert("plans", {
            "site_id": site, "name": "Weekly", "frequency_days": 7,
            "start_date": "2026-06-01", "end_date": None,
            "start_time": "09:00", "duration_minutes": 90,
            "price_cents": 15000,
            "checklist": '["Kitchen, deep", "Bath"]', "active": 1,
            "created_at": TS, "updated_at": TS,
        })
        job = self.job(site, "2026-06-08", status="completed",
                       cleaner_id=cleaner, duration=90, price=15000,
                       plan_id=plan)
        self.store.insert("job_checklist", {
            "job_id": job, "label": "Kitchen, deep", "done": 1,
            "done_at": TS, "sort_order": 0,
            "created_at": TS, "updated_at": TS,
        })
        self.store.insert("job_checklist", {
            "job_id": job, "label": "Bath", "done": 0,
            "done_at": None, "sort_order": 1,
            "created_at": TS, "updated_at": TS,
        })
        soap = self.supply("Soap", stock=7, reorder=2, cost=250)
        self.movement(soap, -3, job_id=job)
        self.inspection(job, 88)
        charge = self.charge(client, 17700, due="2026-07-08",
                             issued="2026-06-08", status="partial",
                             job_id=job)
        self.payment(charge, 7700, paid="2026-06-09")
        self.issue(site, job_id=job)
        return client

    def test_snapshot_round_trip_into_fresh_db(self):
        self.build_rich_database()
        snapshot = io_csv.export_snapshot(self.store)
        self.assertEqual(set(snapshot), set(TABLES))

        other = self.fresh()
        counts = io_csv.import_snapshot(other, snapshot)
        self.assertEqual(counts["clients"], 1)
        self.assertEqual(counts["jobs"], 1)
        self.assertEqual(counts["job_checklist"], 2)
        self.assertEqual(counts["payments"], 1)
        self.assertEqual(counts["settings"], len(TABLES) and
                         snapshot["settings"].count("\n") - 1)
        # Full equality: re-exporting the restored DB matches byte for
        # byte, including the formula-guarded company name setting.
        self.assertEqual(io_csv.export_snapshot(other), snapshot)
        self.assertEqual(other.get_setting("company_name"), "=Formula Co")

    def test_snapshot_into_non_empty_db_rejected(self):
        self.build_rich_database()
        snapshot = io_csv.export_snapshot(self.store)
        with self.assertRaises(StateError):
            io_csv.import_snapshot(self.store, snapshot)

    def test_snapshot_missing_or_unknown_table(self):
        snapshot = io_csv.export_snapshot(self.store)
        broken = dict(snapshot)
        del broken["jobs"]
        with self.assertRaises(ValidationError):
            io_csv.import_snapshot(self.fresh(), broken)
        broken = dict(snapshot)
        broken["mystery"] = "a\n1\n"
        with self.assertRaises(ValidationError):
            io_csv.import_snapshot(self.fresh(), broken)

    def test_export_all_covers_every_table(self):
        exported = io_csv.export_all(self.store)
        self.assertEqual(list(exported), list(TABLES))
        # Settings are seeded and exported sorted by key.
        settings_lines = exported["settings"].splitlines()
        self.assertEqual(settings_lines[0], "key,value")
        keys = [line.split(",", 1)[0] for line in settings_lines[1:]]
        self.assertEqual(keys, sorted(keys))
        self.assertIn("tax_rate_bp", keys)


if __name__ == "__main__":
    unittest.main()
