"""Tests for constructiondesk.reports with hand-checked fixture numbers.

Fixture (today = 2026-01-15), built through the service layer:

Clients: 1 Acme Homes, 2 Beta Retail.
Projects:
  p1 client1 contract 10,000,000c, active, ends 2026-03-01
  p2 client1 contract  5,000,000c, planned, ends 2026-01-10 (past)
  p3 client2 contract  2,000,000c, completed
  p4 client2 contract  1,000,000c, cancelled
Change orders on p1: +500,000 approved, -200,000 approved,
  +777 draft (ignored), +888 rejected (ignored)
  => revised p1 = 10,300,000; total revised (non-cancelled) = 17,300,000.
Budget p1: Materials 3,000,000 + Labor 2,000,000 planned.
Expenses p1: Materials 3,500,000 (2025-12-10, linked to the line),
  Labor 500,000 (2026-01-03), Permits 100,000 (2026-01-04),
  plus a voided 999 (excluded everywhere) => total 4,100,000.
Tasks p1: t1 due 01-10 pending (overdue), t2 milestone due 01-20,
  t3 milestone due 01-29 (today+14), t4 milestone due 01-30 (outside),
  t5 due 01-01 done, t6 due 02-01 depends on t1 (blocked),
  t7 cancelled (excluded from schedule).
Subcontractors: Alpha Electrical, Beta Plumbing, Idle Trades.
Subcontracts: p1/Alpha 1,000,000 active, p1/Beta 500,000 draft,
  p2/Alpha 300,000 completed, p1/Beta 200,000 cancelled.
Materials: p1 Cement planned 100 bags @1000c, received 60, used 60
  (shortfall 40, value 40,000); p1 Steel 10.5t fully received;
  p1 Paint over-received; p2 Timber planned 8 @6000c, received 0
  (shortfall 8, value 48,000).
Invoices: p1 inv1 4,000,000 issued 2025-12-01 due 2025-12-31,
  paid 1,000,000 on 2025-12-15 (balance 3,000,000, 15 days overdue);
  p1 inv2 2,000,000 issued 2026-01-05 due 2026-02-04 unpaid;
  p3 inv3 500,000 issued 2025-11-01 due 2025-12-01 paid in full
  2025-11-20; p1 inv4 100,000 voided (excluded).
  => outstanding 5,000,000; overdue invoices 1.
Safety: p1 one open fail, one resolved fail, one pass, one na;
  p2 one open fail => open_safety_fails 2.
Daily logs: two on p1.
"""

import sqlite3
from datetime import date

import pytest

from constructiondesk import reports
from constructiondesk.errors import NotFoundError, ValidationError
from constructiondesk.services import ConstructionService
from constructiondesk.store import Store

TODAY = "2026-01-15"


