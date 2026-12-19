"""Tests for dentaldesk.cli and dentaldesk.io_csv.

CLI tests drive ``main(argv)`` end to end against a temp database file.
CSV tests cover round-trips, formula-injection escaping, transactional
rollback, header validation, and size/row caps.
"""

import csv
import json
import os

import pytest

from dentaldesk import cli, io_csv
from dentaldesk.errors import ConflictError, ValidationError
from dentaldesk.services import DentalService
from dentaldesk.store import Store


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

@pytest.fixture()
def db(tmp_path):
    return str(tmp_path / "clinic.db")


def run(capsys, db, *argv):
    """Run the CLI; return (exit_code, stdout, stderr)."""
    code = cli.main(["--db", db, *argv])
    out, err = capsys.readouterr()
    return code, out, err


def run_ok(capsys, db, *argv):
    code, out, err = run(capsys, db, *argv)
    assert code == 0, f"{argv} -> {code}: {err}"
    assert err == ""
    return out


def run_json(capsys, db, *argv):
    out = run_ok(capsys, db, "--json", *argv)
    return json.loads(out)


def seeded_store(path=":memory:"):
    store = Store(path)
    DentalService(store).seed_demo("2026-01-15")
    return store


def table_counts(store):
    return {
        t: store.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in io_csv.TABLES
    }


def all_rows(store):
    return {
        t: [dict(r) for r in store.conn.execute(
            f"SELECT * FROM {t} ORDER BY id")]
        for t in io_csv.TABLES
    }


# ---------------------------------------------------------------------------
# CLI: basics
# ---------------------------------------------------------------------------

def test_no_command_is_error(capsys, db):
    code = cli.main(["--db", db])
    out, err = capsys.readouterr()
    assert code == 2
    assert err.startswith("error:")
    assert out == ""


