"""Tests for constructiondesk.cli and constructiondesk.io_csv.

CLI tests drive ``cli.main`` against a temp database file and check
exit codes plus stdout/stderr.  CSV tests cover formula-injection
escaping, export/import round-trips, and the all-or-nothing import
validation rules.
"""

import csv
import json
import os

import pytest

from constructiondesk import cli, io_csv
from constructiondesk.errors import ConflictError, ValidationError
from constructiondesk.services import ConstructionService
from constructiondesk.store import Store


@pytest.fixture()
def db(tmp_path):
    return str(tmp_path / "test.db")


def run(db, *argv):
    return cli.main(["--db", db, *argv])


def run_json(db, capsys, *argv):
    assert run(db, "--json", *argv) == 0
    return json.loads(capsys.readouterr().out)


def seed_basic(db, capsys):
    """One client + one active project; returns (client_id, project_id)."""
    client = run_json(db, capsys, "client", "add", "--name", "Acme Homes",
                      "--email", "ops@acme.example.com")
    project = run_json(db, capsys, "project", "add",
                       "--client", str(client["id"]),
                       "--name", "Maple Street build",
                       "--contract", "100000.00",
                       "--start-date", "2026-01-01",
                       "--end-date", "2026-03-01")
    run_json(db, capsys, "project", "status", str(project["id"]), "active")
    return client["id"], project["id"]


# ---------------------------------------------------------------------------
# CLI basics
# ---------------------------------------------------------------------------

def test_init(db, capsys):
    assert run(db, "init") == 0
    out = capsys.readouterr().out
    assert "status=ready" in out
    assert os.path.exists(db)


def test_init_json(db, capsys):
    data = run_json(db, capsys, "init")
    assert data == {"database": db, "status": "ready"}


def test_no_command_is_error(capsys):
    assert cli.main([]) == 2
    assert "error:" in capsys.readouterr().err


def test_unknown_command_is_error(db, capsys):
    with pytest.raises(SystemExit) as excinfo:
        run(db, "frobnicate")
    assert excinfo.value.code == 2
    assert "error:" in capsys.readouterr().err


def test_group_without_action_is_error(db, capsys):
    assert run(db, "client") == 2
    assert "subcommand is required" in capsys.readouterr().err


def test_help_exits_zero(capsys):
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    for word in ("client", "project", "change-order", "report",
                 "export", "import", "serve"):
        assert word in out


@pytest.mark.parametrize("argv", [
    ["client", "--help"], ["project", "add", "--help"],
    ["report", "--help"], ["invoice", "add", "--help"],
    ["serve", "--help"], ["import", "--help"],
])
def test_subcommand_help(db, argv, capsys):
    with pytest.raises(SystemExit) as excinfo:
        run(db, *argv)
    assert excinfo.value.code == 0
    assert "usage:" in capsys.readouterr().out


def test_env_db(tmp_path, monkeypatch, capsys):
    path = str(tmp_path / "env.db")
    monkeypatch.setenv("CONSTRUCTIONDESK_DB", path)
    assert cli.main(["init"]) == 0
    capsys.readouterr()
    assert os.path.exists(path)


def test_db_flag_after_subcommand(tmp_path, capsys):
    path = str(tmp_path / "late.db")
    assert cli.main(["init", "--db", path]) == 0
    capsys.readouterr()
    assert os.path.exists(path)