def make_store():
    store = Store(":memory:")
    svc = ConstructionService(store)
    c1 = svc.add_client("Acme Homes")["id"]
    c2 = svc.add_client("Beta Retail")["id"]
    p1 = svc.add_project(c1, "Maple Street build", "1 Maple St",
                         10_000_000, "2026-01-01", "2026-03-01",
                         "Sam")["id"]
    p2 = svc.add_project(c1, "Oak annex", "", 5_000_000,
                         "2025-12-01", "2026-01-10")["id"]
    p3 = svc.add_project(c2, "Shop refit", "", 2_000_000)["id"]
    p4 = svc.add_project(c2, "Dropped job", "", 1_000_000)["id"]
    svc.set_project_status(p1, "active")
    svc.set_project_status(p3, "active")
    svc.set_project_status(p3, "completed")
    svc.set_project_status(p4, "cancelled")

    materials_line = svc.add_budget_line(p1, "Materials", 3_000_000)["id"]
    svc.add_budget_line(p1, "Labor", 2_000_000)
    svc.add_expense(p1, "Materials", 3_500_000, "2025-12-10",
                    budget_line_id=materials_line)
    svc.add_expense(p1, "Labor", 500_000, "2026-01-03")
    svc.add_expense(p1, "Permits", 100_000, "2026-01-04")
    voided = svc.add_expense(p1, "Materials", 999, "2026-01-05")["id"]
    svc.void_expense(voided, "duplicate receipt")

    for amount, path in ((500_000, ("submitted", "approved")),
                         (-200_000, ("submitted", "approved")),
                         (777, ()),
                         (888, ("rejected",))):
        order = svc.add_change_order(p1, f"CO {amount}", amount)["id"]
        for status in path:
            svc.set_change_order_status(order, status)

    t1 = svc.add_task(p1, "Foundations", "2026-01-10")["id"]
    svc.add_task(p1, "Frame up", "2026-01-20", milestone=True)
    svc.add_task(p1, "Roof on", "2026-01-29", milestone=True)
    svc.add_task(p1, "Handover", "2026-01-30", milestone=True)
    t5 = svc.add_task(p1, "Site setup", "2026-01-01")["id"]
    svc.set_task_progress(t5, 100)
    svc.add_task(p1, "Fit-out", "2026-02-01", depends_on_id=t1)
    t7 = svc.add_task(p1, "Dropped task", "2026-01-02")["id"]
    svc.set_task_progress(t7, 0, "cancelled")

    alpha = svc.add_subcontractor("Alpha Electrical", "Electrical")["id"]
    beta = svc.add_subcontractor("Beta Plumbing", "Plumbing")["id"]
    svc.add_subcontractor("Idle Trades", "Painting")
    sub = svc.add_subcontract(p1, alpha, "Electrical", 1_000_000)["id"]
    svc.set_subcontract_status(sub, "active")
    svc.add_subcontract(p1, beta, "Plumbing", 500_000)
    sub = svc.add_subcontract(p2, alpha, "Electrical", 300_000)["id"]
    svc.set_subcontract_status(sub, "active")
    svc.set_subcontract_status(sub, "completed")
    sub = svc.add_subcontract(p1, beta, "Plumbing", 200_000)["id"]
    svc.set_subcontract_status(sub, "cancelled")

    cement = svc.add_material(p1, "Cement", "bags", "100", 1000)["id"]
    svc.receive_material(cement, "60")
    svc.use_material(cement, "60")
    steel = svc.add_material(p1, "Steel", "t", "10.5", 200_000)["id"]
    svc.receive_material(steel, "10.5")
    paint = svc.add_material(p1, "Paint", "l", "20", 500)["id"]
    svc.receive_material(paint, "25")
    svc.use_material(paint, "5")
    svc.add_material(p2, "Timber", "m3", "8", 6000)

    inv1 = svc.add_invoice(p1, 4_000_000, "2025-12-01",
                           "2025-12-31")["id"]
    svc.record_payment(inv1, 1_000_000, "2025-12-15", "transfer")
    svc.add_invoice(p1, 2_000_000, "2026-01-05", "2026-02-04")
    inv3 = svc.add_invoice(p3, 500_000, "2025-11-01", "2025-12-01")["id"]
    svc.record_payment(inv3, 500_000, "2025-11-20", "card")
    inv4 = svc.add_invoice(p1, 100_000, "2026-01-06", "2026-02-05")["id"]
    svc.void_invoice(inv4, "issued in error")

    svc.add_safety_check(p1, "2026-01-05", "Inspector A", "Scaffold",
                         "fail", "2026-01-12")
    resolved = svc.add_safety_check(p1, "2026-01-03", "Inspector A",
                                    "Ladders", "fail")["id"]
    svc.resolve_safety_check(resolved, "2026-01-08")
    svc.add_safety_check(p1, "2026-01-05", "Inspector A", "PPE", "pass")
    svc.add_safety_check(p1, "2026-01-05", "Inspector A", "Crane", "na")
    svc.add_safety_check(p2, "2026-01-09", "Inspector B", "Trench",
                         "fail", "2026-01-20")

    svc.add_daily_log(p1, "2026-01-12", 6, "dry", "framing", "")
    svc.add_daily_log(p1, "2026-01-13", 5, "rain", "framing", "rain")
    ids = {"c1": c1, "c2": c2, "p1": p1, "p2": p2, "p3": p3, "p4": p4,
           "t1": t1, "inv1": inv1}
    return store, ids


