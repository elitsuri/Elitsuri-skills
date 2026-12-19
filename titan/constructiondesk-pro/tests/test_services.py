"""Tests for constructiondesk.services.ConstructionService."""

import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from constructiondesk import ConstructionService, Store  # noqa: E402
from constructiondesk.errors import (  # noqa: E402
    ConflictError,
    NotFoundError,
    ValidationError,
)


@pytest.fixture()
def svc():
    store = Store(":memory:")
    yield ConstructionService(store)
    store.close()


@pytest.fixture()
def client(svc):
    return svc.add_client("Acme Developments", contact="Dana Whitfield",
                          email="Dana@Acme.example.com",
                          phone="+1-555-010-1001",
                          address="12 Harbor Way")


@pytest.fixture()
def project(svc, client):
    return svc.add_project(client["id"], "Kitchen remodel",
                           site_address="12 Harbor Way, Unit 4B",
                           contract_cents=1_000_000,
                           start_date="2026-01-05", end_date="2026-03-01",
                           manager="Sam Reyes")


# -- clients ----------------------------------------------------------------

def test_add_and_get_client(svc, client):
    assert client["id"] >= 1
    assert client["email"] == "dana@acme.example.com"  # casefolded
    assert svc.get_client(client["id"]) == client


def test_add_client_minimal(svc):
    created = svc.add_client("  Solo Client ")
    assert created["name"] == "Solo Client"
    assert created["contact"] == created["email"] == ""
    assert created["phone"] == created["address"] == ""


@pytest.mark.parametrize("kwargs", [
    {"name": ""}, {"name": "   "}, {"name": None}, {"name": 42},
    {"name": "x" * 161},
    {"name": "Ok", "email": "not-an-email"},
    {"name": "Ok", "email": "a@b"},
    {"name": "Ok", "email": "a b@example.com"},
    {"name": "Ok", "phone": "call me"},
    {"name": "Ok", "address": "line1\nline2"},
])
def test_add_client_validation(svc, kwargs):
    with pytest.raises(ValidationError):
        svc.add_client(**kwargs)
    assert svc.list_clients() == []


def test_get_client_not_found_and_bad_id(svc):
    with pytest.raises(NotFoundError):
        svc.get_client(999)
    for bad in (0, -1, "1", True, None):
        with pytest.raises(ValidationError):
            svc.get_client(bad)


def test_list_clients_order_and_search(svc):
    svc.add_client("Zeta Homes", email="hi@zeta.example.com")
    svc.add_client("alpha Builders", phone="+1-555-010-9999")
    svc.add_client("Midtown Group", contact="Zeta Person")
    assert [c["name"] for c in svc.list_clients()] == [
        "alpha Builders", "Midtown Group", "Zeta Homes"]
    assert [c["name"] for c in svc.list_clients(search="zeta")] == [
        "Midtown Group", "Zeta Homes"]
    assert [c["name"] for c in svc.list_clients(search="555-010")] == [
        "alpha Builders"]
    assert svc.list_clients(search="no match") == []


def test_list_clients_search_escapes_like_wildcards(svc):
    svc.add_client("100% Builders")
    svc.add_client("Other Co")
    assert [c["name"] for c in svc.list_clients(search="%")] == [
        "100% Builders"]
    assert svc.list_clients(search="_") == []


# -- projects -----------------------------------------------------------------

def test_add_project_defaults(svc, client):
    created = svc.add_project(client["id"], "Bare project",
                              contract_cents=0)
    assert created["status"] == "planned"
    assert created["contract_cents"] == 0
    assert created["start_date"] == created["end_date"] == ""
    assert svc.get_project(created["id"]) == created


def test_add_project_unknown_client(svc):
    with pytest.raises(NotFoundError):
        svc.add_project(999, "Ghost", contract_cents=100)


@pytest.mark.parametrize("kwargs", [
    {"name": "", "contract_cents": 100},
    {"name": "Ok", "contract_cents": -1},
    {"name": "Ok", "contract_cents": 10**12 + 1},
    {"name": "Ok", "contract_cents": 100.0},
    {"name": "Ok", "contract_cents": True},
    {"name": "Ok", "contract_cents": 100, "start_date": "2026-02-01",
     "end_date": "2026-01-01"},
    {"name": "Ok", "contract_cents": 100, "start_date": "not-a-date"},
    {"name": "Ok", "contract_cents": 100, "end_date": "1999-01-01"},
])
def test_add_project_validation(svc, client, kwargs):
    with pytest.raises(ValidationError):
        svc.add_project(client["id"], **kwargs)


def test_add_project_same_day_start_end_ok(svc, client):
    created = svc.add_project(client["id"], "One day", contract_cents=5,
                              start_date="2026-05-01",
                              end_date="2026-05-01")
    assert created["start_date"] == created["end_date"] == "2026-05-01"


@pytest.mark.parametrize("path", [
    ["active"], ["on_hold"], ["cancelled"],
    ["active", "on_hold", "active", "completed"],
    ["active", "cancelled"], ["on_hold", "active"],
    ["on_hold", "cancelled"], ["active", "on_hold", "cancelled"],
])
def test_project_legal_transitions(svc, project, path):
    current = project
    for status in path:
        current = svc.set_project_status(project["id"], status)
        assert current["status"] == status


