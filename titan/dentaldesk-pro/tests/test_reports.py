"""Tests for dentaldesk.reports with hand-checked fixture numbers.

Fixture (today = 2026-01-15), built with direct inserts so every number
below can be verified by hand:

Patients: 1 Alice, 2 Bob, 3 Cara.  Dentists: 1 Dr One (active),
2 Dr Two (active), 3 Dr Three (inactive).

Appointments:
  1: p1/d1 2026-01-15 09:00-09:30 scheduled   (today, 30 min)
  2: p2/d1 2026-01-15 10:00-11:00 completed   (today, 60 min)
  3: p3/d2 2026-01-15 12:00-12:45 cancelled   (today, excluded)
  4: p1/d2 2026-01-20 09:00-10:30 scheduled   (upcoming, 90 min)
  5: p2/d2 2026-01-10 09:00-09:20 completed   (past, 20 min)
  6: p3/d1 2026-01-16 09:00-09:30 no_show     (future, excluded)
  7: p3/d1 2026-01-14 09:00-09:40 completed   (past, 40 min)

Charges (non-voided): p1 10000 @2025-12-01 + 5000 @2026-01-05,
p2 30000 @2026-01-03, p3 2000 @2025-12-20.  Plus p1 9999 voided.
Payments: p1 4000 @2025-12-02, p2 35000 @2026-01-04 (credit),
p3 2000 @2025-12-21.
=> charged 47000, paid 41000, arrears: p1 owes 11000 only.

Recalls: p1 checkup due 2026-01-01 pending (overdue),
p2 hygiene due 2026-01-15 pending (today), p3 xray due 2026-02-14
pending (today+30), p1 fluoride due 2026-02-15 pending (today+31),
p2 checkup due 2025-12-01 done.
=> recalls_due (30d window incl today) 2, recalls_overdue 1.

Lab orders: 1 ordered due 2026-01-10 (overdue), 2 sent due 2026-01-20,
3 fitted due 2026-01-01 (closed), 4 cancelled due 2026-01-01,
5 received due 2026-01-12 (still open, overdue).
=> lab_open 3, lab_overdue 2.

Supplies: gloves qty 5 reorder 5 (low), masks qty 2 reorder 10 (low),
gauze qty 50 reorder 10 (fine).  => low_supplies 2.

Plans: 1 draft (p1) items 10000 completed + 30000 pending +
5000 cancelled; 2 approved (p2) items 20000 pending + 20000 pending;
3 completed (p3) item 7000 completed; 4 cancelled (p3) no items.
=> open_plans 2.
"""

from datetime import date

import pytest

from dentaldesk import reports
from dentaldesk.errors import ValidationError
from dentaldesk.services import DentalService
from dentaldesk.store import Store

TODAY = "2026-01-15"