@pytest.fixture()
def fixture():
    store, ids = make_store()
    yield store, ids
    store.close()


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

def test_dashboard_counts(fixture):
    store, ids = fixture
    dash = reports.dashboard(store, TODAY)
    assert dash["today"] == TODAY
    assert dash["clients"] == 2
    assert dash["projects"] == 4
    assert dash["projects_by_status"] == {
        "active": 1, "cancelled": 1, "completed": 1, "planned": 1}
    assert dash["active_projects"] == 2
    assert dash["active_project_ids"] == [ids["p1"], ids["p2"]]


def test_dashboard_tasks_and_safety(fixture):
    store, _ = fixture
    dash = reports.dashboard(store, TODAY)
    assert dash["overdue_tasks"] == 1
    assert dash["milestones_due_14d"] == 2
    assert dash["open_safety_fails"] == 2


def test_dashboard_money(fixture):
    store, _ = fixture
    dash = reports.dashboard(store, TODAY)
    assert dash["overdue_invoices"] == 1
    assert dash["outstanding_cents"] == 5_000_000
    assert dash["total_contract_cents"] == 17_300_000
    assert dash["total_expenses_cents"] == 4_100_000


def test_dashboard_at_risk(fixture):
    store, ids = fixture
    dash = reports.dashboard(store, TODAY)
    risk = {row["project_id"]: row for row in dash["projects_at_risk"]}
    assert set(risk) == {ids["p1"], ids["p2"]}
    assert risk[ids["p1"]]["reasons"] == [
        "overdue_tasks", "open_safety_fails", "overdue_invoices"]
    assert risk[ids["p1"]]["revised_contract_cents"] == 10_300_000
    assert risk[ids["p1"]]["expenses_cents"] == 4_100_000
    assert risk[ids["p1"]]["committed_subcontracts_cents"] == 1_000_000
    assert risk[ids["p2"]]["reasons"] == [
        "open_safety_fails", "past_end_date"]


def test_dashboard_over_contract_spend_reason(fixture):
    store, ids = fixture
    svc = ConstructionService(store)
    svc.add_expense(ids["p2"], "Materials", 5_000_001, "2026-01-14")
    dash = reports.dashboard(store, TODAY)
    risk = {row["project_id"]: row for row in dash["projects_at_risk"]}
    assert "over_contract_spend" in risk[ids["p2"]]["reasons"]


def test_dashboard_accepts_date_object(fixture):
    store, _ = fixture
    assert reports.dashboard(store, date(2026, 1, 15))["today"] == TODAY


def test_dashboard_empty_database():
    store = Store(":memory:")
    dash = reports.dashboard(store, TODAY)
    assert dash["projects"] == 0
    assert dash["projects_by_status"] == {}
    assert dash["active_projects"] == 0
    assert dash["outstanding_cents"] == 0
    assert dash["total_contract_cents"] == 0
    assert dash["total_expenses_cents"] == 0
    assert dash["projects_at_risk"] == []
    store.close()


@pytest.mark.parametrize("bad", ["15-01-2026", "2026-02-30", "",
                                 "yesterday", None, 20260115])
def test_dashboard_rejects_bad_today(fixture, bad):
    store, _ = fixture
    with pytest.raises(ValidationError):
        reports.dashboard(store, bad)


def test_dashboard_milestone_window_edges(fixture):
    store, _ = fixture
    # On 2026-01-16 the window is 01-16..01-30: all three milestones.
    assert reports.dashboard(store, "2026-01-16")[
        "milestones_due_14d"] == 3
    # On 2026-01-30 only the handover milestone is still ahead.
    assert reports.dashboard(store, "2026-01-30")[
        "milestones_due_14d"] == 1


# ---------------------------------------------------------------------------
# Project summary / budget
# ---------------------------------------------------------------------------