def test_help_exits_zero(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0
    out, _ = capsys.readouterr()
    assert "dentaldesk" in out
    assert "patient-add" in out


def test_unknown_command_is_error(capsys, db):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--db", db, "frobnicate"])
    assert exc.value.code == 2
    _, err = capsys.readouterr()
    assert err.startswith("error:")


def test_missing_required_option_is_error(capsys, db):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--db", db, "patient-add"])
    assert exc.value.code == 2
    _, err = capsys.readouterr()
    assert err.startswith("error:")


def test_init_creates_database(capsys, db):
    out = run_ok(capsys, db, "init")
    assert "status=ready" in out
    assert os.path.isfile(db)


def test_init_json(capsys, db):
    data = run_json(capsys, db, "init")
    assert data == {"database": db, "status": "ready"}


def test_db_env_var(capsys, tmp_path, monkeypatch):
    path = str(tmp_path / "env.db")
    monkeypatch.setenv("DENTALDESK_DB", path)
    assert cli.main(["init"]) == 0
    capsys.readouterr()
    assert os.path.isfile(path)


def test_db_flag_after_subcommand(capsys, db):
    assert cli.main(["init", "--db", db]) == 0
    capsys.readouterr()
    assert os.path.isfile(db)


def test_json_flag_after_subcommand(capsys, db):
    run_ok(capsys, db, "init")
    code = cli.main(["--db", db, "patient-list", "--json"])
    out, _ = capsys.readouterr()
    assert code == 0
    assert json.loads(out) == []


def test_demo_seeds_data(capsys, db):
    out = run_ok(capsys, db, "demo", "--today", "2026-01-15")
    assert "patients=" in out
    data = run_json(capsys, db, "patient-list")
    assert len(data) >= 1


def test_demo_json(capsys, db):
    data = run_json(capsys, db, "demo", "--today", "2026-01-15")
    assert data["patients"] >= 1
    assert data["dentists"] >= 1


# ---------------------------------------------------------------------------
# CLI: patients and dentists
# ---------------------------------------------------------------------------

def test_patient_add_and_list(capsys, db):
    out = run_ok(capsys, db, "patient-add", "--name", "Alice Example",
                 "--phone", "050-1234567", "--email", "alice@example.com",
                 "--birth-date", "1990-05-01", "--allergies", "penicillin")
    assert out.strip() == "patient_id=1"
    rows = run_json(capsys, db, "patient-list")
    assert len(rows) == 1
    assert rows[0]["name"] == "Alice Example"
    assert rows[0]["birth_date"] == "1990-05-01"
    assert rows[0]["allergies"] == "penicillin"


def test_patient_add_json(capsys, db):
    assert run_json(capsys, db, "patient-add", "--name", "Bob") == \
        {"patient_id": 1}


def test_patient_list_search(capsys, db):
    run_ok(capsys, db, "patient-add", "--name", "Alice Example")
    run_ok(capsys, db, "patient-add", "--name", "Bob Example")
    rows = run_json(capsys, db, "patient-list", "--search", "alice")
    assert [r["name"] for r in rows] == ["Alice Example"]
    out = run_ok(capsys, db, "patient-list", "--search", "nobody")
    assert out.strip() == "(no records)"


def test_patient_add_duplicate_email_errors(capsys, db):
    run_ok(capsys, db, "patient-add", "--name", "Alice",
           "--email", "a@example.com")
    code, out, err = run(capsys, db, "patient-add", "--name", "Other",
                         "--email", "A@example.com")
    assert code == 2
    assert err.startswith("error:")
    assert out == ""


def test_patient_add_bad_birth_date_errors(capsys, db):
    code, _, err = run(capsys, db, "patient-add", "--name", "Alice",
                       "--birth-date", "2026-02-30")
    assert code == 2
    assert err.startswith("error:")


def test_dentist_add_and_list(capsys, db):
    out = run_ok(capsys, db, "dentist-add", "--name", "Dr One",
                 "--specialty", "implants")
    assert out.strip() == "dentist_id=1"
    rows = run_json(capsys, db, "dentist-list")
    assert rows[0]["specialty"] == "implants"
    rows = run_json(capsys, db, "dentist-list", "--active-only")
    assert len(rows) == 1


# ---------------------------------------------------------------------------
# CLI: appointments
# ---------------------------------------------------------------------------

@pytest.fixture()
def clinic(capsys, db):
    """Database with patient 1 and dentist 1."""
    run_ok(capsys, db, "patient-add", "--name", "Alice Example")
    run_ok(capsys, db, "dentist-add", "--name", "Dr One")
    return db


def book(capsys, db, start="2026-02-01T09:00", end="2026-02-01T09:30"):
    return run_ok(capsys, db, "appointment-book", "--patient-id", "1",
                  "--dentist-id", "1", "--start", start, "--end", end,
                  "--reason", "checkup")


def test_appointment_book_and_list(capsys, clinic):
    assert book(capsys, clinic).strip() == "appointment_id=1"
    rows = run_json(capsys, clinic, "appointment-list")
    assert len(rows) == 1
    assert rows[0]["status"] == "scheduled"
    assert rows[0]["reason"] == "checkup"
    rows = run_json(capsys, clinic, "appointment-list",
                    "--date", "2026-02-01", "--dentist-id", "1",
                    "--patient-id", "1", "--status", "scheduled")
    assert len(rows) == 1
    rows = run_json(capsys, clinic, "appointment-list",
                    "--date", "2026-02-02")
    assert rows == []


def test_appointment_double_booking_errors(capsys, clinic):
    book(capsys, clinic)
    code, _, err = run(capsys, clinic, "appointment-book",
                       "--patient-id", "1", "--dentist-id", "1",
                       "--start", "2026-02-01T09:15",
                       "--end", "2026-02-01T09:45")
    assert code == 2
    assert err.startswith("error:")


def test_appointment_back_to_back_ok(capsys, clinic):
    book(capsys, clinic)
    out = book(capsys, clinic, "2026-02-01T09:30", "2026-02-01T10:00")
    assert out.strip() == "appointment_id=2"


def test_appointment_status_flow(capsys, clinic):
    book(capsys, clinic)
    out = run_ok(capsys, clinic, "appointment-status", "1", "completed")
    assert "status=completed" in out
    # Terminal status cannot change again.
    code, _, err = run(capsys, clinic, "appointment-status", "1",
                       "cancelled")
    assert code == 2
    assert err.startswith("error:")


def test_appointment_status_option_form(capsys, clinic):
    book(capsys, clinic)
    out = run_ok(capsys, clinic, "appointment-status", "--id", "1",
                 "--status", "no_show")
    assert "status=no_show" in out


def test_appointment_status_bad_status(capsys, clinic):
    book(capsys, clinic)
    code, _, err = run(capsys, clinic, "appointment-status", "1",
                       "vanished")
    assert code == 2
    assert err.startswith("error:")


def test_appointment_unknown_patient_errors(capsys, clinic):
    code, _, err = run(capsys, clinic, "appointment-book",
                       "--patient-id", "99", "--dentist-id", "1",
                       "--start", "2026-02-01T09:00",
                       "--end", "2026-02-01T09:30")
    assert code == 2
    assert err.startswith("error:")


# ---------------------------------------------------------------------------
# CLI: treatment plans
# ---------------------------------------------------------------------------

def make_plan(capsys, db):
    out = run_ok(capsys, db, "plan-create", "--patient-id", "1",
                 "--dentist-id", "1", "--title", "Restore upper right")
    assert out.strip() == "plan_id=1"
    out = run_ok(capsys, db, "plan-item-add", "--plan-id", "1",
                 "--tooth", "16", "--procedure", "crown",
                 "--price", "1200.50", "--surfaces", "MOD")
    assert out.strip() == "plan_item_id=1"
    out = run_ok(capsys, db, "plan-item-add", "--plan-id", "1",
                 "--tooth", "17", "--procedure", "filling",
                 "--price-cents", "30000")
    assert out.strip() == "plan_item_id=2"


def test_plan_flow_and_show(capsys, clinic):
    make_plan(capsys, clinic)
    plan = run_json(capsys, clinic, "plan-show", "1")
    assert plan["title"] == "Restore upper right"
    assert plan["total_cents"] == 150050
    assert plan["completed_cents"] == 0
    assert plan["remaining_cents"] == 150050
    assert len(plan["items"]) == 2
    assert plan["items"][0]["price_cents"] == 120050
    assert plan["items"][0]["surfaces"] == "MOD"


def test_plan_approve_complete_cancel(capsys, clinic):
    make_plan(capsys, clinic)
    out = run_ok(capsys, clinic, "plan-approve", "1")
    assert "status=approved" in out
    out = run_ok(capsys, clinic, "plan-item-complete", "1",
                 "--date", "2026-02-03")
    assert "charge_id=1" in out
    balance = run_json(capsys, clinic, "balance", "1")
    assert balance["charged_cents"] == 120050
    assert balance["balance_cents"] == 120050
    out = run_ok(capsys, clinic, "plan-item-cancel", "2")
    assert "status=cancelled" in out
    plan = run_json(capsys, clinic, "plan-show", "--id", "1")
    assert plan["remaining_cents"] == 0
    assert plan["completed_cents"] == 120050


def test_plan_item_bad_tooth_errors(capsys, clinic):
    run_ok(capsys, clinic, "plan-create", "--patient-id", "1",
           "--dentist-id", "1", "--title", "Plan")
    code, _, err = run(capsys, clinic, "plan-item-add", "--plan-id", "1",
                       "--tooth", "99", "--procedure", "crown",
                       "--price", "10.00")
    assert code == 2
    assert err.startswith("error:")


def test_plan_item_bad_surfaces_errors(capsys, clinic):
    run_ok(capsys, clinic, "plan-create", "--patient-id", "1",
           "--dentist-id", "1", "--title", "Plan")
    code, _, err = run(capsys, clinic, "plan-item-add", "--plan-id", "1",
                       "--tooth", "16", "--procedure", "crown",
                       "--price", "10.00", "--surfaces", "XYZ")
    assert code == 2
    assert err.startswith("error:")


def test_plan_show_unknown_errors(capsys, clinic):
    code, _, err = run(capsys, clinic, "plan-show", "42")
    assert code == 2
    assert err.startswith("error:")


# ---------------------------------------------------------------------------
# CLI: visits, lab, supplies
# ---------------------------------------------------------------------------

def test_visit_add_and_list(capsys, clinic):
    book(capsys, clinic)
    out = run_ok(capsys, clinic, "visit-add", "--patient-id", "1",
                 "--dentist-id", "1", "--date", "2026-02-01",
                 "--summary", "Examined", "--diagnosis", "caries",
                 "--appointment-id", "1")
    assert out.strip() == "visit_id=1"
    rows = run_json(capsys, clinic, "visit-list", "--patient-id", "1")
    assert rows[0]["summary"] == "Examined"
    assert rows[0]["diagnosis"] == "caries"


def test_lab_flow(capsys, clinic):
    out = run_ok(capsys, clinic, "lab-add", "--patient-id", "1",
                 "--lab-name", "Precision Lab", "--work-type", "crown",
                 "--due-date", "2026-02-10", "--cost", "250.00",
                 "--tooth", "16")
    assert out.strip() == "lab_order_id=1"
    rows = run_json(capsys, clinic, "lab-list")
    assert rows[0]["cost_cents"] == 25000
    assert rows[0]["status"] == "ordered"
    out = run_ok(capsys, clinic, "lab-status", "1", "sent")
    assert "status=sent" in out
    rows = run_json(capsys, clinic, "lab-list", "--status", "sent")
    assert len(rows) == 1
    rows = run_json(capsys, clinic, "lab-list", "--status", "ordered")
    assert rows == []


def test_lab_bad_status_errors(capsys, clinic):
    run_ok(capsys, clinic, "lab-add", "--patient-id", "1",
           "--lab-name", "Lab", "--work-type", "crown",
           "--due-date", "2026-02-10")
    code, _, err = run(capsys, clinic, "lab-status", "1", "teleported")
    assert code == 2
    assert err.startswith("error:")


def test_supply_flow(capsys, clinic):
    out = run_ok(capsys, clinic, "supply-add", "--name", "gloves",
                 "--unit", "box", "--quantity", "5",
                 "--reorder-level", "5", "--unit-cost", "12.34")
    assert out.strip() == "supply_id=1"
    rows = run_json(capsys, clinic, "supply-list", "--low-only")
    assert len(rows) == 1
    assert rows[0]["unit_cost_cents"] == 1234
    out = run_ok(capsys, clinic, "supply-adjust", "1", "--delta", "10",
                 "--reason", "delivery")
    assert "quantity=15" in out
    rows = run_json(capsys, clinic, "supply-list", "--low-only")
    assert rows == []
    rows = run_json(capsys, clinic, "supply-list")
    assert rows[0]["quantity"] == 15


def test_supply_adjust_below_zero_errors(capsys, clinic):
    run_ok(capsys, clinic, "supply-add", "--name", "gloves",
           "--quantity", "2")
    code, _, err = run(capsys, clinic, "supply-adjust", "1",
                       "--delta", "-5", "--reason", "used")
    assert code == 2
    assert err.startswith("error:")


# ---------------------------------------------------------------------------
# CLI: money
# ---------------------------------------------------------------------------

def test_charge_payment_balance(capsys, clinic):
    out = run_ok(capsys, clinic, "charge-add", "--patient-id", "1",
                 "--description", "cleaning", "--amount", "49.90",
                 "--date", "2026-02-01")
    assert out.strip() == "charge_id=1"
    out = run_ok(capsys, clinic, "payment-add", "--patient-id", "1",
                 "--amount", "20", "--date", "2026-02-02",
                 "--method", "cash")
    assert out.strip() == "payment_id=1"
    balance = run_json(capsys, clinic, "balance", "1")
    assert balance == {"patient_id": 1, "charged_cents": 4990,
                       "paid_cents": 2000, "balance_cents": 2990}
    out = run_ok(capsys, clinic, "balance", "--patient-id", "1")
    assert "balance_cents=2990" in out


def test_charge_void(capsys, clinic):
    run_ok(capsys, clinic, "charge-add", "--patient-id", "1",
           "--description", "cleaning", "--amount", "49.90",
           "--date", "2026-02-01")
    out = run_ok(capsys, clinic, "charge-void", "1",
                 "--reason", "duplicate")
    assert "voided=yes" in out
    balance = run_json(capsys, clinic, "balance", "1")
    assert balance["charged_cents"] == 0
    assert balance["balance_cents"] == 0


@pytest.mark.parametrize("amount,cents", [("49.90", 4990), ("49.9", 4990),
                                          ("49", 4900), ("0.01", 1),
                                          (" 12.00 ", 1200)])
def test_money_parsing(capsys, clinic, amount, cents):
    run_ok(capsys, clinic, "charge-add", "--patient-id", "1",
           "--description", "work", "--amount", amount,
           "--date", "2026-02-01")
    balance = run_json(capsys, clinic, "balance", "1")
    assert balance["charged_cents"] == cents


@pytest.mark.parametrize("amount", ["-5", "1.234", "abc", "1,000", "$5",
                                    "", "5."])
def test_money_rejected(capsys, clinic, amount):
    code, _, err = run(capsys, clinic, "charge-add", "--patient-id", "1",
                       "--description", "work", "--amount", amount)
    assert code == 2
    assert err.startswith("error:")


def test_money_both_forms_rejected(capsys, clinic):
    code, _, err = run(capsys, clinic, "charge-add", "--patient-id", "1",
                       "--description", "work", "--amount", "5.00",
                       "--amount-cents", "500")
    assert code == 2
    assert "only one" in err


def test_money_missing_rejected(capsys, clinic):
    code, _, err = run(capsys, clinic, "charge-add", "--patient-id", "1",
                       "--description", "work")
    assert code == 2
    assert err.startswith("error:")


def test_money_negative_cents_rejected(capsys, clinic):
    code, _, err = run(capsys, clinic, "payment-add", "--patient-id", "1",
                       "--amount-cents", "-100")
    assert code == 2
    assert err.startswith("error:")


def test_balance_unknown_patient_errors(capsys, clinic):
    code, _, err = run(capsys, clinic, "balance", "99")
    assert code == 2
    assert err.startswith("error:")


# ---------------------------------------------------------------------------
# CLI: recalls and reports
# ---------------------------------------------------------------------------

def test_recall_flow(capsys, clinic):
    out = run_ok(capsys, clinic, "recall-set", "--patient-id", "1",
                 "--type", "checkup", "--due-date", "2026-03-01")
    assert out.strip() == "recall_id=1"
    rows = run_json(capsys, clinic, "recall-list")
    assert len(rows) == 1
    rows = run_json(capsys, clinic, "recall-list",
                    "--due-before", "2026-02-01")
    assert rows == []
    out = run_ok(capsys, clinic, "recall-complete", "1",
                 "--date", "2026-03-02")
    assert "status=done" in out
    assert "next_due_date=2027-03-02" in out
    pending = run_json(capsys, clinic, "recall-list")
    assert len(pending) == 1
    assert pending[0]["due_date"] == "2027-03-02"
    rows = run_json(capsys, clinic, "recall-list", "--include-done")
    assert len(rows) == 2


def test_report_commands_json(capsys, db):
    run_ok(capsys, db, "demo", "--today", "2026-01-15")
    dash = run_json(capsys, db, "dashboard", "--today", "2026-01-15")
    assert dash["patients"] >= 1
    assert dash["charged_cents"] >= dash["paid_cents"] >= 0
    arrears = run_json(capsys, db, "arrears")
    assert sum(r["balance_cents"] for r in arrears) == \
        dash["arrears_cents"]
    recalls = run_json(capsys, db, "recalls", "--today", "2026-01-15",
                       "--within-days", "30")
    assert all("days_until" in r and "overdue" in r for r in recalls)
    workload = run_json(capsys, db, "workload", "--from", "2026-01-01",
                        "--to", "2026-01-31")
    assert workload and all("minutes" in r for r in workload)
    revenue = run_json(capsys, db, "revenue")
    assert revenue and all("month" in r for r in revenue)


def test_report_commands_human(capsys, db):
    run_ok(capsys, db, "demo", "--today", "2026-01-15")
    for argv in [("dashboard", "--today", "2026-01-15"), ("arrears",),
                 ("recalls", "--today", "2026-01-15"),
                 ("workload", "--from", "2026-01-01",
                  "--to", "2026-01-31"),
                 ("revenue",)]:
        out = run_ok(capsys, db, *argv)
        assert out.strip(), argv


def test_workload_reversed_range_errors(capsys, clinic):
    code, _, err = run(capsys, clinic, "workload", "--from", "2026-02-01",
                       "--to", "2026-01-01")
    assert code == 2
    assert err.startswith("error:")


def test_serve_delegates_to_web(capsys, db, monkeypatch):
    import dentaldesk.web as web
    calls = []
    monkeypatch.setattr(web, "serve",
                        lambda *a: calls.append(a))
    code = cli.main(["--db", db, "serve", "--host", "0.0.0.0",
                     "--port", "9999"])
    capsys.readouterr()
    assert code == 0
    assert calls == [(db, "0.0.0.0", 9999)]


# ---------------------------------------------------------------------------
# CLI: export / import commands
# ---------------------------------------------------------------------------

def test_cli_export_import_round_trip(capsys, db, tmp_path):
    run_ok(capsys, db, "demo", "--today", "2026-01-15")
    out_dir = str(tmp_path / "csv")
    out = run_ok(capsys, db, "export", out_dir)
    assert "exported:" in out
    assert os.path.isfile(os.path.join(out_dir, "patients.csv"))

    db2 = str(tmp_path / "second.db")
    data = run_json(capsys, db2, "import", out_dir)
    assert data["imported"]["patients"] >= 1
    assert run_json(capsys, db, "dashboard", "--today", "2026-01-15") == \
        run_json(capsys, db2, "dashboard", "--today", "2026-01-15")


def test_cli_import_into_nonempty_errors_then_replace(capsys, db,
                                                      tmp_path):
    run_ok(capsys, db, "demo", "--today", "2026-01-15")
    out_dir = str(tmp_path / "csv")
    run_ok(capsys, db, "export", out_dir)
    code, _, err = run(capsys, db, "import", out_dir)
    assert code == 2
    assert err.startswith("error:")
    out = run_ok(capsys, db, "import", out_dir, "--replace")
    assert "imported:" in out


# ---------------------------------------------------------------------------
# io_csv: escaping units
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw,escaped", [
    ("=2+2", "'=2+2"),
    ("+cmd", "'+cmd"),
    ("-2+2", "'-2+2"),
    ("@SUM(A1)", "'@SUM(A1)"),
    ("\t=2+2", "'\t=2+2"),
    ("\r=2+2", "'\r=2+2"),
    ("'=2+2", "''=2+2"),
    ("''=2+2", "'''=2+2"),
    ("Alice", "Alice"),
    ("'tis", "'tis"),
    ("", ""),
    ("a=b", "a=b"),
])
def test_escape_cell(raw, escaped):
    assert io_csv.escape_cell(raw) == escaped
    assert io_csv.unescape_cell(escaped) == raw