@pytest.mark.parametrize("path,bad", [
    ([], "completed"), ([], "planned"),
    (["active"], "planned"), (["active"], "active"),
    (["on_hold"], "completed"), (["on_hold"], "on_hold"),
    (["active", "completed"], "active"),
    (["active", "completed"], "cancelled"),
    (["cancelled"], "active"), (["cancelled"], "cancelled"),
])
def test_project_illegal_transitions(svc, project, path, bad):
    for status in path:
        svc.set_project_status(project["id"], status)
    with pytest.raises(ConflictError):
        svc.set_project_status(project["id"], bad)


def test_project_status_normalization_and_validation(svc, project):
    assert svc.set_project_status(project["id"], " Active ")["status"] \
        == "active"
    assert svc.set_project_status(project["id"], "on-hold")["status"] \
        == "on_hold"
    with pytest.raises(ValidationError):
        svc.set_project_status(project["id"], "paused")
    with pytest.raises(NotFoundError):
        svc.set_project_status(999, "active")


def test_list_projects_filters(svc, client, project):
    other_client = svc.add_client("Other Client")
    second = svc.add_project(client["id"], "Second", contract_cents=1)
    svc.add_project(other_client["id"], "Third", contract_cents=1)
    svc.set_project_status(second["id"], "active")
    assert len(svc.list_projects()) == 3
    assert [p["id"] for p in svc.list_projects(status="active")] == [
        second["id"]]
    assert len(svc.list_projects(client_id=client["id"])) == 2
    assert svc.list_projects(client_id=999) == []
    with pytest.raises(ValidationError):
        svc.list_projects(status="bogus")
    with pytest.raises(ValidationError):
        svc.list_projects(client_id="x")


# -- budget lines ---------------------------------------------------------------

def test_budget_lines(svc, project):
    line = svc.add_budget_line(project["id"], "Cabinetry", 250_000,
                               notes="Shaker style")
    assert line["planned_cents"] == 250_000
    svc.add_budget_line(project["id"], "Labor", 0)
    lines = svc.list_budget_lines(project["id"])
    assert [entry["category"] for entry in lines] == ["Cabinetry", "Labor"]
    assert svc.list_budget_lines(999) == []
    with pytest.raises(NotFoundError):
        svc.add_budget_line(999, "X", 1)
    with pytest.raises(ValidationError):
        svc.add_budget_line(project["id"], "", 1)
    with pytest.raises(ValidationError):
        svc.add_budget_line(project["id"], "X", -1)


# -- tasks ----------------------------------------------------------------------

def test_add_task_defaults_and_milestone(svc, project):
    task = svc.add_task(project["id"], "Demolition", due_date="2026-01-10",
                        assignee="Crew A")
    assert task["status"] == "pending"
    assert task["progress_percent"] == 0
    assert task["milestone"] is False
    assert task["depends_on_id"] is None
    milestone = svc.add_task(project["id"], "Inspection", milestone=True)
    assert milestone["milestone"] is True
    assert svc.get_task(task["id"]) == task


def test_add_task_validation(svc, client, project):
    other = svc.add_project(client["id"], "Other", contract_cents=1)
    foreign = svc.add_task(other["id"], "Foreign task")
    with pytest.raises(ValidationError):
        svc.add_task(project["id"], "")
    with pytest.raises(ValidationError):
        svc.add_task(project["id"], "X", due_date="2026-13-01")
    with pytest.raises(ValidationError):
        svc.add_task(project["id"], "X", milestone="yes")
    with pytest.raises(NotFoundError):
        svc.add_task(999, "X")
    with pytest.raises(NotFoundError):
        svc.add_task(project["id"], "X", depends_on_id=999)
    with pytest.raises(ValidationError):
        svc.add_task(project["id"], "X", depends_on_id=foreign["id"])


def test_task_progress_flow(svc, project):
    task = svc.add_task(project["id"], "Framing")
    updated = svc.set_task_progress(task["id"], 40)
    assert (updated["status"], updated["progress_percent"]) == \
        ("in_progress", 40)
    updated = svc.set_task_progress(task["id"], 100)
    assert (updated["status"], updated["progress_percent"]) == ("done", 100)
    # Reopening a done task below 100 puts it back in progress.
    updated = svc.set_task_progress(task["id"], 80)
    assert (updated["status"], updated["progress_percent"]) == \
        ("in_progress", 80)
    # Explicit done forces progress to 100.
    updated = svc.set_task_progress(task["id"], 10, status="done")
    assert (updated["status"], updated["progress_percent"]) == ("done", 100)
    # Dropping to zero without a status reopens as pending.
    updated = svc.set_task_progress(task["id"], 0)
    assert (updated["status"], updated["progress_percent"]) == ("pending", 0)


def test_task_explicit_statuses(svc, project):
    task = svc.add_task(project["id"], "Waiting on permits")
    blocked = svc.set_task_progress(task["id"], 0, status="blocked")
    assert blocked["status"] == "blocked"
    resumed = svc.set_task_progress(task["id"], 25, status="in-progress")
    assert resumed["status"] == "in_progress"
    cancelled = svc.set_task_progress(task["id"], 25, status="cancelled")
    assert cancelled["status"] == "cancelled"
    assert cancelled["progress_percent"] == 25  # preserved
    with pytest.raises(ConflictError):
        svc.set_task_progress(task["id"], 50)