def test_json_flag_after_subcommand(db, capsys):
    assert cli.main(["--db", db, "client", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_demo(db, capsys):
    data = run_json(db, capsys, "demo", "--today", "2026-01-15")
    assert data["clients"] == 3
    assert data["projects"] == 4
    again = run_json(db, capsys, "demo", "--today", "2026-01-15")
    assert again == data  # idempotent


def test_user_error_exit_2_no_traceback(db, capsys):
    assert run(db, "project", "show", "999") == 2
    err = capsys.readouterr().err
    assert err.startswith("error:")
    assert "Traceback" not in err


# ---------------------------------------------------------------------------
# CLI workflow
# ---------------------------------------------------------------------------

def test_client_add_list_show(db, capsys):
    client_id, _ = seed_basic(db, capsys)
    rows = run_json(db, capsys, "client", "list")
    assert [row["name"] for row in rows] == ["Acme Homes"]
    found = run_json(db, capsys, "client", "list", "--search", "acme")
    assert len(found) == 1
    assert run_json(db, capsys, "client", "list",
                    "--search", "nobody") == []
    shown = run_json(db, capsys, "client", "show", str(client_id))
    assert shown["email"] == "ops@acme.example.com"


def test_client_add_requires_name(db, capsys):
    with pytest.raises(SystemExit) as excinfo:
        run(db, "client", "add")
    assert excinfo.value.code == 2
    capsys.readouterr()


def test_project_add_money_parsing(db, capsys):
    client = run_json(db, capsys, "client", "add", "--name", "Acme")
    project = run_json(db, capsys, "project", "add",
                       "--client", str(client["id"]), "--name", "Build",
                       "--contract", "1250.50")
    assert project["contract_cents"] == 125050
    assert project["status"] == "planned"
    other = run_json(db, capsys, "project", "add",
                     "--client", str(client["id"]), "--name", "Build 2",
                     "--contract-cents", "777")
    assert other["contract_cents"] == 777


@pytest.mark.parametrize("amount", ["12.345", "1,000.00", "abc", "-5",
                                    "", "1e3"])
def test_project_add_bad_money(db, capsys, amount):
    client = run_json(db, capsys, "client", "add", "--name", "Acme")
    assert run(db, "project", "add", "--client", str(client["id"]),
               "--name", "Build", "--contract", amount) == 2
    assert "error:" in capsys.readouterr().err


def test_money_decimal_and_cents_conflict(db, capsys):
    client = run_json(db, capsys, "client", "add", "--name", "Acme")
    assert run(db, "project", "add", "--client", str(client["id"]),
               "--name", "Build", "--contract", "10.00",
               "--contract-cents", "1000") == 2
    assert "only one of" in capsys.readouterr().err


def test_project_list_filters(db, capsys):
    client_id, project_id = seed_basic(db, capsys)
    assert len(run_json(db, capsys, "project", "list")) == 1
    assert len(run_json(db, capsys, "project", "list",
                        "--status", "active")) == 1
    assert run_json(db, capsys, "project", "list",
                    "--status", "planned") == []
    assert len(run_json(db, capsys, "project", "list",
                        "--client", str(client_id))) == 1
    shown = run_json(db, capsys, "project", "show", str(project_id))
    assert shown["contract_cents"] == 10_000_000
    assert shown["client_name"] == "Acme Homes"


def test_project_status_transition_rules(db, capsys):
    _, project_id = seed_basic(db, capsys)
    assert run(db, "project", "status", str(project_id),
               "planned") == 2  # active -> planned is illegal
    capsys.readouterr()
    done = run_json(db, capsys, "project", "status",
                    "--id", str(project_id), "--status", "completed")
    assert done["status"] == "completed"


def test_budget_add_list(db, capsys):
    _, project_id = seed_basic(db, capsys)
    line = run_json(db, capsys, "budget", "add",
                    "--project", str(project_id),
                    "--category", "Materials", "--planned", "30000.00")
    assert line["planned_cents"] == 3_000_000
    rows = run_json(db, capsys, "budget", "list",
                    "--project", str(project_id))
    assert [row["category"] for row in rows] == ["Materials"]


def test_task_add_list_progress(db, capsys):
    _, project_id = seed_basic(db, capsys)
    first = run_json(db, capsys, "task", "add",
                     "--project", str(project_id), "--title", "Dig",
                     "--due-date", "2026-01-10")
    second = run_json(db, capsys, "task", "add",
                      "--project", str(project_id), "--title", "Pour",
                      "--milestone", "--depends-on", str(first["id"]))
    assert second["milestone"] in (True, 1)
    updated = run_json(db, capsys, "task", "progress",
                       str(first["id"]), "--percent", "100")
    assert updated["progress_percent"] == 100
    rows = run_json(db, capsys, "task", "list",
                    "--project", str(project_id))
    assert len(rows) == 2
    shown = run_json(db, capsys, "task", "show", str(second["id"]))
    assert shown["depends_on_id"] == first["id"]


@pytest.mark.parametrize("percent", ["-1", "101", "abc"])
def test_task_progress_bad_percent(db, capsys, percent):
    _, project_id = seed_basic(db, capsys)
    task = run_json(db, capsys, "task", "add",
                    "--project", str(project_id), "--title", "Dig")
    code = None
    try:
        code = run(db, "task", "progress", str(task["id"]),
                   "--percent", percent)
    except SystemExit as exc:
        code = exc.code
    assert code == 2
    capsys.readouterr()


def test_subcontractor_and_subcontract(db, capsys):
    _, project_id = seed_basic(db, capsys)
    sub = run_json(db, capsys, "subcontractor", "add",
                   "--name", "Alpha Electrical", "--trade", "Electrical")
    assert len(run_json(db, capsys, "subcontractor", "list")) == 1
    shown = run_json(db, capsys, "subcontractor", "show", str(sub["id"]))
    assert shown["trade"] == "Electrical"
    contract = run_json(db, capsys, "subcontract", "add",
                        "--project", str(project_id),
                        "--subcontractor", str(sub["id"]),
                        "--trade", "Electrical", "--agreed", "10000.00")
    assert contract["agreed_cents"] == 1_000_000
    active = run_json(db, capsys, "subcontract", "status",
                      str(contract["id"]), "active")
    assert active["status"] == "active"
    rows = run_json(db, capsys, "subcontract", "list",
                    "--project", str(project_id))
    assert len(rows) == 1


def test_material_flow(db, capsys):
    _, project_id = seed_basic(db, capsys)
    material = run_json(db, capsys, "material", "add",
                        "--project", str(project_id), "--name", "Cement",
                        "--unit", "bags", "--planned-qty", "100",
                        "--unit-cost", "10.00")
    low = run_json(db, capsys, "material", "list", "--low-only")
    assert [row["name"] for row in low] == ["Cement"]
    received = run_json(db, capsys, "material", "receive",
                        str(material["id"]), "--qty", "60.5")
    assert received["received_qty_milli"] == 60500
    used = run_json(db, capsys, "material", "use",
                    str(material["id"]), "--qty", "10.25")
    assert used["used_qty_milli"] == 10250
    # Using more than on hand is a clean conflict, exit 2.
    assert run(db, "material", "use", str(material["id"]),
               "--qty", "999") == 2
    assert "error:" in capsys.readouterr().err


def test_expense_add_list_void(db, capsys):
    _, project_id = seed_basic(db, capsys)
    expense = run_json(db, capsys, "expense", "add",
                       "--project", str(project_id),
                       "--category", "Materials", "--amount", "500.25",
                       "--date", "2026-01-05", "--vendor", "Yard")
    assert expense["amount_cents"] == 50025
    voided = run_json(db, capsys, "expense", "void",
                      str(expense["id"]), "--reason", "duplicate")
    assert voided["voided"] in (True, 1)
    balance = run_json(db, capsys, "balance", str(project_id))
    assert balance["expenses_cents"] == 0
    rows = run_json(db, capsys, "expense", "list",
                    "--project", str(project_id))
    assert len(rows) == 1


def test_change_order_signed_amounts(db, capsys):
    _, project_id = seed_basic(db, capsys)
    order = run_json(db, capsys, "change-order", "add",
                     "--project", str(project_id), "--title", "Extra",
                     "--amount", "5000.00")
    run_json(db, capsys, "change-order", "status",
             str(order["id"]), "submitted")
    run_json(db, capsys, "change-order", "status",
             str(order["id"]), "approved")
    credit = run_json(db, capsys, "change-order", "add",
                      "--project", str(project_id), "--title", "Credit",
                      "--amount=-2000.00")
    assert credit["amount_cents"] == -200_000
    run_json(db, capsys, "change-order", "status",
             str(credit["id"]), "submitted")
    run_json(db, capsys, "change-order", "status",
             str(credit["id"]), "approved")
    balance = run_json(db, capsys, "balance", "--project",
                       str(project_id))
    assert balance["revised_contract_cents"] == 10_300_000
    rows = run_json(db, capsys, "change-order", "list",
                    "--project", str(project_id), "--status", "approved")
    assert len(rows) == 2


def test_invoice_payment_balance(db, capsys):
    _, project_id = seed_basic(db, capsys)
    invoice = run_json(db, capsys, "invoice", "add",
                       "--project", str(project_id),
                       "--amount", "40000.00",
                       "--issue-date", "2026-01-01",
                       "--due-date", "2026-01-31")
    assert invoice["number"].startswith("INV-")
    payment = run_json(db, capsys, "payment", "add",
                       "--invoice", str(invoice["id"]),
                       "--amount", "10000.00", "--date", "2026-01-10",
                       "--method", "transfer")
    assert payment["amount_cents"] == 1_000_000
    shown = run_json(db, capsys, "invoice", "show", str(invoice["id"]))
    assert shown["balance_cents"] == 3_000_000
    rows = run_json(db, capsys, "payment", "list",
                    "--invoice", str(invoice["id"]))
    assert len(rows) == 1
    by_project = run_json(db, capsys, "payment", "list",
                          "--project", str(project_id))
    assert len(by_project) == 1
    invoices = run_json(db, capsys, "invoice", "list",
                        "--project", str(project_id),
                        "--status", "open")
    assert len(invoices) == 1


def test_invoice_requires_due_date(db, capsys):
    _, project_id = seed_basic(db, capsys)
    assert run(db, "invoice", "add", "--project", str(project_id),
               "--amount", "10.00") == 2
    assert "--due-date is required" in capsys.readouterr().err


def test_invoice_void(db, capsys):
    _, project_id = seed_basic(db, capsys)
    invoice = run_json(db, capsys, "invoice", "add",
                       "--project", str(project_id), "--amount", "10.00",
                       "--issue-date", "2026-01-01",
                       "--due-date", "2026-02-01")
    voided = run_json(db, capsys, "invoice", "void",
                      str(invoice["id"]), "--reason", "mistake")
    assert voided["status"] == "void"


def test_payment_overpay_is_error(db, capsys):
    _, project_id = seed_basic(db, capsys)
    invoice = run_json(db, capsys, "invoice", "add",
                       "--project", str(project_id), "--amount", "10.00",
                       "--issue-date", "2026-01-01",
                       "--due-date", "2026-02-01")
    assert run(db, "payment", "add", "--invoice", str(invoice["id"]),
               "--amount", "10.01") == 2
    capsys.readouterr()


def test_safety_flow(db, capsys):
    _, project_id = seed_basic(db, capsys)
    check = run_json(db, capsys, "safety", "add",
                     "--project", str(project_id),
                     "--inspector", "Inspector A", "--item", "Scaffold",
                     "--result", "fail", "--date", "2026-01-05",
                     "--corrective-due", "2026-01-12")
    open_rows = run_json(db, capsys, "safety", "list", "--open-only")
    assert len(open_rows) == 1
    resolved = run_json(db, capsys, "safety", "resolve",
                        str(check["id"]), "--date", "2026-01-10")
    assert resolved["resolved"] in (True, 1)
    assert run_json(db, capsys, "safety", "list", "--open-only") == []


def test_log_flow(db, capsys):
    _, project_id = seed_basic(db, capsys)
    log = run_json(db, capsys, "log", "add",
                   "--project", str(project_id), "--date", "2026-01-12",
                   "--crew-count", "6", "--weather", "dry",
                   "--work-done", "framing")
    assert log["crew_count"] == 6
    rows = run_json(db, capsys, "log", "list",
                    "--project", str(project_id))
    assert len(rows) == 1


def test_reports_via_cli(db, capsys):
    _, project_id = seed_basic(db, capsys)
    dash = run_json(db, capsys, "report", "dashboard",
                    "--today", "2026-01-15")
    assert dash["projects"] == 1
    assert dash["active_projects"] == 1
    budget = run_json(db, capsys, "report", "budget",
                      "--project", str(project_id))
    assert budget["project_id"] == project_id
    arrears = run_json(db, capsys, "report", "arrears",
                       "--today", "2026-01-15")
    assert isinstance(arrears, list)
    schedule = run_json(db, capsys, "report", "schedule",
                        "--today", "2026-01-15")
    assert isinstance(schedule, list)
    shortages = run_json(db, capsys, "report", "shortages")
    assert isinstance(shortages, list)
    workload = run_json(db, capsys, "report", "workload")
    assert isinstance(workload, list)
    cashflow = run_json(db, capsys, "report", "cashflow")
    assert isinstance(cashflow, list)


def test_human_output_lines(db, capsys):
    seed_basic(db, capsys)
    assert run(db, "client", "list") == 0
    out = capsys.readouterr().out
    assert "name=Acme Homes" in out
    assert run(db, "report", "dashboard", "--today", "2026-01-15") == 0
    out = capsys.readouterr().out
    assert "active_projects=" in out
    assert "projects_by_status:" in out


def test_human_output_empty_list(db, capsys):
    assert run(db, "client", "list") == 0
    assert capsys.readouterr().out.strip() == "(no records)"


def test_control_characters_sanitized(db, capsys):
    store = Store(db)
    svc = ConstructionService(store)
    client = svc.add_client("Acme")["id"]
    store.conn.execute("UPDATE clients SET name = ? WHERE id = ?",
                       ("Evil\x1b[31mName", client))
    store.conn.commit()
    store.close()
    assert run(db, "client", "list") == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out


def test_conflicting_id_values(db, capsys):
    assert run(db, "project", "show", "1", "--id", "2") == 2
    assert "conflicting" in capsys.readouterr().err


def test_conflicting_status_values(db, capsys):
    _, project_id = seed_basic(db, capsys)
    assert run(db, "project", "status", str(project_id), "completed",
               "--status", "cancelled") == 2
    assert "conflicting" in capsys.readouterr().err


def test_serve_bad_port(db, capsys):
    assert run(db, "serve", "--port", "99999") == 2
    assert "invalid port" in capsys.readouterr().err


def test_serve_delegates_to_web(db, capsys, monkeypatch):
    calls = []
    import constructiondesk.web as web
    monkeypatch.setattr(web, "serve",
                        lambda *a: calls.append(a))
    assert run(db, "serve", "--host", "127.0.0.1", "--port", "9001",
               "--token", "secret-token") == 0
    assert calls == [(db, "127.0.0.1", 9001, "secret-token")]


def test_serve_token_from_env(db, monkeypatch):
    calls = []
    import constructiondesk.web as web
    monkeypatch.setattr(web, "serve", lambda *a: calls.append(a))
    monkeypatch.setenv("CONSTRUCTIONDESK_TOKEN", "env-token")
    assert run(db, "serve") == 0
    assert calls[0][3] == "env-token"


# ---------------------------------------------------------------------------
# CSV escaping
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value,expected", [
    ("=SUM(A1:A9)", "'=SUM(A1:A9)"),
    ("+2+2", "'+2+2"),
    ("-2+2", "'-2+2"),
    ("@mention", "'@mention"),
    ("|pipe", "'|pipe"),
    ("%percent", "'%percent"),
    ("  =indirect", "'  =indirect"),
    ("\t=tabbed", "'\t=tabbed"),
    ("\r=carriage", "'\r=carriage"),
    ("'=already guarded", "''=already guarded"),
    ("''=double guarded", "'''=double guarded"),
    ("normal text", "normal text"),
    ("'tis fine", "'tis fine"),
    ("", ""),
    (None, ""),
    (0, "0"),
    (-500, "-500"),
    (True, "1"),
    (False, "0"),
])
def test_escape_cell(value, expected):
    assert io_csv.escape_cell(value) == expected