@pytest.mark.parametrize("value,expected", [(None, ""), (0, "0"),
                                            (-5, "-5"), (42, "42")])
def test_escape_cell_numbers_unescaped(value, expected):
    assert io_csv.escape_cell(value) == expected


# ---------------------------------------------------------------------------
# io_csv: export / import
# ---------------------------------------------------------------------------

def test_export_writes_all_tables(tmp_path):
    store = seeded_store()
    try:
        counts = io_csv.export_all(store, tmp_path / "out")
        assert set(counts) == set(io_csv.TABLES)
        assert counts == table_counts(store)
        for table in io_csv.TABLES:
            assert (tmp_path / "out" / f"{table}.csv").is_file()
    finally:
        store.close()


def test_export_header_matches_columns(tmp_path):
    store = seeded_store()
    try:
        io_csv.export_all(store, tmp_path)
        with open(tmp_path / "patients.csv", newline="",
                  encoding="utf-8") as fh:
            header = next(csv.reader(fh))
        expected = [r[1] for r in store.conn.execute(
            "PRAGMA table_info(patients)")]
        assert header == expected
    finally:
        store.close()


def test_round_trip_preserves_everything(tmp_path):
    source = seeded_store()
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)
        counts = io_csv.import_all(target, tmp_path)
        assert counts == table_counts(source)
        assert all_rows(target) == all_rows(source)
    finally:
        source.close()
        target.close()