@pytest.mark.parametrize("progress,status", [
    (-1, None), (101, None), (50.0, None), (True, None),
    (100, "blocked"), (100, "cancelled"), (50, "bogus"),
])
def test_task_progress_validation(svc, project, progress, status):
    task = svc.add_task(project["id"], "T")
    with pytest.raises(ValidationError):
        svc.set_task_progress(task["id"], progress, status=status)


def test_task_dependency_blocks_start_and_completion(svc, project):
    first = svc.add_task(project["id"], "Foundation")
    second = svc.add_task(project["id"], "Framing",
                          depends_on_id=first["id"])
    with pytest.raises(ConflictError):
        svc.set_task_progress(second["id"], 10)
    with pytest.raises(ConflictError):
        svc.set_task_progress(second["id"], 100)
    with pytest.raises(ConflictError):
        svc.set_task_progress(second["id"], 0, status="in_progress")
    # Marking blocked/pending is allowed while waiting.
    assert svc.set_task_progress(second["id"], 0,
                                 status="blocked")["status"] == "blocked"
    svc.set_task_progress(first["id"], 100)
    assert svc.set_task_progress(second["id"], 10)["status"] == \
        "in_progress"


def test_task_dependency_chain_and_cancelled_dependency(svc, project):
    first = svc.add_task(project["id"], "A")
    second = svc.add_task(project["id"], "B", depends_on_id=first["id"])
    third = svc.add_task(project["id"], "C", depends_on_id=second["id"])
    svc.set_task_progress(first["id"], 0, status="cancelled")
    with pytest.raises(ConflictError):
        svc.set_task_progress(second["id"], 5)
    with pytest.raises(ConflictError):
        svc.set_task_progress(third["id"], 5)


def test_list_tasks_filters_and_order(svc, project):
    late = svc.add_task(project["id"], "Late", due_date="2026-02-01")
    early = svc.add_task(project["id"], "Early", due_date="2026-01-01")
    undated = svc.add_task(project["id"], "Undated")
    svc.set_task_progress(early["id"], 100)
    assert [t["id"] for t in svc.list_tasks(project["id"])] == [
        early["id"], late["id"], undated["id"]]
    assert [t["id"] for t in svc.list_tasks(status="done")] == [early["id"]]
    assert len(svc.list_tasks()) == 3
    with pytest.raises(ValidationError):
        svc.list_tasks(status="bogus")


# -- subcontractors / subcontracts ----------------------------------------------

def test_subcontractors(svc):
    sub = svc.add_subcontractor("Bright Spark Electric",
                                trade="Electrical", contact="Marta Ruiz",
                                email="Office@BrightSpark.example.com",
                                phone="+1-555-010-2001")
    assert sub["email"] == "office@brightspark.example.com"
    svc.add_subcontractor("Aardvark Plumbing")
    assert [s["name"] for s in svc.list_subcontractors()] == [
        "Aardvark Plumbing", "Bright Spark Electric"]
    assert svc.get_subcontractor(sub["id"]) == sub
    with pytest.raises(ValidationError):
        svc.add_subcontractor("")
    with pytest.raises(ValidationError):
        svc.add_subcontractor("X", email="bad")
    with pytest.raises(NotFoundError):
        svc.get_subcontractor(999)


def test_subcontract_lifecycle(svc, project):
    sub = svc.add_subcontractor("FlowRight Plumbing", trade="Plumbing")
    contract = svc.add_subcontract(project["id"], sub["id"], "Plumbing",
                                   598_000, start_date="2026-01-10",
                                   end_date="2026-02-10")
    assert contract["status"] == "draft"
    with pytest.raises(ConflictError):
        svc.set_subcontract_status(contract["id"], "completed")
    assert svc.set_subcontract_status(contract["id"], "active")["status"] \
        == "active"
    with pytest.raises(ConflictError):
        svc.set_subcontract_status(contract["id"], "draft")
    assert svc.set_subcontract_status(contract["id"],
                                      "completed")["status"] == "completed"
    with pytest.raises(ConflictError):
        svc.set_subcontract_status(contract["id"], "cancelled")
    assert [c["id"] for c in svc.list_subcontracts(project["id"])] == [
        contract["id"]]
    assert len(svc.list_subcontracts()) == 1


def test_subcontract_validation(svc, project):
    sub = svc.add_subcontractor("Sub Co")
    with pytest.raises(NotFoundError):
        svc.add_subcontract(999, sub["id"], "Trade", 1)
    with pytest.raises(NotFoundError):
        svc.add_subcontract(project["id"], 999, "Trade", 1)
    with pytest.raises(ValidationError):
        svc.add_subcontract(project["id"], sub["id"], "", 1)
    with pytest.raises(ValidationError):
        svc.add_subcontract(project["id"], sub["id"], "Trade", -1)
    with pytest.raises(ValidationError):
        svc.add_subcontract(project["id"], sub["id"], "Trade", 1,
                            start_date="2026-02-01", end_date="2026-01-01")
    draft = svc.add_subcontract(project["id"], sub["id"], "Trade", 0)
    assert svc.set_subcontract_status(draft["id"], "cancelled")["status"] \
        == "cancelled"
    with pytest.raises(ValidationError):
        svc.set_subcontract_status(draft["id"], "paused")


# -- materials --------------------------------------------------------------------