def make_store():
    store = Store(":memory:")
    c = store.conn
    c.executemany(
        "INSERT INTO patients (id, name) VALUES (?, ?)",
        [(1, "Alice"), (2, "Bob"), (3, "Cara")])
    c.executemany(
        "INSERT INTO dentists (id, name, active) VALUES (?, ?, ?)",
        [(1, "Dr One", 1), (2, "Dr Two", 1), (3, "Dr Three", 0)])
    c.executemany(
        "INSERT INTO appointments"
        " (id, patient_id, dentist_id, start_at, end_at, status)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [
            (1, 1, 1, "2026-01-15T09:00:00", "2026-01-15T09:30:00",
             "scheduled"),
            (2, 2, 1, "2026-01-15T10:00:00", "2026-01-15T11:00:00",
             "completed"),
            (3, 3, 2, "2026-01-15T12:00:00", "2026-01-15T12:45:00",
             "cancelled"),
            (4, 1, 2, "2026-01-20T09:00:00", "2026-01-20T10:30:00",
             "scheduled"),
            (5, 2, 2, "2026-01-10T09:00:00", "2026-01-10T09:20:00",
             "completed"),
            (6, 3, 1, "2026-01-16T09:00:00", "2026-01-16T09:30:00",
             "no_show"),
            (7, 3, 1, "2026-01-14T09:00:00", "2026-01-14T09:40:00",
             "completed"),
        ])
    c.executemany(
        "INSERT INTO charges"
        " (id, patient_id, description, amount_cents, charge_date, voided)"
        " VALUES (?, ?, 'work', ?, ?, ?)",
        [
            (1, 1, 10000, "2025-12-01", 0),
            (2, 1, 5000, "2026-01-05", 0),
            (3, 2, 30000, "2026-01-03", 0),
            (4, 3, 2000, "2025-12-20", 0),
            (5, 1, 9999, "2026-01-06", 1),
        ])
    c.executemany(
        "INSERT INTO payments (id, patient_id, amount_cents, payment_date)"
        " VALUES (?, ?, ?, ?)",
        [
            (1, 1, 4000, "2025-12-02"),
            (2, 2, 35000, "2026-01-04"),
            (3, 3, 2000, "2025-12-21"),
        ])
    c.executemany(
        "INSERT INTO recalls"
        " (id, patient_id, recall_type, due_date, completed_date, status)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [
            (1, 1, "checkup", "2026-01-01", None, "pending"),
            (2, 2, "hygiene", "2026-01-15", None, "pending"),
            (3, 3, "xray", "2026-02-14", None, "pending"),
            (4, 1, "fluoride", "2026-02-15", None, "pending"),
            (5, 2, "checkup", "2025-12-01", "2025-12-02", "done"),
        ])
    c.executemany(
        "INSERT INTO lab_orders"
        " (id, patient_id, lab_name, work_type, tooth, due_date,"
        "  cost_cents, status) VALUES (?, ?, 'Lab', 'crown', 16, ?, ?, ?)",
        [
            (1, 1, "2026-01-10", 12000, "ordered"),
            (2, 2, "2026-01-20", 8000, "sent"),
            (3, 3, "2026-01-01", 5000, "fitted"),
            (4, 1, "2026-01-01", 5000, "cancelled"),
            (5, 2, "2026-01-12", 6000, "received"),
        ])
    c.executemany(
        "INSERT INTO supplies (id, name, quantity, reorder_level)"
        " VALUES (?, ?, ?, ?)",
        [(1, "gloves", 5, 5), (2, "masks", 2, 10), (3, "gauze", 50, 10)])
    c.executemany(
        "INSERT INTO treatment_plans (id, patient_id, dentist_id, title,"
        " status) VALUES (?, ?, 1, ?, ?)",
        [
            (1, 1, "Alice plan", "draft"),
            (2, 2, "Bob plan", "approved"),
            (3, 3, "Cara plan", "completed"),
            (4, 3, "Cara old", "cancelled"),
        ])
    c.executemany(
        "INSERT INTO plan_items"
        " (id, plan_id, tooth, procedure, price_cents, status,"
        "  completed_date) VALUES (?, ?, 16, 'filling', ?, ?, ?)",
        [
            (1, 1, 10000, "completed", "2026-01-05"),
            (2, 1, 30000, "pending", None),
            (3, 1, 5000, "cancelled", None),
            (4, 2, 20000, "pending", None),
            (5, 2, 20000, "pending", None),
            (6, 3, 7000, "completed", "2026-01-02"),
        ])
    return store


@pytest.fixture()
def store():
    s = make_store()
    yield s
    s.close()


@pytest.fixture()
def empty():
    s = Store(":memory:")
    yield s
    s.close()


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

def test_dashboard_counts(store):
    d = reports.dashboard(store, TODAY)
    assert d["today"] == TODAY
    assert d["patients"] == 3
    assert d["dentists"] == 2          # active only
    assert d["dentists_total"] == 3
    assert d["appointments_today"] == 2      # cancelled excluded
    assert d["scheduled_upcoming"] == 1      # no_show excluded


def test_dashboard_money_hand_checked(store):
    d = reports.dashboard(store, TODAY)
    assert d["charged_cents"] == 47000       # voided 9999 excluded
    assert d["paid_cents"] == 41000
    assert d["arrears_cents"] == 11000       # Bob's credit not offset
    assert d["arrears_patients"] == 1


def test_dashboard_recalls_lab_supplies_plans(store):
    d = reports.dashboard(store, TODAY)
    assert d["recalls_due"] == 2
    assert d["recalls_overdue"] == 1
    assert d["lab_open"] == 3
    assert d["lab_overdue"] == 2
    assert d["low_supplies"] == 2
    assert d["open_plans"] == 2


def test_dashboard_nested_views_match(store):
    d = reports.dashboard(store, TODAY)
    assert d["counts"]["patients"] == d["patients"]
    assert d["counts"]["appointments_today"] == 2
    assert d["money"]["arrears_cents"] == d["arrears_cents"]
    assert d["money"]["charged_cents"] == 47000