@pytest.mark.parametrize("original", [
    "=SUM(A1:A9)", "+cmd", "-cmd", "@cmd", "  =x", "'=x", "''=x",
    "'tis", "plain", "", "a=b", "100% done",
])
def test_escape_unescape_roundtrip(original):
    assert io_csv.unescape_cell(io_csv.escape_cell(original)) == original


# ---------------------------------------------------------------------------
# CSV export / import
# ---------------------------------------------------------------------------

def make_demo_store(path=":memory:"):
    store = Store(path)
    ConstructionService(store).seed_demo("2026-01-15")
    return store


def test_export_all_returns_paths(tmp_path):
    store = make_demo_store()
    paths = io_csv.export_all(store, str(tmp_path / "out"))
    assert [os.path.basename(p) for p in paths] == [
        f"{table}.csv" for table in io_csv.TABLES]
    assert len(paths) == 13
    for path in paths:
        assert os.path.isfile(path)
    with open(paths[0], encoding="utf-8") as handle:
        header = next(csv.reader(handle))
    assert header[:2] == ["id", "name"]
    store.close()


def test_export_creates_directory(tmp_path):
    store = make_demo_store()
    target = tmp_path / "deep" / "nested"
    paths = io_csv.export_all(store, str(target))
    assert paths and os.path.isdir(target)
    store.close()