def test_material_add_computed_fields(svc, project):
    material = svc.add_material(project["id"], "Floor tile", "sqm",
                                "42.5", 6_800, supplier="Tile Depot")
    assert material["planned_qty_milli"] == 42_500
    assert material["received_qty_milli"] == 0
    assert material["used_qty_milli"] == 0
    assert material["on_hand_milli"] == 0
    assert material["shortage_milli"] == 42_500
    assert material["planned_cost_cents"] == 289_000
    assert material["planned_qty"] == "42.5"
    assert material["shortage"] == "42.5"
    assert svc.get_material(material["id"]) == material


def test_material_planned_cost_rounds_half_up(svc, project):
    # 1.5 units at 333 cents = 499.5 cents -> 500.
    material = svc.add_material(project["id"], "Screws", "box", "1.5", 333)
    assert material["planned_cost_cents"] == 500
    # 1.499 units at 333 = 499.167 -> 499.
    other = svc.add_material(project["id"], "Nails", "box", "1.499", 333)
    assert other["planned_cost_cents"] == 499


def test_material_receive_and_use(svc, project):
    material = svc.add_material(project["id"], "Concrete", "m3", "18.5",
                                16_900)
    received = svc.receive_material(material["id"], "10.25")
    assert received["received_qty_milli"] == 10_250
    assert received["on_hand_milli"] == 10_250
    assert received["shortage_milli"] == 8_250
    used = svc.use_material(material["id"], Decimal("4.5"))
    assert used["used_qty_milli"] == 4_500
    assert used["on_hand"] == "5.75"
    # Over-receiving beyond plan is allowed (extra stock on site).
    topped = svc.receive_material(material["id"], 20)
    assert topped["shortage_milli"] == 0
    assert topped["received_qty"] == "30.25"


def test_material_use_more_than_on_hand_conflicts(svc, project):
    material = svc.add_material(project["id"], "Timber", "m", "10", 500)
    with pytest.raises(ConflictError):
        svc.use_material(material["id"], "1")
    svc.receive_material(material["id"], "6")
    svc.use_material(material["id"], "6")
    with pytest.raises(ConflictError):
        svc.use_material(material["id"], "0.001")
    assert svc.get_material(material["id"])["on_hand_milli"] == 0


@pytest.mark.parametrize("qty", ["0", "-1", "1.2345", "abc", 1.5, True,
                                 None])
def test_material_quantity_validation(svc, project, qty):
    with pytest.raises(ValidationError):
        svc.add_material(project["id"], "X", "pcs", qty, 100)
    material = svc.add_material(project["id"], "Y", "pcs", "5", 100)
    with pytest.raises(ValidationError):
        svc.receive_material(material["id"], qty)
    with pytest.raises(ValidationError):
        svc.use_material(material["id"], qty)


def test_material_validation_and_not_found(svc, project):
    with pytest.raises(NotFoundError):
        svc.add_material(999, "X", "pcs", "1", 100)
    with pytest.raises(ValidationError):
        svc.add_material(project["id"], "", "pcs", "1", 100)
    with pytest.raises(ValidationError):
        svc.add_material(project["id"], "X", "", "1", 100)
    with pytest.raises(ValidationError):
        svc.add_material(project["id"], "X", "pcs", "1", -1)
    with pytest.raises(NotFoundError):
        svc.receive_material(999, "1")
    with pytest.raises(NotFoundError):
        svc.use_material(999, "1")
    with pytest.raises(NotFoundError):
        svc.get_material(999)


def test_list_materials_low_only(svc, project):
    short = svc.add_material(project["id"], "Short item", "pcs", "10", 100)
    svc.receive_material(short["id"], "4")
    full = svc.add_material(project["id"], "Full item", "pcs", "10", 100)
    svc.receive_material(full["id"], "10")
    svc.use_material(full["id"], "10")  # fully used but not "short"
    assert [m["name"] for m in svc.list_materials(project["id"])] == [
        "Full item", "Short item"]
    assert [m["name"] for m in
            svc.list_materials(project["id"], low_only=True)] == [
        "Short item"]
    assert len(svc.list_materials(low_only=True)) == 1


# -- expenses ---------------------------------------------------------------------

def test_expense_flow_and_void(svc, project):
    line = svc.add_budget_line(project["id"], "Cabinetry", 250_000)
    expense = svc.add_expense(project["id"], "Cabinetry", 120_000,
                              "2026-01-20", vendor="Cabinet Works",
                              budget_line_id=line["id"], notes="Deposit")
    assert expense["voided"] is False
    assert expense["budget_line_id"] == line["id"]
    voided = svc.void_expense(expense["id"], "Duplicate entry")
    assert voided["voided"] is True
    assert voided["void_reason"] == "Duplicate entry"
    with pytest.raises(ConflictError):
        svc.void_expense(expense["id"], "Again")
    assert [e["id"] for e in svc.list_expenses(project["id"])] == [
        expense["id"]]
    assert svc.project_balance(project["id"])["expenses_cents"] == 0