def test_dashboard_accepts_date_object(store):
    assert reports.dashboard(store, date(2026, 1, 15))["today"] == TODAY


def test_dashboard_empty(empty):
    d = reports.dashboard(empty, TODAY)
    assert d["patients"] == 0
    assert d["charged_cents"] == 0
    assert d["arrears_cents"] == 0
    assert d["appointments_today"] == 0
    assert d["open_plans"] == 0


@pytest.mark.parametrize("bad", ["2026-13-01", "15/01/2026", "",
                                 "2026-02-30", None, 20260115])
def test_dashboard_rejects_bad_today(store, bad):
    with pytest.raises(ValidationError):
        reports.dashboard(store, bad)


def test_dashboard_other_day(store):
    d = reports.dashboard(store, "2026-01-20")
    assert d["appointments_today"] == 1
    assert d["scheduled_upcoming"] == 0
    assert d["recalls_overdue"] == 2     # 01-01 and 01-15 now overdue
    assert d["lab_overdue"] == 2         # due 01-20 not yet overdue


# ---------------------------------------------------------------------------
# Arrears
# ---------------------------------------------------------------------------

def test_arrears_only_positive_balances(store):
    rows = reports.arrears(store)
    assert len(rows) == 1
    row = rows[0]
    assert row["patient_id"] == 1
    assert row["name"] == "Alice"
    assert row["charged_cents"] == 15000
    assert row["paid_cents"] == 4000
    assert row["balance_cents"] == 11000
    assert row["oldest_charge_date"] == "2025-12-01"


def test_arrears_sorted_desc_with_tiebreak(store):
    c = store.conn
    # Cara now owes 2000; add Dan owing 11000 (tie with Alice) and
    # Eve owing 500.  Tie breaks by name: Alice before Dan.
    c.execute("INSERT INTO patients (id, name) VALUES (4, 'Dan')")
    c.execute("INSERT INTO patients (id, name) VALUES (5, 'Eve')")
    c.executemany(
        "INSERT INTO charges (patient_id, description, amount_cents,"
        " charge_date) VALUES (?, 'work', ?, '2026-01-07')",
        [(3, 2000), (4, 11000), (5, 500)])
    rows = reports.arrears(store)
    assert [(r["name"], r["balance_cents"]) for r in rows] == [
        ("Alice", 11000), ("Dan", 11000), ("Cara", 2000), ("Eve", 500)]


def test_arrears_empty(empty):
    assert reports.arrears(empty) == []


def test_arrears_voided_charge_ignored(store):
    store.conn.execute("UPDATE charges SET voided = 1 WHERE id = 1")
    rows = reports.arrears(store)
    # Alice: charged 5000, paid 4000 -> 1000; oldest live charge 01-05.
    assert rows[0]["balance_cents"] == 1000
    assert rows[0]["oldest_charge_date"] == "2026-01-05"


def test_arrears_payment_clears(store):
    store.conn.execute(
        "INSERT INTO payments (patient_id, amount_cents, payment_date)"
        " VALUES (1, 11000, '2026-01-15')")
    assert reports.arrears(store) == []


# ---------------------------------------------------------------------------
# Recalls due
# ---------------------------------------------------------------------------

def test_recalls_due_default_window(store):
    rows = reports.recalls_due(store, TODAY)
    assert [r["recall_id"] for r in rows] == [1, 2, 3]
    assert rows[0]["days_until"] == -14
    assert rows[0]["overdue"] is True
    assert rows[0]["patient_name"] == "Alice"
    assert rows[0]["recall_type"] == "checkup"
    assert rows[1]["days_until"] == 0
    assert rows[1]["overdue"] is False
    assert rows[2]["days_until"] == 30
    assert rows[2]["overdue"] is False


def test_recalls_due_zero_window_includes_overdue_and_today(store):
    rows = reports.recalls_due(store, TODAY, within_days=0)
    assert [r["recall_id"] for r in rows] == [1, 2]


def test_recalls_due_wider_window(store):
    rows = reports.recalls_due(store, TODAY, within_days=31)
    assert [r["recall_id"] for r in rows] == [1, 2, 3, 4]


def test_recalls_due_excludes_done(store):
    rows = reports.recalls_due(store, TODAY, within_days=3650)
    assert 5 not in [r["recall_id"] for r in rows]