def test_export_refuses_symlinked_directory(tmp_path):
    store = make_demo_store()
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    os.symlink(real, link)
    with pytest.raises(ValidationError, match="symlink"):
        io_csv.export_all(store, str(link))
    store.close()


def test_export_refuses_symlinked_file(tmp_path):
    store = make_demo_store()
    out = tmp_path / "out"
    out.mkdir()
    os.symlink(tmp_path / "elsewhere.csv", out / "clients.csv")
    with pytest.raises(ValidationError, match="symlink"):
        io_csv.export_all(store, str(out))
    store.close()


def test_export_escapes_formula_cells(tmp_path):
    store = Store(":memory:")
    ConstructionService(store).add_client("=SUM(A1:A9)")
    paths = io_csv.export_all(store, str(tmp_path))
    with open(paths[0], encoding="utf-8") as handle:
        text = handle.read()
    assert "'=SUM(A1:A9)" in text
    store.close()


def test_import_roundtrip(tmp_path):
    source = make_demo_store()
    out = str(tmp_path / "out")
    io_csv.export_all(source, out)
    target = Store(":memory:")
    counts = io_csv.import_all(target, out)
    assert counts["clients"] == 3
    assert counts["projects"] == 4
    for table in io_csv.TABLES:
        expected = source.conn.execute(
            f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        actual = target.conn.execute(
            f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        assert actual == expected, table
    source.close()
    target.close()


def test_import_roundtrip_preserves_formula_text(tmp_path):
    source = Store(":memory:")
    ConstructionService(source).add_client("=SUM(A1:A9)")
    ConstructionService(source).add_client("'=quoted")
    out = str(tmp_path / "out")
    io_csv.export_all(source, out)
    target = Store(":memory:")
    io_csv.import_all(target, out)
    names = [row[0] for row in target.conn.execute(
        "SELECT name FROM clients ORDER BY id")]
    assert names == ["=SUM(A1:A9)", "'=quoted"]
    source.close()
    target.close()


def test_import_csv_single_table(tmp_path):
    source = make_demo_store()
    out = str(tmp_path / "out")
    io_csv.export_all(source, out)
    target = Store(":memory:")
    count = io_csv.import_csv(
        target, "clients", os.path.join(out, "clients.csv"))
    assert count == 3
    source.close()
    target.close()


@pytest.mark.parametrize("table", ["sqlite_sequence", "users",
                                   "clients; DROP TABLE clients", ""])
def test_import_csv_rejects_unknown_table(tmp_path, table):
    store = Store(":memory:")
    with pytest.raises(ValidationError, match="cannot be imported"):
        io_csv.import_csv(store, table, str(tmp_path / "x.csv"))
    store.close()


def test_import_csv_missing_file(tmp_path):
    store = Store(":memory:")
    with pytest.raises(ValidationError, match="not found"):
        io_csv.import_csv(store, "clients", str(tmp_path / "nope.csv"))
    store.close()


def test_import_csv_symlink_refused(tmp_path):
    source = make_demo_store()
    out = str(tmp_path / "out")
    io_csv.export_all(source, out)
    link = tmp_path / "link.csv"
    os.symlink(os.path.join(out, "clients.csv"), link)
    target = Store(":memory:")
    with pytest.raises(ValidationError, match="symlink"):
        io_csv.import_csv(target, "clients", str(link))
    source.close()
    target.close()


def _exported(tmp_path):
    source = make_demo_store()
    out = tmp_path / "out"
    io_csv.export_all(source, str(out))
    source.close()
    return out


def _rewrite(path, transform):
    with open(path, encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    rows = transform(rows)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\n").writerows(rows)


def test_import_header_mismatch(tmp_path):
    out = _exported(tmp_path)
    _rewrite(out / "clients.csv",
             lambda rows: [["id", "fullname"] + rows[0][2:]] + rows[1:])
    target = Store(":memory:")
    with pytest.raises(ValidationError, match="header does not match"):
        io_csv.import_csv(target, "clients", str(out / "clients.csv"))
    target.close()


def test_import_row_numbered_error_and_rollback(tmp_path):
    out = _exported(tmp_path)

    def break_email(rows):
        rows[2][3] = "not-an-email"  # email column, third line of file
        return rows
    _rewrite(out / "clients.csv", break_email)
    target = Store(":memory:")
    with pytest.raises(ValidationError, match=r"clients\.csv row 3"):
        io_csv.import_all(target, str(out))
    count = target.conn.execute(
        "SELECT COUNT(*) FROM clients").fetchone()[0]
    assert count == 0  # all-or-nothing
    target.close()


def test_import_duplicate_id_in_file(tmp_path):
    out = _exported(tmp_path)
    _rewrite(out / "clients.csv", lambda rows: rows + [rows[1]])
    target = Store(":memory:")
    with pytest.raises(ValidationError, match="duplicate id"):
        io_csv.import_csv(target, "clients", str(out / "clients.csv"))
    target.close()


def test_import_existing_ids_conflict(tmp_path):
    out = _exported(tmp_path)
    target = make_demo_store()
    with pytest.raises(ConflictError):
        io_csv.import_csv(target, "clients", str(out / "clients.csv"))
    count = target.conn.execute(
        "SELECT COUNT(*) FROM clients").fetchone()[0]
    assert count == 3  # unchanged
    target.close()


def test_import_replace_overwrites(tmp_path):
    out = _exported(tmp_path)
    target = Store(":memory:")
    svc = ConstructionService(target)
    svc.add_client("Someone Else")
    counts = io_csv.import_all(target, str(out), replace=True)
    assert counts["clients"] == 3
    names = [row[0] for row in target.conn.execute(
        "SELECT name FROM clients")]
    assert "Someone Else" not in names
    target.close()


def test_import_replace_requires_all_files(tmp_path):
    out = _exported(tmp_path)
    os.unlink(out / "payments.csv")
    target = Store(":memory:")
    with pytest.raises(ValidationError, match="missing: payments"):
        io_csv.import_all(target, str(out), replace=True)
    target.close()


def test_import_partial_directory_without_replace(tmp_path):
    out = _exported(tmp_path)
    for table in io_csv.TABLES:
        if table != "clients":
            os.unlink(out / f"{table}.csv")
    target = Store(":memory:")
    counts = io_csv.import_all(target, str(out))
    assert counts["clients"] == 3
    assert counts["projects"] == 0
    target.close()


def test_import_empty_directory(tmp_path):
    target = Store(":memory:")
    with pytest.raises(ValidationError, match="no ConstructionDesk"):
        io_csv.import_all(target, str(tmp_path))
    target.close()


def test_import_missing_directory(tmp_path):
    target = Store(":memory:")
    with pytest.raises(ValidationError, match="not found"):
        io_csv.import_all(target, str(tmp_path / "nope"))
    target.close()


def test_import_foreign_key_violation_rolls_back(tmp_path):
    out = _exported(tmp_path)

    def break_fk(rows):
        rows[1][1] = "9999"  # projects.client_id
        return rows
    _rewrite(out / "projects.csv", break_fk)
    target = Store(":memory:")
    with pytest.raises(ValidationError, match="foreign keys"):
        io_csv.import_all(target, str(out))
    for table in ("clients", "projects"):
        count = target.conn.execute(
            f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        assert count == 0
    target.close()


@pytest.mark.parametrize("table,column,value,pattern", [
    ("projects", "status", "flying", "invalid status"),
    ("projects", "contract_cents", "-5", "must not be negative"),
    ("projects", "contract_cents", "10.5", "whole number"),
    ("projects", "start_date", "2026-02-30", "not a real"),
    ("tasks", "progress_percent", "101", "between 0 and 100"),
    ("tasks", "milestone", "2", "0 or 1"),
    ("materials", "planned_qty_milli", "0", "greater than zero"),
    ("expenses", "amount_cents", "0", "greater than zero"),
    ("change_orders", "amount_cents", "0", "must not be zero"),
    ("invoices", "status", "pending", "invalid status"),
    ("safety_checks", "result", "maybe", "invalid result"),
    ("daily_logs", "crew_count", "-1", "must not be negative"),
    ("clients", "name", "   ", "name is required"),
    ("clients", "phone", "call-me", "invalid phone"),
])
def test_import_cell_validation(tmp_path, table, column, value, pattern):
    out = _exported(tmp_path)
    path = out / f"{table}.csv"
    with open(path, encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    index = rows[0].index(column)
    rows[1][index] = value
    with open(path, "w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\n").writerows(rows)
    target = Store(":memory:")
    with pytest.raises(ValidationError, match=pattern):
        io_csv.import_all(target, str(out))
    target.close()


def test_import_signed_change_order_ok(tmp_path):
    out = _exported(tmp_path)
    path = out / "change_orders.csv"
    with open(path, encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    amount_index = rows[0].index("amount_cents")
    rows[1][amount_index] = "-12345"
    with open(path, "w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\n").writerows(rows)
    target = Store(":memory:")
    io_csv.import_all(target, str(out))
    value = target.conn.execute(
        "SELECT amount_cents FROM change_orders ORDER BY id LIMIT 1"
    ).fetchone()[0]
    assert value == -12345
    target.close()


def test_import_used_exceeds_received(tmp_path):
    out = _exported(tmp_path)
    path = out / "materials.csv"
    with open(path, encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    rows[1][rows[0].index("used_qty_milli")] = "999999999"
    with open(path, "w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\n").writerows(rows)
    target = Store(":memory:")
    with pytest.raises(ValidationError, match="must not exceed"):
        io_csv.import_all(target, str(out))
    target.close()


def test_import_duplicate_invoice_number(tmp_path):
    out = _exported(tmp_path)
    path = out / "invoices.csv"
    with open(path, encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    number_index = rows[0].index("number")
    rows[2][number_index] = rows[1][number_index]
    with open(path, "w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\n").writerows(rows)
    target = Store(":memory:")
    with pytest.raises(ValidationError, match="duplicate invoice number"):
        io_csv.import_all(target, str(out))
    target.close()


def test_import_void_without_reason(tmp_path):
    out = _exported(tmp_path)
    path = out / "expenses.csv"
    with open(path, encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    rows[1][rows[0].index("voided")] = "1"
    rows[1][rows[0].index("void_reason")] = ""
    with open(path, "w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\n").writerows(rows)
    target = Store(":memory:")
    with pytest.raises(ValidationError, match="void_reason"):
        io_csv.import_all(target, str(out))
    target.close()


def test_import_email_casefolded(tmp_path):
    out = _exported(tmp_path)
    path = out / "clients.csv"
    with open(path, encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    rows[1][rows[0].index("email")] = "  Mixed.Case@Example.COM "
    with open(path, "w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\n").writerows(rows)
    target = Store(":memory:")
    io_csv.import_csv(target, "clients", str(path))
    email = target.conn.execute(
        "SELECT email FROM clients ORDER BY id LIMIT 1").fetchone()[0]
    assert email == "mixed.case@example.com"
    target.close()


def test_import_control_character_rejected(tmp_path):
    out = _exported(tmp_path)
    path = out / "clients.csv"
    with open(path, "rb") as handle:
        data = handle.read()
    data = data.replace(b"Harbor", b"Har\x01bor", 1)
    with open(path, "wb") as handle:
        handle.write(data)
    target = Store(":memory:")
    with pytest.raises(ValidationError, match="control characters"):
        io_csv.import_csv(target, "clients", str(path))
    target.close()


def test_import_invalid_utf8(tmp_path):
    out = _exported(tmp_path)
    path = out / "clients.csv"
    with open(path, "wb") as handle:
        handle.write(b"id,name\n1,\xff\xfe\n")
    target = Store(":memory:")
    with pytest.raises(ValidationError):
        io_csv.import_csv(target, "clients", str(path))
    target.close()


def test_import_wrong_field_count(tmp_path):
    out = _exported(tmp_path)
    path = out / "clients.csv"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("99,Only Two Fields\n")
    target = Store(":memory:")
    with pytest.raises(ValidationError, match="fields"):
        io_csv.import_csv(target, "clients", str(path))
    target.close()


def test_import_blank_lines_tolerated(tmp_path):
    out = _exported(tmp_path)
    path = out / "clients.csv"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("\n\n")
    target = Store(":memory:")
    assert io_csv.import_csv(target, "clients", str(path)) == 3
    target.close()


def test_import_file_size_cap(tmp_path, monkeypatch):
    out = _exported(tmp_path)
    monkeypatch.setattr(io_csv, "MAX_FILE_BYTES", 10)
    target = Store(":memory:")
    with pytest.raises(ValidationError, match="too large"):
        io_csv.import_csv(target, "clients", str(out / "clients.csv"))
    target.close()


def test_import_row_cap(tmp_path, monkeypatch):
    out = _exported(tmp_path)
    monkeypatch.setattr(io_csv, "MAX_ROWS_PER_TABLE", 2)
    target = Store(":memory:")
    with pytest.raises(ValidationError, match="data rows"):
        io_csv.import_csv(target, "clients", str(out / "clients.csv"))
    target.close()


def test_import_empty_file(tmp_path):
    path = tmp_path / "clients.csv"
    path.write_text("", encoding="utf-8")
    target = Store(":memory:")
    with pytest.raises(ValidationError, match="empty"):
        io_csv.import_csv(target, "clients", str(path))
    target.close()


def test_cli_export_import_roundtrip(db, tmp_path, capsys):
    run_json(db, capsys, "demo", "--today", "2026-01-15")
    out = str(tmp_path / "out")
    data = run_json(db, capsys, "export", out)
    assert len(data["files"]) == 13
    other = str(tmp_path / "other.db")
    imported = run_json(other, capsys, "import", out)
    assert imported["imported"]["clients"] == 3
    rows = run_json(other, capsys, "client", "list")
    assert len(rows) == 3


def test_cli_import_single_file(db, tmp_path, capsys):
    run_json(db, capsys, "demo", "--today", "2026-01-15")
    out = str(tmp_path / "out")
    run_json(db, capsys, "export", out)
    other = str(tmp_path / "other.db")
    data = run_json(other, capsys, "import", "--table", "clients",
                    os.path.join(out, "clients.csv"))
    assert data["imported"] == 3


def test_cli_import_file_without_table_is_error(db, tmp_path, capsys):
    path = tmp_path / "clients.csv"
    path.write_text("id,name\n", encoding="utf-8")
    assert run(db, "import", str(path)) == 2
    assert "--table" in capsys.readouterr().err


def test_cli_import_replace_with_table_is_error(db, tmp_path, capsys):
    assert run(db, "import", "--table", "clients", "--replace",
               str(tmp_path / "clients.csv")) == 2
    capsys.readouterr()