def test_expense_validation(svc, client, project):
    other = svc.add_project(client["id"], "Other", contract_cents=1)
    foreign_line = svc.add_budget_line(other["id"], "X", 1)
    with pytest.raises(NotFoundError):
        svc.add_expense(999, "X", 1, "2026-01-01")
    with pytest.raises(NotFoundError):
        svc.add_expense(project["id"], "X", 1, "2026-01-01",
                        budget_line_id=999)
    with pytest.raises(ValidationError):
        svc.add_expense(project["id"], "X", 1, "2026-01-01",
                        budget_line_id=foreign_line["id"])
    for kwargs in ({"category": "", "amount_cents": 1},
                   {"category": "X", "amount_cents": 0},
                   {"category": "X", "amount_cents": -5},
                   {"category": "X", "amount_cents": 1,
                    "expense_date": ""},
                   {"category": "X", "amount_cents": 1,
                    "expense_date": "2026-02-30"}):
        kwargs.setdefault("expense_date", "2026-01-01")
        with pytest.raises(ValidationError):
            svc.add_expense(project["id"], **kwargs)
    expense = svc.add_expense(project["id"], "X", 1, "2026-01-01")
    with pytest.raises(ValidationError):
        svc.void_expense(expense["id"], "  ")
    with pytest.raises(NotFoundError):
        svc.void_expense(999, "reason")


def test_list_expenses_order(svc, project):
    svc.add_expense(project["id"], "B", 1, "2026-02-01")
    svc.add_expense(project["id"], "A", 1, "2026-01-01")
    assert [e["category"] for e in svc.list_expenses()] == ["A", "B"]


# -- change orders ------------------------------------------------------------------

def _approve(svc, order):
    svc.set_change_order_status(order["id"], "submitted")
    return svc.set_change_order_status(order["id"], "approved")


def test_change_order_lifecycle_and_revised_contract(svc, project):
    assert svc.revised_contract_cents(project["id"]) == 1_000_000
    order = svc.add_change_order(project["id"], "Extra lighting", 145_000)
    assert order["status"] == "draft"
    # Draft/submitted orders do not count yet.
    svc.set_change_order_status(order["id"], "submitted")
    assert svc.revised_contract_cents(project["id"]) == 1_000_000
    approved = svc.set_change_order_status(order["id"], "approved")
    assert approved["status"] == "approved"
    assert svc.revised_contract_cents(project["id"]) == 1_145_000
    # Cannot approve twice, or move an approved order anywhere.
    for status in ("approved", "submitted", "rejected"):
        with pytest.raises(ConflictError):
            svc.set_change_order_status(order["id"], status)


def test_change_order_rejection_paths(svc, project):
    draft = svc.add_change_order(project["id"], "Nope", 1_000)
    assert svc.set_change_order_status(draft["id"], "rejected")["status"] \
        == "rejected"
    with pytest.raises(ConflictError):
        svc.set_change_order_status(draft["id"], "submitted")
    submitted = svc.add_change_order(project["id"], "Maybe", 1_000)
    svc.set_change_order_status(submitted["id"], "submitted")
    assert svc.set_change_order_status(submitted["id"],
                                       "rejected")["status"] == "rejected"
    assert svc.revised_contract_cents(project["id"]) == 1_000_000


def test_change_order_illegal_direct_approval(svc, project):
    order = svc.add_change_order(project["id"], "Skip review", 1_000)
    with pytest.raises(ConflictError):
        svc.set_change_order_status(order["id"], "approved")
    with pytest.raises(ValidationError):
        svc.set_change_order_status(order["id"], "pending")


def test_change_order_negative_amounts(svc, project):
    order = svc.add_change_order(project["id"], "Remove skylight", -80_000)
    _approve(svc, order)
    assert svc.revised_contract_cents(project["id"]) == 920_000
    with pytest.raises(ValidationError):
        svc.add_change_order(project["id"], "Zero", 0)
    with pytest.raises(ValidationError):
        svc.add_change_order(project["id"], "", 100)
    with pytest.raises(NotFoundError):
        svc.add_change_order(999, "X", 100)


def test_change_order_approval_cannot_go_negative(svc, project):
    order = svc.add_change_order(project["id"], "Cancel everything",
                                 -1_000_001)
    svc.set_change_order_status(order["id"], "submitted")
    with pytest.raises(ConflictError):
        svc.set_change_order_status(order["id"], "approved")
    # Exactly to zero is allowed when nothing is invoiced.
    exact = svc.add_change_order(project["id"], "Full credit", -1_000_000)
    _approve(svc, exact)
    assert svc.revised_contract_cents(project["id"]) == 0


def test_change_order_approval_below_invoiced_conflicts(svc, project):
    svc.add_invoice(project["id"], 900_000, "2026-01-10", "2026-02-10")
    order = svc.add_change_order(project["id"], "Big cut", -200_000)
    svc.set_change_order_status(order["id"], "submitted")
    with pytest.raises(ConflictError):
        svc.set_change_order_status(order["id"], "approved")


def test_change_order_approval_on_cancelled_project(svc, project):
    order = svc.add_change_order(project["id"], "Extra", 1_000)
    svc.set_change_order_status(order["id"], "submitted")
    svc.set_project_status(project["id"], "cancelled")
    with pytest.raises(ConflictError):
        svc.set_change_order_status(order["id"], "approved")