def test_project_summary_identity_and_counters(fixture):
    store, ids = fixture
    summary = reports.project_summary(store, ids["p1"])
    assert summary["name"] == "Maple Street build"
    assert summary["client_name"] == "Acme Homes"
    assert summary["status"] == "active"
    assert summary["manager"] == "Sam"
    assert summary["tasks_total"] == 7
    assert summary["tasks_open"] == 5
    assert summary["tasks_completed"] == 1
    assert summary["milestones_total"] == 3
    assert summary["milestones_open"] == 3
    assert summary["safety_checks"] == 4
    assert summary["open_safety_fails"] == 1
    assert summary["daily_logs"] == 2
    assert summary["material_shortages"] == 1


def test_project_summary_money_matches_service(fixture):
    store, ids = fixture
    summary = reports.project_summary(store, ids["p1"])
    balance = ConstructionService(store).project_balance(ids["p1"])
    for key, value in balance.items():
        assert summary[key] == value
    assert summary["contract_cents"] == 10_000_000
    assert summary["revised_contract_cents"] == 10_300_000
    assert summary["invoiced_cents"] == 6_000_000
    assert summary["paid_cents"] == 1_000_000
    assert summary["outstanding_cents"] == 5_000_000
    assert summary["expenses_cents"] == 4_100_000
    assert summary["budget_planned_cents"] == 5_000_000
    assert summary["committed_subcontracts_cents"] == 1_000_000
    assert summary["remaining_to_invoice_cents"] == 4_300_000


@pytest.mark.parametrize("bad", [0, -1, "1", 1.5, True, None])
def test_project_summary_rejects_bad_id(fixture, bad):
    store, _ = fixture
    with pytest.raises(ValidationError):
        reports.project_summary(store, bad)


def test_project_summary_unknown_project(fixture):
    store, _ = fixture
    with pytest.raises(NotFoundError):
        reports.project_summary(store, 9999)


def test_budget_vs_actual_categories(fixture):
    store, ids = fixture
    result = reports.budget_vs_actual(store, ids["p1"])
    rows = {row["category"]: row for row in result["categories"]}
    assert [row["category"] for row in result["categories"]] == [
        "Labor", "Materials", "Permits"]
    assert rows["Materials"]["planned_cents"] == 3_000_000
    assert rows["Materials"]["actual_cents"] == 3_500_000
    assert rows["Materials"]["variance_cents"] == -500_000
    assert rows["Materials"]["over_budget"] is True
    assert rows["Labor"]["actual_cents"] == 500_000
    assert rows["Labor"]["variance_cents"] == 1_500_000
    assert rows["Labor"]["percent_spent"] == 25.0
    assert rows["Permits"]["planned_cents"] == 0
    assert rows["Permits"]["percent_spent"] is None
    assert rows["Permits"]["over_budget"] is True


def test_budget_vs_actual_total(fixture):
    store, ids = fixture
    total = reports.budget_vs_actual(store, ids["p1"])["total"]
    assert total["planned_cents"] == 5_000_000
    assert total["actual_cents"] == 4_100_000
    assert total["variance_cents"] == 900_000
    assert total["over_budget"] is False
    assert total["percent_spent"] == 82.0


def test_budget_vs_actual_empty_project(fixture):
    store, ids = fixture
    result = reports.budget_vs_actual(store, ids["p2"])
    assert result["categories"] == []
    assert result["total"]["planned_cents"] == 0
    assert result["total"]["percent_spent"] is None


def test_budget_vs_actual_unknown_project(fixture):
    store, _ = fixture
    with pytest.raises(NotFoundError):
        reports.budget_vs_actual(store, 4242)


def test_budget_expense_counts_under_line_category(fixture):
    store, ids = fixture
    svc = ConstructionService(store)
    line = svc.list_budget_lines(ids["p1"])[0]
    # Category text disagrees with the line; the line wins.
    svc.add_expense(ids["p1"], "Something else", 100, "2026-01-14",
                    budget_line_id=line["id"])
    rows = {row["category"]: row for row in
            reports.budget_vs_actual(store, ids["p1"])["categories"]}
    assert "Something else" not in rows
    assert rows[line["category"]]["actual_cents"] == \
        3_500_000 + 100 if line["category"] == "Materials" else 100


# ---------------------------------------------------------------------------
# Arrears / schedule / shortages / workload / cashflow
# ---------------------------------------------------------------------------