@pytest.mark.parametrize("bad", [-1, 3651, "30", 1.5, True, None])
def test_recalls_due_rejects_bad_window(store, bad):
    with pytest.raises(ValidationError):
        reports.recalls_due(store, TODAY, within_days=bad)


def test_recalls_due_empty(empty):
    assert reports.recalls_due(empty, TODAY) == []


# ---------------------------------------------------------------------------
# Dentist workload
# ---------------------------------------------------------------------------

def test_workload_full_range(store):
    rows = reports.dentist_workload(store, "2026-01-01", "2026-01-31")
    by_id = {r["dentist_id"]: r for r in rows}
    # Dr One: appts 1 (30m sched), 2 (60m done), 7 (40m done);
    # appt 6 no_show counted separately.
    assert by_id[1]["appointments"] == 3
    assert by_id[1]["completed"] == 2
    assert by_id[1]["minutes"] == 130
    assert by_id[1]["completed_minutes"] == 100
    assert by_id[1]["no_show"] == 1
    assert by_id[1]["cancelled"] == 0
    # Dr Two: appt 4 (90m sched), 5 (20m done); appt 3 cancelled.
    assert by_id[2]["appointments"] == 2
    assert by_id[2]["completed"] == 1
    assert by_id[2]["minutes"] == 110
    assert by_id[2]["completed_minutes"] == 20
    assert by_id[2]["cancelled"] == 1
    # Inactive dentist still listed with zeros.
    assert by_id[3]["appointments"] == 0
    assert by_id[3]["minutes"] == 0


def test_workload_single_day(store):
    rows = reports.dentist_workload(store, TODAY, TODAY)
    by_id = {r["dentist_id"]: r for r in rows}
    assert by_id[1]["appointments"] == 2
    assert by_id[1]["minutes"] == 90
    assert by_id[2]["appointments"] == 0
    assert by_id[2]["cancelled"] == 1


def test_workload_sorted_by_name(store):
    rows = reports.dentist_workload(store, "2026-01-01", "2026-01-31")
    assert [r["name"] for r in rows] == ["Dr One", "Dr Three", "Dr Two"]


def test_workload_rejects_reversed_range(store):
    with pytest.raises(ValidationError):
        reports.dentist_workload(store, "2026-02-01", "2026-01-01")


@pytest.mark.parametrize("start,end", [("bad", TODAY), (TODAY, "2026-13-01"),
                                       (None, TODAY)])
def test_workload_rejects_bad_dates(store, start, end):
    with pytest.raises(ValidationError):
        reports.dentist_workload(store, start, end)


def test_workload_empty(empty):
    assert reports.dentist_workload(empty, TODAY, TODAY) == []


# ---------------------------------------------------------------------------
# Revenue by month
# ---------------------------------------------------------------------------

def test_revenue_by_month_hand_checked(store):
    rows = reports.revenue_by_month(store)
    assert rows == [
        # Dec: charges 10000+2000, payments 4000+2000
        {"month": "2025-12", "charged_cents": 12000,
         "paid_cents": 6000, "net_cents": -6000},
        # Jan: charges 5000+30000 (voided excluded), payments 35000
        {"month": "2026-01", "charged_cents": 35000,
         "paid_cents": 35000, "net_cents": 0},
    ]


def test_revenue_month_with_only_payment(store):
    store.conn.execute(
        "INSERT INTO payments (patient_id, amount_cents, payment_date)"
        " VALUES (1, 1234, '2026-03-02')")
    rows = reports.revenue_by_month(store)
    assert rows[-1] == {"month": "2026-03", "charged_cents": 0,
                        "paid_cents": 1234, "net_cents": 1234}


def test_revenue_month_with_only_charge(store):
    store.conn.execute(
        "INSERT INTO charges (patient_id, description, amount_cents,"
        " charge_date) VALUES (1, 'work', 777, '2026-04-01')")
    rows = reports.revenue_by_month(store)
    assert rows[-1]["charged_cents"] == 777
    assert rows[-1]["paid_cents"] == 0
    assert rows[-1]["net_cents"] == -777


def test_revenue_empty(empty):
    assert reports.revenue_by_month(empty) == []


def test_revenue_totals_match_dashboard(store):
    rows = reports.revenue_by_month(store)
    d = reports.dashboard(store, TODAY)
    assert sum(r["charged_cents"] for r in rows) == d["charged_cents"]
    assert sum(r["paid_cents"] for r in rows) == d["paid_cents"]


# ---------------------------------------------------------------------------
# Lab due
# ---------------------------------------------------------------------------