def test_list_change_orders_filters(svc, project):
    first = svc.add_change_order(project["id"], "A", 1_000)
    second = svc.add_change_order(project["id"], "B", 2_000)
    _approve(svc, second)
    assert [o["id"] for o in svc.list_change_orders(project["id"])] == [
        first["id"], second["id"]]
    assert [o["id"] for o in
            svc.list_change_orders(status="approved")] == [second["id"]]
    with pytest.raises(ValidationError):
        svc.list_change_orders(status="bogus")
    with pytest.raises(NotFoundError):
        svc.revised_contract_cents(999)


# -- invoices and payments ------------------------------------------------------------

def test_invoice_numbering_and_fields(svc, project):
    first = svc.add_invoice(project["id"], 300_000, "2026-01-10",
                            "2026-02-10", description="Deposit")
    second = svc.add_invoice(project["id"], 300_000, "2026-02-10",
                             "2026-03-10")
    assert first["number"] == "INV-0001"
    assert second["number"] == "INV-0002"
    assert first["status"] == "unpaid"
    assert first["paid_cents"] == 0
    assert first["balance_cents"] == 300_000
    assert svc.get_invoice(first["id"]) == first


def test_invoice_cannot_exceed_revised_contract(svc, project):
    svc.add_invoice(project["id"], 1_000_000, "2026-01-10", "2026-02-10")
    with pytest.raises(ConflictError):
        svc.add_invoice(project["id"], 1, "2026-01-11", "2026-02-11")
    # An approved change order raises the ceiling.
    order = svc.add_change_order(project["id"], "Extra", 50_000)
    _approve(svc, order)
    extra = svc.add_invoice(project["id"], 50_000, "2026-01-12",
                            "2026-02-12")
    assert extra["number"] == "INV-0002"


def test_invoice_cancelled_project_and_validation(svc, project):
    svc.set_project_status(project["id"], "cancelled")
    with pytest.raises(ConflictError):
        svc.add_invoice(project["id"], 1, "2026-01-10", "2026-02-10")


@pytest.mark.parametrize("kwargs", [
    {"amount_cents": 0}, {"amount_cents": -1}, {"amount_cents": 1.5},
    {"amount_cents": 100, "issue_date": ""},
    {"amount_cents": 100, "due_date": "2025-12-31"},
    {"amount_cents": 100, "issue_date": "2026-02-30"},
])
def test_invoice_validation(svc, project, kwargs):
    kwargs.setdefault("issue_date", "2026-01-10")
    kwargs.setdefault("due_date", "2026-02-10")
    with pytest.raises(ValidationError):
        svc.add_invoice(project["id"], **kwargs)
    with pytest.raises(NotFoundError):
        svc.add_invoice(999, 100, "2026-01-10", "2026-02-10")


def test_invoice_void_rules(svc, project):
    invoice = svc.add_invoice(project["id"], 400_000, "2026-01-10",
                              "2026-02-10")
    with pytest.raises(ValidationError):
        svc.void_invoice(invoice["id"], "")
    voided = svc.void_invoice(invoice["id"], "Issued in error")
    assert voided["status"] == "void"
    assert voided["balance_cents"] == 0
    with pytest.raises(ConflictError):
        svc.void_invoice(invoice["id"], "Again")
    with pytest.raises(ConflictError):
        svc.record_payment(invoice["id"], 1, "2026-01-15")
    # Voiding frees the invoicing ceiling again.
    replacement = svc.add_invoice(project["id"], 1_000_000, "2026-01-12",
                                  "2026-02-12")
    assert replacement["number"] == "INV-0002"


def test_invoice_with_payments_cannot_be_voided(svc, project):
    invoice = svc.add_invoice(project["id"], 100_000, "2026-01-10",
                              "2026-02-10")
    svc.record_payment(invoice["id"], 1, "2026-01-15")
    with pytest.raises(ConflictError):
        svc.void_invoice(invoice["id"], "Too late")


def test_payment_flow_and_statuses(svc, project):
    invoice = svc.add_invoice(project["id"], 300_000, "2026-01-10",
                              "2026-02-10")
    first = svc.record_payment(invoice["id"], 100_000, "2026-01-20",
                               method="bank transfer")
    assert first["invoice_status"] == "partially_paid"
    assert first["paid_cents"] == 100_000
    assert first["balance_cents"] == 200_000
    assert first["project_id"] == project["id"]
    assert svc.get_invoice(invoice["id"])["status"] == "partially_paid"
    second = svc.record_payment(invoice["id"], 200_000, "2026-02-01")
    assert second["invoice_status"] == "paid"
    assert second["balance_cents"] == 0
    assert svc.invoice_balance(invoice["id"]) == {
        "invoice_id": invoice["id"], "project_id": project["id"],
        "number": "INV-0001", "status": "paid",
        "amount_cents": 300_000, "paid_cents": 300_000,
        "balance_cents": 0, "outstanding_cents": 0}


def test_payment_overpay_and_validation(svc, project):
    invoice = svc.add_invoice(project["id"], 100_000, "2026-01-10",
                              "2026-02-10")
    with pytest.raises(ConflictError):
        svc.record_payment(invoice["id"], 100_001, "2026-01-20")
    svc.record_payment(invoice["id"], 60_000, "2026-01-20")
    with pytest.raises(ConflictError):
        svc.record_payment(invoice["id"], 40_001, "2026-01-21")
    for amount, when in [(0, "2026-01-20"), (-1, "2026-01-20"),
                         (1, ""), (1, "not-a-date")]:
        with pytest.raises(ValidationError):
            svc.record_payment(invoice["id"], amount, when)
    with pytest.raises(NotFoundError):
        svc.record_payment(999, 1, "2026-01-20")
    with pytest.raises(NotFoundError):
        svc.invoice_balance(999)
    with pytest.raises(NotFoundError):
        svc.get_invoice(999)