def test_round_trip_empty_database(tmp_path):
    source = Store(":memory:")
    target = Store(":memory:")
    try:
        counts = io_csv.export_all(source, tmp_path)
        assert all(v == 0 for v in counts.values())
        assert io_csv.import_all(target, tmp_path) == counts
    finally:
        source.close()
        target.close()


def test_import_preserves_id_gaps(tmp_path):
    source = Store(":memory:")
    service = DentalService(source)
    service.add_patient("One")
    service.add_patient("Two")
    service.add_patient("Three")
    source.conn.execute("DELETE FROM patients WHERE id = 2")
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)
        io_csv.import_all(target, tmp_path)
        ids = [r[0] for r in target.conn.execute(
            "SELECT id FROM patients ORDER BY id")]
        assert ids == [1, 3]
    finally:
        source.close()
        target.close()


def test_formula_injection_round_trip(tmp_path):
    source = Store(":memory:")
    names = ["=2+2", "+cmd|' /C calc'!A0", "-2+2", "@SUM(1+1)",
             "'=already", "Normal Name"]
    for i, name in enumerate(names, start=1):
        source.conn.execute(
            "INSERT INTO patients (id, name, notes) VALUES (?, ?, ?)",
            (i, name, name))
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)
        text = (tmp_path / "patients.csv").read_text(encoding="utf-8")
        for name in names[:-1]:
            # The dangerous text never appears at a cell start unescaped.
            assert f",{name}," not in text
            assert f"\n{name}," not in text
        io_csv.import_all(target, tmp_path)
        got = [r[0] for r in target.conn.execute(
            "SELECT name FROM patients ORDER BY id")]
        assert got == names
        notes = [r[0] for r in target.conn.execute(
            "SELECT notes FROM patients ORDER BY id")]
        assert notes == names
    finally:
        source.close()
        target.close()