def test_arrears_rows(fixture):
    store, ids = fixture
    rows = reports.arrears(store, TODAY)
    assert len(rows) == 1
    row = rows[0]
    assert row["invoice_id"] == ids["inv1"]
    assert row["project_id"] == ids["p1"]
    assert row["client_name"] == "Acme Homes"
    assert row["amount_cents"] == 4_000_000
    assert row["paid_cents"] == 1_000_000
    assert row["balance_cents"] == 3_000_000
    assert row["due_date"] == "2025-12-31"
    assert row["days_overdue"] == 15


def test_arrears_due_today_is_not_overdue(fixture):
    store, _ = fixture
    assert reports.arrears(store, "2025-12-31") == []
    assert len(reports.arrears(store, "2026-01-01")) == 1


def test_arrears_sorting_worst_first(fixture):
    store, ids = fixture
    svc = ConstructionService(store)
    svc.add_invoice(ids["p2"], 100_000, "2025-10-01", "2025-11-01")
    svc.add_invoice(ids["p2"], 900_000, "2025-12-01", "2025-12-31")
    rows = reports.arrears(store, TODAY)
    assert [row["days_overdue"] for row in rows] == [75, 15, 15]
    # Tie on days: larger balance first.
    assert rows[1]["balance_cents"] == 3_000_000
    assert rows[2]["balance_cents"] == 900_000


def test_arrears_rejects_bad_today(fixture):
    store, _ = fixture
    with pytest.raises(ValidationError):
        reports.arrears(store, "soon")


def test_task_schedule_order_and_flags(fixture):
    store, ids = fixture
    rows = reports.task_schedule(store, ids["p1"], TODAY)
    assert [row["title"] for row in rows] == [
        "Site setup", "Foundations", "Frame up", "Roof on",
        "Handover", "Fit-out"]
    by_title = {row["title"]: row for row in rows}
    assert by_title["Foundations"]["overdue"] is True
    assert by_title["Site setup"]["overdue"] is False
    assert by_title["Fit-out"]["blocked"] is True
    assert by_title["Fit-out"]["depends_on_id"] == ids["t1"]
    assert by_title["Frame up"]["milestone"] is True
    assert by_title["Frame up"]["days_until_due"] == 5
    assert by_title["Foundations"]["days_until_due"] == -5


def test_task_schedule_all_projects(fixture):
    store, ids = fixture
    rows = reports.task_schedule(store, None, TODAY)
    assert len(rows) == 6
    assert all(row["project_name"] == "Maple Street build"
               for row in rows)


def test_task_schedule_unblocked_when_dependency_done(fixture):
    store, ids = fixture
    ConstructionService(store).set_task_progress(ids["t1"], 100)
    rows = reports.task_schedule(store, ids["p1"], TODAY)
    fit_out = [r for r in rows if r["title"] == "Fit-out"][0]
    assert fit_out["blocked"] is False
    assert reports.dashboard(store, TODAY)["overdue_tasks"] == 0


def test_task_schedule_unknown_project(fixture):
    store, _ = fixture
    with pytest.raises(NotFoundError):
        reports.task_schedule(store, 777, TODAY)


def test_material_shortages_rows(fixture):
    store, ids = fixture
    rows = reports.material_shortages(store)
    assert [row["name"] for row in rows] == ["Timber", "Cement"]
    timber, cement = rows
    assert timber["project_id"] == ids["p2"]
    assert timber["planned_qty"] == "8"
    assert timber["received_qty"] == "0"
    assert timber["shortfall_qty"] == "8"
    assert timber["shortfall_qty_milli"] == 8000
    assert timber["shortfall_value_cents"] == 48_000
    assert cement["planned_qty"] == "100"
    assert cement["received_qty"] == "60"
    assert cement["used_qty"] == "60"
    assert cement["on_hand_qty"] == "0"
    assert cement["shortfall_qty"] == "40"
    assert cement["shortfall_value_cents"] == 40_000