def test_list_invoices_and_payments_filters(svc, client, project):
    other = svc.add_project(client["id"], "Other", contract_cents=500_000)
    unpaid = svc.add_invoice(project["id"], 100_000, "2026-01-10",
                             "2026-02-10")
    partial = svc.add_invoice(project["id"], 100_000, "2026-01-11",
                              "2026-02-11")
    svc.record_payment(partial["id"], 10_000, "2026-01-20")
    paid = svc.add_invoice(other["id"], 100_000, "2026-01-12", "2026-02-12")
    svc.record_payment(paid["id"], 100_000, "2026-01-21")
    void = svc.add_invoice(other["id"], 50_000, "2026-01-13", "2026-02-13")
    svc.void_invoice(void["id"], "Mistake")

    assert len(svc.list_invoices()) == 4
    assert [i["id"] for i in svc.list_invoices(project["id"])] == [
        unpaid["id"], partial["id"]]
    assert [i["id"] for i in svc.list_invoices(status="unpaid")] == [
        unpaid["id"]]
    assert [i["id"] for i in svc.list_invoices(status="partially_paid")] \
        == [partial["id"]]
    assert {i["id"] for i in svc.list_invoices(status="open")} == {
        unpaid["id"], partial["id"]}
    assert [i["id"] for i in svc.list_invoices(status="voided")] == [
        void["id"]]
    with pytest.raises(ValidationError):
        svc.list_invoices(status="bogus")

    assert len(svc.list_payments()) == 2
    assert [p["invoice_id"] for p in
            svc.list_payments(invoice_id=partial["id"])] == [partial["id"]]
    assert [p["invoice_id"] for p in
            svc.list_payments(project_id=other["id"])] == [paid["id"]]
    assert svc.list_payments(invoice_id=999) == []


def test_project_balance_full_picture(svc, project):
    svc.add_budget_line(project["id"], "Cabinetry", 250_000)
    svc.add_budget_line(project["id"], "Labor", 150_000)
    sub = svc.add_subcontractor("Sub Co")
    active = svc.add_subcontract(project["id"], sub["id"], "Electrical",
                                 80_000)
    svc.set_subcontract_status(active["id"], "active")
    done = svc.add_subcontract(project["id"], sub["id"], "Plumbing",
                               60_000)
    svc.set_subcontract_status(done["id"], "active")
    svc.set_subcontract_status(done["id"], "completed")
    svc.add_subcontract(project["id"], sub["id"], "Draft trade", 999_000)
    cancelled = svc.add_subcontract(project["id"], sub["id"], "Nope",
                                    888_000)
    svc.set_subcontract_status(cancelled["id"], "cancelled")

    order = svc.add_change_order(project["id"], "Extra", 100_000)
    _approve(svc, order)
    svc.add_expense(project["id"], "Materials", 45_000, "2026-01-20")
    voided = svc.add_expense(project["id"], "Materials", 45_000,
                             "2026-01-20")
    svc.void_expense(voided["id"], "Duplicate")
    invoice = svc.add_invoice(project["id"], 500_000, "2026-01-10",
                              "2026-02-10")
    svc.record_payment(invoice["id"], 200_000, "2026-01-25")
    void_invoice = svc.add_invoice(project["id"], 70_000, "2026-01-11",
                                   "2026-02-11")
    svc.void_invoice(void_invoice["id"], "Error")

    assert svc.project_balance(project["id"]) == {
        "project_id": project["id"],
        "contract_cents": 1_000_000,
        "revised_contract_cents": 1_100_000,
        "invoiced_cents": 500_000,
        "paid_cents": 200_000,
        "outstanding_cents": 300_000,
        "expenses_cents": 45_000,
        "budget_planned_cents": 400_000,
        "committed_subcontracts_cents": 140_000,
        "remaining_to_invoice_cents": 600_000,
    }
    with pytest.raises(NotFoundError):
        svc.project_balance(999)


def test_project_balance_empty_project(svc, project):
    balance = svc.project_balance(project["id"])
    assert balance["invoiced_cents"] == balance["paid_cents"] == 0
    assert balance["remaining_to_invoice_cents"] == 1_000_000


# -- safety checks --------------------------------------------------------------------

def test_safety_check_flow(svc, project):
    passed = svc.add_safety_check(project["id"], "2026-01-15", "R. Alvarez",
                                  "Scaffold guardrails", "pass")
    assert passed["resolved"] is False
    failed = svc.add_safety_check(project["id"], "2026-01-15", "R. Alvarez",
                                  "Ladder footing", "FAIL",
                                  corrective_due="2026-01-20",
                                  notes="Loose gravel")
    assert failed["result"] == "fail"
    na = svc.add_safety_check(project["id"], "2026-01-15", "R. Alvarez",
                              "Crane permit", "n/a")
    assert na["result"] == "na"
    assert [c["id"] for c in
            svc.list_safety_checks(project["id"], open_only=True)] == [
        failed["id"]]
    resolved = svc.resolve_safety_check(failed["id"], "2026-01-18")
    assert resolved["resolved"] is True
    assert resolved["resolved_date"] == "2026-01-18"
    assert svc.list_safety_checks(project["id"], open_only=True) == []
    assert len(svc.list_safety_checks()) == 3