def test_import_into_nonempty_refused(tmp_path):
    store = seeded_store()
    try:
        io_csv.export_all(store, tmp_path)
        with pytest.raises(ConflictError):
            io_csv.import_all(store, tmp_path)
    finally:
        store.close()


def test_import_replace_overwrites(tmp_path):
    source = seeded_store()
    target = Store(":memory:")
    DentalService(target).add_patient("Stale Patient")
    try:
        io_csv.export_all(source, tmp_path)
        counts = io_csv.import_all(target, tmp_path, replace=True)
        assert counts == table_counts(source)
        assert all_rows(target) == all_rows(source)
    finally:
        source.close()
        target.close()


def test_replace_requires_all_files(tmp_path):
    store = seeded_store()
    try:
        io_csv.export_all(store, tmp_path)
        os.remove(tmp_path / "charges.csv")
        before = table_counts(store)
        with pytest.raises(ValidationError, match="missing"):
            io_csv.import_all(store, tmp_path, replace=True)
        assert table_counts(store) == before   # nothing wiped
    finally:
        store.close()


def test_partial_import_without_replace(tmp_path):
    source = seeded_store()
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)
        for table in io_csv.TABLES:
            if table not in ("patients", "dentists"):
                os.remove(tmp_path / f"{table}.csv")
        counts = io_csv.import_all(target, tmp_path)
        assert counts["patients"] == table_counts(source)["patients"]
        assert counts["charges"] == 0
    finally:
        source.close()
        target.close()