def test_lab_due_open_sorted_with_overdue_flags(store):
    rows = reports.lab_due(store, TODAY)
    assert [r["lab_order_id"] for r in rows] == [1, 5, 2]
    assert rows[0]["overdue"] is True
    assert rows[0]["days_until"] == -5
    assert rows[0]["patient_name"] == "Alice"
    assert rows[0]["cost_cents"] == 12000
    assert rows[1]["status"] == "received"
    assert rows[1]["overdue"] is True
    assert rows[1]["days_until"] == -3
    assert rows[2]["overdue"] is False
    assert rows[2]["days_until"] == 5


def test_lab_due_excludes_fitted_and_cancelled(store):
    ids = [r["lab_order_id"] for r in reports.lab_due(store, TODAY)]
    assert 3 not in ids and 4 not in ids


def test_lab_due_empty(empty):
    assert reports.lab_due(empty, TODAY) == []


def test_lab_due_rejects_bad_today(store):
    with pytest.raises(ValidationError):
        reports.lab_due(store, "not-a-date")


# ---------------------------------------------------------------------------
# Plan progress
# ---------------------------------------------------------------------------

def test_plan_progress_open_plans_only(store):
    rows = reports.plan_progress(store)
    assert [r["plan_id"] for r in rows] == [1, 2]


def test_plan_progress_totals_exclude_cancelled_items(store):
    row = reports.plan_progress(store)[0]
    assert row["title"] == "Alice plan"
    assert row["patient_name"] == "Alice"
    assert row["items_total"] == 2
    assert row["items_completed"] == 1
    assert row["items_pending"] == 1
    assert row["total_cents"] == 40000
    assert row["completed_cents"] == 10000
    assert row["remaining_cents"] == 30000
    assert row["percent_complete"] == 50.0
    assert row["percent_complete_cents"] == 25.0


def test_plan_progress_no_completed_items(store):
    row = reports.plan_progress(store)[1]
    assert row["items_total"] == 2
    assert row["items_completed"] == 0
    assert row["total_cents"] == 40000
    assert row["remaining_cents"] == 40000
    assert row["percent_complete"] == 0.0
    assert row["percent_complete_cents"] == 0.0


def test_plan_progress_plan_without_items(store):
    store.conn.execute(
        "INSERT INTO treatment_plans (patient_id, dentist_id, title,"
        " status) VALUES (1, 1, 'Empty plan', 'draft')")
    row = reports.plan_progress(store)[-1]
    assert row["items_total"] == 0
    assert row["total_cents"] == 0
    assert row["percent_complete"] == 0.0
    assert row["percent_complete_cents"] == 0.0


def test_plan_progress_empty(empty):
    assert reports.plan_progress(empty) == []


# ---------------------------------------------------------------------------
# Cross-report consistency on service-seeded demo data
# ---------------------------------------------------------------------------

def test_demo_data_reports_consistent():
    store = Store(":memory:")
    try:
        DentalService(store).seed_demo(TODAY)
        d = reports.dashboard(store, TODAY)
        assert d["patients"] > 0
        assert d["arrears_cents"] == sum(
            r["balance_cents"] for r in reports.arrears(store))
        assert d["arrears_patients"] == len(reports.arrears(store))
        assert d["lab_open"] == len(reports.lab_due(store, TODAY))
        assert d["open_plans"] == len(reports.plan_progress(store))
        overdue = [r for r in reports.recalls_due(store, TODAY)
                   if r["overdue"]]
        assert d["recalls_overdue"] == len(overdue)
        rows = reports.revenue_by_month(store)
        assert sum(r["charged_cents"] for r in rows) == d["charged_cents"]
        assert sum(r["paid_cents"] for r in rows) == d["paid_cents"]
        workload = reports.dentist_workload(
            store, "2000-01-01", "2100-01-01")
        assert sum(r["appointments"] for r in workload) > 0
    finally:
        store.close()


def test_reports_do_not_write(store):
    before = {
        t: store.conn.execute(
            f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in ("patients", "charges", "payments", "recalls")
    }
    reports.dashboard(store, TODAY)
    reports.arrears(store)
    reports.recalls_due(store, TODAY)
    reports.dentist_workload(store, "2026-01-01", "2026-01-31")
    reports.revenue_by_month(store)
    reports.lab_due(store, TODAY)
    reports.plan_progress(store)
    after = {
        t: store.conn.execute(
            f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in before
    }
    assert before == after