def test_safety_check_rules(svc, project):
    passed = svc.add_safety_check(project["id"], "2026-01-15", "Insp",
                                  "Item", "pass")
    with pytest.raises(ConflictError):
        svc.resolve_safety_check(passed["id"], "2026-01-16")
    failed = svc.add_safety_check(project["id"], "2026-01-15", "Insp",
                                  "Item 2", "fail")
    with pytest.raises(ValidationError):
        svc.resolve_safety_check(failed["id"], "2026-01-14")
    svc.resolve_safety_check(failed["id"], "2026-01-15")
    with pytest.raises(ConflictError):
        svc.resolve_safety_check(failed["id"], "2026-01-16")
    with pytest.raises(NotFoundError):
        svc.resolve_safety_check(999, "2026-01-16")


@pytest.mark.parametrize("kwargs", [
    {"check_date": "", "inspector": "I", "item": "X", "result": "pass"},
    {"check_date": "2026-01-15", "inspector": "", "item": "X",
     "result": "pass"},
    {"check_date": "2026-01-15", "inspector": "I", "item": "",
     "result": "pass"},
    {"check_date": "2026-01-15", "inspector": "I", "item": "X",
     "result": "maybe"},
    {"check_date": "2026-01-15", "inspector": "I", "item": "X",
     "result": "fail", "corrective_due": "2026-01-01"},
])
def test_safety_check_validation(svc, project, kwargs):
    with pytest.raises(ValidationError):
        svc.add_safety_check(project["id"], **kwargs)
    with pytest.raises(NotFoundError):
        svc.add_safety_check(999, "2026-01-15", "I", "X", "pass")


# -- daily logs -------------------------------------------------------------------------

def test_daily_logs(svc, project):
    log = svc.add_daily_log(project["id"], "2026-01-20", 6,
                            weather="Clear", work_done="Framing",
                            delays="")
    assert log["crew_count"] == 6
    svc.add_daily_log(project["id"], "2026-01-19", 0,
                      delays="Rain stopped work")
    assert [entry["log_date"] for entry in
            svc.list_daily_logs(project["id"])] == [
        "2026-01-19", "2026-01-20"]
    assert len(svc.list_daily_logs()) == 2


@pytest.mark.parametrize("crew", [-1, 10_001, 2.5, True, "6", None])
def test_daily_log_crew_validation(svc, project, crew):
    with pytest.raises(ValidationError):
        svc.add_daily_log(project["id"], "2026-01-20", crew)


def test_daily_log_validation(svc, project):
    with pytest.raises(ValidationError):
        svc.add_daily_log(project["id"], "", 3)
    with pytest.raises(ValidationError):
        svc.add_daily_log(project["id"], "2026-02-30", 3)
    with pytest.raises(NotFoundError):
        svc.add_daily_log(999, "2026-01-20", 3)


# -- seed_demo ----------------------------------------------------------------------------

def test_seed_demo_populates_and_is_idempotent(svc):
    counts = svc.seed_demo("2026-12-19")
    assert counts["clients"] == 3
    assert counts["projects"] == 4
    assert counts["invoices"] == 3
    assert counts["payments"] == 2
    for table in ("budget_lines", "tasks", "subcontractors",
                  "subcontracts", "materials", "expenses",
                  "change_orders", "safety_checks", "daily_logs"):
        assert counts[table] > 0, table
    # Second call adds nothing.
    assert svc.seed_demo("2026-12-19") == counts
    assert len(svc.list_clients()) == 3


def test_seed_demo_content_is_coherent(svc):
    svc.seed_demo("2026-12-19")
    projects = svc.list_projects()
    statuses = {p["status"] for p in projects}
    assert {"active", "planned", "completed"} <= statuses
    # One open safety failure, one material shortage, one voided expense.
    assert len(svc.list_safety_checks(open_only=True)) == 1
    assert svc.list_materials(low_only=True)
    assert any(e["voided"] for e in svc.list_expenses())
    # Invoice numbers are sequential and unique.
    numbers = sorted(i["number"] for i in svc.list_invoices())
    assert numbers == ["INV-0001", "INV-0002", "INV-0003"]
    # Balances reconcile for every project.
    for project in projects:
        balance = svc.project_balance(project["id"])
        assert balance["outstanding_cents"] == (
            balance["invoiced_cents"] - balance["paid_cents"])
        assert balance["remaining_to_invoice_cents"] >= 0
    # Dates are relative to the seed date.
    assert any(log["log_date"] == "2026-12-18"
               for log in svc.list_daily_logs())


def test_seed_demo_does_not_mix_with_existing_data(svc, client):
    counts = svc.seed_demo("2026-12-19")
    assert counts["clients"] == 1
    assert counts["projects"] == 0


def test_seed_demo_accepts_date_object_and_default(svc):
    from datetime import date
    counts = svc.seed_demo(date(2026, 6, 1))
    assert counts["clients"] == 3
    other_store = Store(":memory:")
    try:
        assert ConstructionService(other_store).seed_demo()["clients"] == 3
    finally:
        other_store.close()
    with pytest.raises(ValidationError):
        svc.seed_demo("not-a-date")