def test_import_missing_directory(tmp_path):
    store = Store(":memory:")
    try:
        with pytest.raises(ValidationError):
            io_csv.import_all(store, tmp_path / "nope")
    finally:
        store.close()


def test_import_no_files(tmp_path):
    store = Store(":memory:")
    try:
        with pytest.raises(ValidationError):
            io_csv.import_all(store, tmp_path)
    finally:
        store.close()


def _rewrite_csv(path, transform):
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    rows = transform(rows)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        csv.writer(fh, lineterminator="\n").writerows(rows)
    return rows


def _col(rows, name):
    return rows[0].index(name)


def test_import_header_mismatch_rolls_back(tmp_path):
    source = seeded_store()
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)
        _rewrite_csv(tmp_path / "patients.csv",
                     lambda rows: [["id", "full_name"] + rows[0][2:]]
                     + rows[1:])
        with pytest.raises(ValidationError, match="header"):
            io_csv.import_all(target, tmp_path)
        assert all(v == 0 for v in table_counts(target).values())
    finally:
        source.close()
        target.close()


def test_import_bad_integer_rolls_back_everything(tmp_path):
    source = seeded_store()
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)

        def corrupt(rows):
            rows[1][_col(rows, "amount_cents")] = "12.50"
            return rows
        _rewrite_csv(tmp_path / "charges.csv", corrupt)
        with pytest.raises(ValidationError, match="whole number"):
            io_csv.import_all(target, tmp_path)
        # Parents were valid but must not persist: all-or-nothing.
        assert all(v == 0 for v in table_counts(target).values())
    finally:
        source.close()
        target.close()