def test_material_shortages_decimal_quantities(fixture):
    store, ids = fixture
    svc = ConstructionService(store)
    mat = svc.add_material(ids["p1"], "Grout", "kg", "12.125", 333)["id"]
    svc.receive_material(mat, "2.125")
    row = [r for r in reports.material_shortages(store)
           if r["name"] == "Grout"][0]
    assert row["shortfall_qty"] == "10"
    assert row["shortfall_value_cents"] == 3330


def test_material_shortages_empty():
    store = Store(":memory:")
    assert reports.material_shortages(store) == []
    store.close()


def test_subcontractor_workload(fixture):
    store, _ = fixture
    rows = reports.subcontractor_workload(store)
    assert [row["name"] for row in rows] == [
        "Alpha Electrical", "Beta Plumbing", "Idle Trades"]
    alpha, beta, idle = rows
    assert alpha["subcontracts"] == 2
    assert alpha["active_subcontracts"] == 1
    assert alpha["completed_subcontracts"] == 1
    assert alpha["projects"] == 2
    assert alpha["committed_cents"] == 1_300_000
    assert beta["subcontracts"] == 2
    assert beta["cancelled_subcontracts"] == 1
    assert beta["committed_cents"] == 0  # draft is not a commitment
    assert idle["subcontracts"] == 0
    assert idle["committed_cents"] == 0


def test_monthly_cashflow(fixture):
    store, _ = fixture
    rows = reports.monthly_cashflow(store)
    assert rows == [
        {"month": "2025-11", "invoiced_cents": 500_000,
         "paid_cents": 500_000, "expenses_cents": 0, "net_cents": 500_000},
        {"month": "2025-12", "invoiced_cents": 4_000_000,
         "paid_cents": 1_000_000, "expenses_cents": 3_500_000,
         "net_cents": -2_500_000},
        {"month": "2026-01", "invoiced_cents": 2_000_000,
         "paid_cents": 0, "expenses_cents": 600_000,
         "net_cents": -600_000},
    ]


def test_monthly_cashflow_empty():
    store = Store(":memory:")
    assert reports.monthly_cashflow(store) == []
    store.close()


def test_reports_are_deterministic(fixture):
    store, ids = fixture
    assert reports.dashboard(store, TODAY) == \
        reports.dashboard(store, TODAY)
    assert reports.arrears(store, TODAY) == reports.arrears(store, TODAY)
    assert reports.task_schedule(store, None, TODAY) == \
        reports.task_schedule(store, None, TODAY)
    assert reports.material_shortages(store) == \
        reports.material_shortages(store)
    assert reports.subcontractor_workload(store) == \
        reports.subcontractor_workload(store)
    assert reports.monthly_cashflow(store) == \
        reports.monthly_cashflow(store)
    assert reports.project_summary(store, ids["p1"]) == \
        reports.project_summary(store, ids["p1"])


