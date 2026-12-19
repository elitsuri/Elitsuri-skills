"""CLI tests for RepairDesk Pro.

These drive ``repairdesk.cli.main`` in-process against a temporary
database file. Money expectations are hand-checked: labor 40.00 plus
two parts at 25.50 each is a 91.00 total; paying 50.00 leaves 41.00.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from repairdesk import __version__
from repairdesk.cli import format_money, main, parse_money

TODAY = dt.date.today()
TODAY_ISO = TODAY.isoformat()
PERIOD = TODAY.strftime("%Y-%m")


@pytest.fixture()
def db(tmp_path: Path) -> str:
    return str(tmp_path / "repairdesk.db")


def run(capsys, db: str, *args: str) -> tuple[int, str, str]:
    code = main(["--db", db, *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def run_ok(capsys, db: str, *args: str) -> str:
    code, out, err = run(capsys, db, *args)
    assert code == 0, f"{args} failed with {code}: {err}"
    return out


def extract_id(text: str) -> int:
    match = re.search(r"\bid[:= ]+(\d+)", text)
    assert match, f"no id found in output: {text!r}"
    return int(match.group(1))


# ---------------------------------------------------------------------------
# Money parser
# ---------------------------------------------------------------------------

def test_parse_money_accepts_decimals():
    assert parse_money("0") == 0
    assert parse_money("12") == 1200
    assert parse_money("12.5") == 1250
    assert parse_money("49.90") == 4990
    assert parse_money("0.01") == 1
    assert format_money(4990) == "49.90"
    assert format_money(1) == "0.01"
    assert format_money(-250) == "-2.50"


@pytest.mark.parametrize(
    "bad", ["", "-1", "-0.50", "+5", "1.234", "1,000.00", "abc", "1.", ".5",
            "1000000.01", "1e3", "12.34.56"]
)
def test_parse_money_rejects_bad_amounts(bad):
    with pytest.raises(Exception):
        parse_money(bad)


def test_version_is_1_0_0():
    assert __version__ == "1.0.0"


# ---------------------------------------------------------------------------
# init / demo / dashboard
# ---------------------------------------------------------------------------

def test_init_demo_dashboard(capsys, db):
    out = run_ok(capsys, db, "init")
    assert "initialized" in out

    run_ok(capsys, db, "demo")
    out = run_ok(capsys, db, "dashboard")
    assert out.strip()

    # --json is a global flag and goes before the command.
    code = main(["--db", db, "--json", "dashboard"])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    data = json.loads(captured.out)
    assert isinstance(data, dict) and data

    # Demo refuses to seed twice / over existing customers.
    code, out, err = run(capsys, db, "demo")
    assert code == 2
    assert err.strip()

    out = run_ok(capsys, db, "customer-list")
    assert "DEMO" in out
    out = run_ok(capsys, db, "overdue")
    assert out.strip()
    out = run_ok(capsys, db, "arrears")
    assert out.strip()
    out = run_ok(capsys, db, "workload")
    assert out.strip()
    out = run_ok(capsys, db, "part-low-stock")
    assert out.strip()
    out = run_ok(capsys, db, "report", "dashboard")
    assert "#" in out  # Markdown heading
    out = run_ok(capsys, db, "revenue", PERIOD)
    assert out.strip()
    out = run_ok(capsys, db, "turnaround", PERIOD)
    assert out.strip()


# ---------------------------------------------------------------------------
# Full ticket lifecycle
# ---------------------------------------------------------------------------

def test_full_ticket_lifecycle(capsys, db):
    run_ok(capsys, db, "init")

    customer_id = extract_id(run_ok(
        capsys, db, "customer-add", "Test Customer",
        "--email", "test.customer@example.invalid", "--phone", "555-0199",
    ))
    technician_id = extract_id(run_ok(
        capsys, db, "technician-add", "Test Technician",
        "--specialty", "phones", "--max-open-tickets", "5",
    ))
    device_id = extract_id(run_ok(
        capsys, db, "device-add", str(customer_id),
        "--kind", "phone", "--brand", "TestBrand", "--model", "Model One",
        "--serial", "TEST-SERIAL-001",
    ))
    part_id = extract_id(run_ok(
        capsys, db, "part-add", "TEST-SCR-001", "Test screen", "25.50",
        "--stock", "10", "--reorder-level", "2",
    ))

    ticket_id = extract_id(run_ok(
        capsys, db, "ticket-open", str(device_id), "Cracked screen",
        "--priority", "high", "--received-on", TODAY_ISO,
    ))
    run_ok(capsys, db, "ticket-assign", str(ticket_id), str(technician_id))
    run_ok(capsys, db, "ticket-status", str(ticket_id), "diagnosing")
    run_ok(capsys, db, "ticket-estimate", str(ticket_id), "100.00")
    run_ok(capsys, db, "ticket-status", str(ticket_id), "awaiting_approval")

    # Repair may not start before the estimate is approved.
    code, _, err = run(capsys, db, "ticket-status", str(ticket_id), "in_repair")
    assert code == 2 and err.strip()

    run_ok(capsys, db, "ticket-estimate-approve", str(ticket_id))
    run_ok(capsys, db, "ticket-status", str(ticket_id), "in_repair")
    run_ok(capsys, db, "ticket-labor", str(ticket_id), "40.00")
    run_ok(capsys, db, "ticket-part-add", str(ticket_id), str(part_id), "2")

    # Hand-check: labor 40.00 + 2 x 25.50 = 91.00 total, nothing paid yet.
    out = run_ok(capsys, db, "ticket-show", str(ticket_id))
    assert "91.00" in out
    assert "Cracked screen" in out

    run_ok(capsys, db, "ticket-status", str(ticket_id), "quality_check")
    run_ok(capsys, db, "ticket-status", str(ticket_id), "ready")
    run_ok(capsys, db, "ticket-pay", str(ticket_id), "50.00",
           "--paid-on", TODAY_ISO, "--method", "card", "--note", "deposit")

    # Balance after the deposit: 91.00 - 50.00 = 41.00.
    out = run_ok(capsys, db, "ticket-show", str(ticket_id))
    assert "41.00" in out
    out = run_ok(capsys, db, "arrears")
    assert str(ticket_id) in out

    run_ok(capsys, db, "ticket-pay", str(ticket_id), "41.00",
           "--paid-on", TODAY_ISO, "--method", "cash")
    run_ok(capsys, db, "ticket-status", str(ticket_id), "delivered",
           "--on", TODAY_ISO)

    out = run_ok(capsys, db, "ticket-list", "--status", "delivered")
    assert str(ticket_id) in out
    out = run_ok(capsys, db, "revenue", PERIOD)
    assert "91.00" in out or "9100" in out

    # Stock went 10 -> 8 after fitting two screens.
    out = run_ok(capsys, db, "part-list")
    assert re.search(r"\b8\b", out)
    run_ok(capsys, db, "part-restock", str(part_id), "5")

    # Warranty claim from the delivered ticket opens a new ticket.
    claim_out = run_ok(
        capsys, db, "ticket-warranty-claim", str(ticket_id),
        "--claim-on", TODAY_ISO, "--issue", "Screen flickers again",
    )
    claim_id = extract_id(claim_out)
    assert claim_id != ticket_id
    out = run_ok(capsys, db, "ticket-show", str(claim_id))
    assert "Warranty" in out

    # Lists and JSON output.
    code = main(["--db", db, "--json", "ticket-show", str(ticket_id)])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert json.loads(captured.out)
    for command in ("customer-list", "technician-list", "device-list",
                    "ticket-list", "dashboard", "workload"):
        assert run_ok(capsys, db, command).strip()


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

def test_error_exit_codes(capsys, db):
    run_ok(capsys, db, "init")

    # Unknown record.
    code, _, err = run(capsys, db, "ticket-show", "999999")
    assert code == 2 and err.strip()

    # Malformed money (argparse type error -> SystemExit 2).
    with pytest.raises(SystemExit) as excinfo:
        main(["--db", db, "part-add", "SKU-1", "Widget", "1.234"])
    assert excinfo.value.code == 2
    capsys.readouterr()

    with pytest.raises(SystemExit) as excinfo:
        main(["--db", db, "part-add", "SKU-1", "Widget", "-5.00"])
    assert excinfo.value.code == 2
    capsys.readouterr()

    # Malformed date and period.
    with pytest.raises(SystemExit) as excinfo:
        main(["--db", db, "overdue", "--as-of", "19-12-2026"])
    assert excinfo.value.code == 2
    capsys.readouterr()

    with pytest.raises(SystemExit) as excinfo:
        main(["--db", db, "revenue", "2026-13"])
    assert excinfo.value.code == 2
    capsys.readouterr()

    # No command at all.
    code = main(["--db", db])
    capsys.readouterr()
    assert code == 2

    # Missing import file.
    code, _, err = run(capsys, db, "import", "customers", "/no/such/file.csv")
    assert code == 2 and err.strip()


def test_illegal_transition_and_archive_guards(capsys, db):
    run_ok(capsys, db, "init")
    customer_id = extract_id(run_ok(capsys, db, "customer-add", "Guard Customer"))
    device_id = extract_id(run_ok(
        capsys, db, "device-add", str(customer_id),
        "--kind", "laptop", "--brand", "TestBrand", "--model", "Model Two",
    ))
    ticket_id = extract_id(run_ok(
        capsys, db, "ticket-open", str(device_id), "Will not boot",
    ))

    # received -> delivered is not an allowed transition.
    code, _, err = run(capsys, db, "ticket-status", str(ticket_id), "delivered")
    assert code == 2 and err.strip()

    # Customer/device with an open ticket cannot be archived.
    code, _, err = run(capsys, db, "customer-archive", str(customer_id))
    assert code == 2 and err.strip()
    code, _, err = run(capsys, db, "device-archive", str(device_id))
    assert code == 2 and err.strip()

    # Cancelling frees them for archiving.
    run_ok(capsys, db, "ticket-status", str(ticket_id), "cancelled")
    run_ok(capsys, db, "device-archive", str(device_id))
    run_ok(capsys, db, "customer-archive", str(customer_id))
    out = run_ok(capsys, db, "customer-list")
    assert "Guard Customer" not in out
    out = run_ok(capsys, db, "customer-list", "--include-archived")
    assert "Guard Customer" in out


# ---------------------------------------------------------------------------
# CSV export / import round trip
# ---------------------------------------------------------------------------

def test_export_import_round_trip(capsys, db, tmp_path):
    run_ok(capsys, db, "init")
    run_ok(capsys, db, "customer-add", "Round Trip Customer",
           "--email", "round.trip@example.invalid", "--phone", "555-0111")
    run_ok(capsys, db, "part-add", "RT-PART-001", "Round trip part", "9.99",
           "--stock", "3", "--reorder-level", "1")

    customers_csv = run_ok(capsys, db, "export", "customers")
    assert "Round Trip Customer" in customers_csv
    assert "round.trip@example.invalid" in customers_csv

    export_file = tmp_path / "parts.csv"
    run_ok(capsys, db, "export", "parts", "--out", str(export_file))
    assert "RT-PART-001" in export_file.read_text(encoding="utf-8")

    other_db = str(tmp_path / "other.db")
    run_ok(capsys, other_db, "init")
    import_file = tmp_path / "customers.csv"
    import_file.write_text(customers_csv, encoding="utf-8")
    run_ok(capsys, other_db, "import", "customers", str(import_file))
    out = run_ok(capsys, other_db, "customer-list")
    assert "Round Trip Customer" in out

    run_ok(capsys, other_db, "import", "parts", str(export_file))
    out = run_ok(capsys, other_db, "part-list")
    assert "RT-PART-001" in out


# ---------------------------------------------------------------------------
# Module entry point
# ---------------------------------------------------------------------------

def test_module_entry_point(tmp_path):
    db = str(tmp_path / "entry.db")
    env = {"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    import os

    full_env = {**os.environ, **env}
    result = subprocess.run(
        [sys.executable, "-m", "repairdesk", "--db", db, "init"],
        capture_output=True, text=True, env=full_env, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    result = subprocess.run(
        [sys.executable, "-m", "repairdesk", "--version"],
        capture_output=True, text=True, env=full_env, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "1.0.0" in result.stdout