def test_import_bad_date_rejected(tmp_path):
    source = seeded_store()
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)

        def corrupt(rows):
            rows[1][_col(rows, "due_date")] = "2026-02-30"
            return rows
        _rewrite_csv(tmp_path / "recalls.csv", corrupt)
        with pytest.raises(ValidationError, match="date"):
            io_csv.import_all(target, tmp_path)
        assert all(v == 0 for v in table_counts(target).values())
    finally:
        source.close()
        target.close()


def test_import_bad_datetime_rejected(tmp_path):
    source = seeded_store()
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)

        def corrupt(rows):
            rows[1][_col(rows, "start_at")] = "2026-01-15 25:00"
            return rows
        _rewrite_csv(tmp_path / "appointments.csv", corrupt)
        with pytest.raises(ValidationError):
            io_csv.import_all(target, tmp_path)
    finally:
        source.close()
        target.close()


def test_import_missing_required_text_rejected(tmp_path):
    source = seeded_store()
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)

        def corrupt(rows):
            rows[1][_col(rows, "name")] = ""
            return rows
        _rewrite_csv(tmp_path / "patients.csv", corrupt)
        with pytest.raises(ValidationError, match="required"):
            io_csv.import_all(target, tmp_path)
        assert table_counts(target)["patients"] == 0
    finally:
        source.close()
        target.close()