def test_reports_do_not_write(fixture):
    store, ids = fixture
    before = {table: store.conn.execute(
        f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in ("clients", "projects", "tasks", "invoices",
                      "expenses", "materials")}
    reports.dashboard(store, TODAY)
    reports.project_summary(store, ids["p1"])
    reports.budget_vs_actual(store, ids["p1"])
    reports.arrears(store, TODAY)
    reports.task_schedule(store, None, TODAY)
    reports.material_shortages(store)
    reports.subcontractor_workload(store)
    reports.monthly_cashflow(store)
    after = {table: store.conn.execute(
        f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in before}
    assert before == after


def test_demo_seed_reports_smoke():
    store = Store(":memory:")
    ConstructionService(store).seed_demo(TODAY)
    dash = reports.dashboard(store, TODAY)
    assert dash["projects"] == 4
    assert dash["clients"] == 3
    assert dash["total_contract_cents"] > 0
    assert reports.monthly_cashflow(store)
    store.close()


# ---------------------------------------------------------------------------
# Defensive schema handling (alternate column spellings)
# ---------------------------------------------------------------------------

class _FakeStore:
    """Minimal store double with alias-spelled columns."""

    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
            CREATE TABLE clients (id INTEGER, name TEXT);
            CREATE TABLE projects (id INTEGER, client_id INTEGER,
                name TEXT, contract_value_cents INTEGER, status TEXT,
                end_date TEXT);
            CREATE TABLE budget_lines (id INTEGER, project_id INTEGER,
                category TEXT, budget_cents INTEGER);
            CREATE TABLE tasks (id INTEGER, project_id INTEGER,
                title TEXT, due TEXT, assignee TEXT, is_milestone INTEGER,
                dependency_id INTEGER, status TEXT, progress INTEGER);
            CREATE TABLE subcontractors (id INTEGER, name TEXT,
                trade TEXT);
            CREATE TABLE subcontracts (id INTEGER, project_id INTEGER,
                subcontractor_id INTEGER, trade TEXT,
                amount_cents INTEGER, status TEXT);
            CREATE TABLE materials (id INTEGER, project_id INTEGER,
                name TEXT, unit TEXT, planned_quantity TEXT,
                qty_received TEXT, qty_used TEXT, cost_cents INTEGER,
                supplier TEXT);
            CREATE TABLE expenses (id INTEGER, project_id INTEGER,
                budget_line_id INTEGER, category TEXT,
                amount_cents INTEGER, date TEXT, voided INTEGER);
            CREATE TABLE change_orders (id INTEGER, project_id INTEGER,
                title TEXT, amount_cents INTEGER, status TEXT);
            CREATE TABLE invoices (id INTEGER, project_id INTEGER,
                invoice_number TEXT, total_cents INTEGER,
                issued_on TEXT, due TEXT, status TEXT);
            CREATE TABLE payments (id INTEGER, invoice_id INTEGER,
                amount_cents INTEGER, paid_on TEXT);
            CREATE TABLE safety_checks (id INTEGER, project_id INTEGER,
                date TEXT, inspector TEXT, item TEXT, outcome TEXT,
                resolved INTEGER, resolved_date TEXT);
            CREATE TABLE daily_logs (id INTEGER, project_id INTEGER,
                log_date TEXT);
        """)
        self.conn.executemany("INSERT INTO clients VALUES (?, ?)",
                              [(1, "Acme")])
        self.conn.executemany(
            "INSERT INTO projects VALUES (?, ?, ?, ?, ?, ?)",
            [(1, 1, "Build", 1_000_000, "active", "2026-06-01")])
        self.conn.executemany(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(1, 1, "Late task", "2026-01-01", "", 1, None,
              "pending", 10)])
        self.conn.executemany(
            "INSERT INTO invoices VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(1, 1, "INV-1", 200_000, "2025-12-01", "2025-12-31",
              "unpaid")])
        self.conn.executemany(
            "INSERT INTO materials VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(1, 1, "Sand", "t", "10.5", "2.5", "0", 1000, "")])
        self.conn.executemany(
            "INSERT INTO safety_checks VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(1, 1, "2026-01-02", "Insp", "Rails", "failed", 0, "")])
        self.conn.commit()


def test_reports_tolerate_alias_columns():
    store = _FakeStore()
    dash = reports.dashboard(store, TODAY)
    assert dash["active_projects"] == 1
    assert dash["overdue_tasks"] == 1
    assert dash["open_safety_fails"] == 1
    assert dash["overdue_invoices"] == 1
    assert dash["outstanding_cents"] == 200_000
    assert dash["total_contract_cents"] == 1_000_000
    arrears = reports.arrears(store, TODAY)
    assert arrears[0]["number"] == "INV-1"
    assert arrears[0]["days_overdue"] == 15
    shortages = reports.material_shortages(store)
    assert shortages[0]["shortfall_qty"] == "8"
    assert shortages[0]["shortfall_value_cents"] == 8000
    schedule = reports.task_schedule(store, 1, TODAY)
    assert schedule[0]["milestone"] is True
    assert schedule[0]["progress_percent"] == 10
    store.conn.close()


def test_reports_tolerate_missing_tables():
    store = _FakeStore()
    store.conn.execute("DROP TABLE daily_logs")
    store.conn.execute("DROP TABLE budget_lines")
    dash = reports.dashboard(store, TODAY)
    assert dash["projects"] == 1
    assert reports.budget_vs_actual(store, 1)["categories"] == []
    store.conn.close()