def test_import_duplicate_id_rejected(tmp_path):
    source = seeded_store()
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)
        _rewrite_csv(tmp_path / "patients.csv",
                     lambda rows: rows + [rows[1]])
        with pytest.raises(ValidationError, match="duplicate"):
            io_csv.import_all(target, tmp_path)
    finally:
        source.close()
        target.close()


def test_import_fk_violation_rolls_back(tmp_path):
    source = seeded_store()
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)

        def corrupt(rows):
            rows[1][_col(rows, "patient_id")] = "9999"
            return rows
        _rewrite_csv(tmp_path / "charges.csv", corrupt)
        with pytest.raises((ValidationError, ConflictError)):
            io_csv.import_all(target, tmp_path)
        assert all(v == 0 for v in table_counts(target).values())
    finally:
        source.close()
        target.close()


def test_import_negative_cents_rejected(tmp_path):
    source = seeded_store()
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)

        def corrupt(rows):
            rows[1][_col(rows, "amount_cents")] = "-100"
            return rows
        _rewrite_csv(tmp_path / "payments.csv", corrupt)
        with pytest.raises(ValidationError, match="negative"):
            io_csv.import_all(target, tmp_path)
    finally:
        source.close()
        target.close()


def test_import_bad_boolean_rejected(tmp_path):
    source = seeded_store()
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)

        def corrupt(rows):
            rows[1][_col(rows, "active")] = "7"
            return rows
        _rewrite_csv(tmp_path / "dentists.csv", corrupt)
        with pytest.raises(ValidationError, match="0 or 1"):
            io_csv.import_all(target, tmp_path)
    finally:
        source.close()
        target.close()


def test_import_wrong_field_count_rejected(tmp_path):
    source = seeded_store()
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)
        _rewrite_csv(tmp_path / "patients.csv",
                     lambda rows: rows + [["only-one-field"]])
        with pytest.raises(ValidationError, match="fields"):
            io_csv.import_all(target, tmp_path)
    finally:
        source.close()
        target.close()


def test_import_replace_failure_keeps_old_data(tmp_path):
    source = seeded_store()
    target = seeded_store()
    try:
        io_csv.export_all(source, tmp_path)

        def corrupt(rows):
            rows[1][_col(rows, "quantity")] = "lots"
            return rows
        _rewrite_csv(tmp_path / "supplies.csv", corrupt)
        before = all_rows(target)
        with pytest.raises(ValidationError):
            io_csv.import_all(target, tmp_path, replace=True)
        assert all_rows(target) == before
    finally:
        source.close()
        target.close()


def test_import_file_size_cap(tmp_path, monkeypatch):
    source = seeded_store()
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)
        monkeypatch.setattr(io_csv, "MAX_FILE_BYTES", 10)
        with pytest.raises(ValidationError, match="too large"):
            io_csv.import_all(target, tmp_path)
        assert all(v == 0 for v in table_counts(target).values())
    finally:
        source.close()
        target.close()


def test_import_row_cap(tmp_path, monkeypatch):
    source = seeded_store()
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)
        monkeypatch.setattr(io_csv, "MAX_ROWS_PER_TABLE", 1)
        with pytest.raises(ValidationError, match="more than"):
            io_csv.import_all(target, tmp_path)
    finally:
        source.close()
        target.close()


def test_import_tolerates_blank_lines(tmp_path):
    source = seeded_store()
    target = Store(":memory:")
    try:
        io_csv.export_all(source, tmp_path)
        with open(tmp_path / "patients.csv", "a", encoding="utf-8") as fh:
            fh.write("\n\n")
        counts = io_csv.import_all(target, tmp_path)
        assert counts["patients"] == table_counts(source)["patients"]
    finally:
        source.close()
        target.close()


def test_export_creates_directory(tmp_path):
    store = seeded_store()
    try:
        target = tmp_path / "deep" / "nested"
        io_csv.export_all(store, target)
        assert (target / "patients.csv").is_file()
    finally:
        store.close()
