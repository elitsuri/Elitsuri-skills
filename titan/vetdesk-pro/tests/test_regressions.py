"""Regression tests for the independent-review NO-GO findings.

Each test names the finding it covers (H1-H3, M1-M8, LOW). These tests
assert the fixed behavior; they do not weaken the original suite.
"""

import datetime
import http.client
import io
import json
import socket
import sqlite3
import threading
from unittest import mock

import pytest

from vetdesk import domain, io_csv, reports, services, web
from vetdesk.cli import main
from vetdesk.errors import ConflictError, ValidationError
from vetdesk.store import Store

TOKEN = "regression-token-123456"
TODAY = datetime.date.today().isoformat()


@pytest.fixture()
def store():
    with Store(":memory:") as s:
        yield s


@pytest.fixture()
def clinic(store):
    owner = services.add_owner(store, "Owner One")
    pet = services.add_pet(store, owner["id"], "Rex", "dog",
                           microchip="CHIP-1")
    vet = services.add_staff(store, "Vet One", "vet")
    return {"owner": owner, "pet": pet, "vet": vet}


def run_cli(db, *argv):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
        code = main(["--db", str(db), *argv])
    return code, out.getvalue(), err.getvalue()


# ---------------------------------------------------------------------------
# Web server fixture / helpers
# ---------------------------------------------------------------------------

@pytest.fixture()
def server(tmp_path):
    db = str(tmp_path / "vetdesk.db")
    with Store(db) as s:
        services.seed_demo(s)
    srv = web.make_server(db, host="127.0.0.1", port=0, token=TOKEN)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()
    thread.join(timeout=5)


@pytest.fixture()
def port(server):
    return server.server_address[1]


def request(port, method, path, body=None, headers=None, auth=True):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    hdrs = dict(headers or {})
    if auth:
        hdrs.setdefault("Authorization", f"Bearer {TOKEN}")
    if isinstance(body, dict):
        body = json.dumps(body)
        hdrs.setdefault("Content-Type", "application/json")
    conn.request(method, path, body=body, headers=hdrs)
    resp = conn.getresponse()
    data = resp.read().decode("utf-8", "replace")
    result = (resp.status, resp.getheaders(), data)
    conn.close()
    return result


def raw_request(port, text):
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(text.encode("latin-1"))
        chunks = []
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
    return b"".join(chunks).decode("latin-1", "replace")


PAYMENT = {"pet_id": 1, "amount_cents": 100, "method": "cash",
           "paid_date": TODAY, "note": "regression"}


# ---------------------------------------------------------------------------
# H1: CLI serve token resolution
# ---------------------------------------------------------------------------

def test_h1_cli_serve_passes_none_so_env_token_is_used(tmp_path, monkeypatch):
    monkeypatch.setenv("VETDESK_TOKEN", "env-token-1234567890")
    with mock.patch("vetdesk.web.serve") as serve:
        code, out, _ = run_cli(tmp_path / "x.db", "serve")
    assert code == 0
    serve.assert_called_once_with(
        str(tmp_path / "x.db"), "127.0.0.1", 8765, None)
    assert "env-token-1234567890" not in out


def test_h1_cli_serve_explicit_token_not_printed(tmp_path):
    with mock.patch("vetdesk.web.serve") as serve:
        code, out, _ = run_cli(tmp_path / "x.db", "serve",
                               "--token", "explicit-token-123456")
    assert code == 0
    serve.assert_called_once_with(
        str(tmp_path / "x.db"), "127.0.0.1", 8765, "explicit-token-123456")
    assert "explicit-token-123456" not in out


def test_h1_env_token_authenticates(tmp_path, monkeypatch):
    monkeypatch.setenv("VETDESK_TOKEN", "env-token-1234567890")
    srv = web.make_server(str(tmp_path / "x.db"), port=0, token=None)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        p = srv.server_address[1]
        status, _, _ = request(
            p, "GET", "/api/dashboard", auth=False,
            headers={"Authorization": "Bearer env-token-1234567890"})
        assert status == 200
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def test_h1_m4_short_configured_token_warns(tmp_path, capsys, monkeypatch):
    srv = web.make_server(str(tmp_path / "x.db"), port=0, token="short")
    srv.server_close()
    assert "shorter than 16" in capsys.readouterr().err
    monkeypatch.setenv("VETDESK_TOKEN", "tiny")
    srv = web.make_server(str(tmp_path / "y.db"), port=0, token=None)
    srv.server_close()
    assert "shorter than 16" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# H2: POST CSRF / Content-Type
# ---------------------------------------------------------------------------

def test_h2_cookie_only_post_403(port):
    status, _, _ = request(
        port, "POST", "/api/payments", body=PAYMENT,
        headers={"Cookie": f"vetdesk_token={TOKEN}"}, auth=False)
    assert status == 403


def test_h2_cookie_plus_header_and_json_201(port):
    status, _, _ = request(
        port, "POST", "/api/payments", body=PAYMENT,
        headers={"Cookie": f"vetdesk_token={TOKEN}",
                 "X-VetDesk-Request": "1"}, auth=False)
    assert status == 201


def test_h2_post_requires_json_content_type_415(port):
    for headers in ({"X-VetDesk-Request": "1",
                     "Content-Type": "text/plain"},
                    {"X-VetDesk-Request": "1"}):
        status, _, _ = request(
            port, "POST", "/api/payments", body=json.dumps(PAYMENT),
            headers=headers)
        assert status == 415
    # A charset parameter is fine.
    status, _, _ = request(
        port, "POST", "/api/payments", body=json.dumps(PAYMENT),
        headers={"X-VetDesk-Request": "1",
                 "Content-Type": "application/json; charset=utf-8"})
    assert status == 201


# ---------------------------------------------------------------------------
# H3: races and unique indexes
# ---------------------------------------------------------------------------

def test_h3_concurrent_microchip_inserts_one_success(tmp_path):
    db = str(tmp_path / "race.db")
    with Store(db) as s:
        owner_id = services.add_owner(s, "Owner")["id"]
    barrier = threading.Barrier(8)
    results = []

    def worker(n):
        with Store(db) as s:
            barrier.wait(timeout=10)
            try:
                services.add_pet(s, owner_id, f"Pet {n}", "dog",
                                 microchip="RACE-CHIP")
                results.append("ok")
            except ConflictError:
                results.append("conflict")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert results.count("ok") == 1
    assert results.count("conflict") == 7


def test_h3_concurrent_supply_name_inserts_one_success(tmp_path):
    db = str(tmp_path / "race2.db")
    with Store(db):
        pass
    barrier = threading.Barrier(6)
    results = []

    def worker(n):
        with Store(db) as s:
            barrier.wait(timeout=10)
            try:
                services.add_supply(s, "Bandage" if n % 2 else "BANDAGE")
                results.append("ok")
            except ConflictError:
                results.append("conflict")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert results.count("ok") == 1
    assert results.count("conflict") == 5


def test_h3_unique_indexes_exist(store):
    rows = store.conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='index'"
    ).fetchall()
    by_name = {r[0]: (r[1] or "") for r in rows}
    assert "CREATE UNIQUE" in by_name["idx_pets_microchip_unique"].upper()
    assert "CREATE UNIQUE" in by_name["idx_supplies_name_nocase_unique"].upper()


def test_h3_existing_duplicates_fall_back_without_crash(tmp_path):
    db = str(tmp_path / "legacy.db")
    with Store(db) as s:
        owner = services.add_owner(s, "Owner")
        services.add_pet(s, owner["id"], "One", "dog", microchip="DUP")
        services.add_supply(s, "Bandage")
        # Simulate a pre-index database that already contains duplicates.
        s.conn.execute("DROP INDEX idx_pets_microchip_unique")
        s.conn.execute("DROP INDEX idx_supplies_name_nocase_unique")
        s.conn.execute(
            "INSERT INTO pets (owner_id, name, microchip, status)"
            " VALUES (?, 'Two', 'DUP', 'active')", (owner["id"],))
        s.conn.execute("INSERT INTO supplies (name) VALUES ('bandage')")
    with Store(db) as s:  # must not crash on index creation
        rows = s.conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='index'"
            " AND name LIKE '%unique%'").fetchall()
        assert len(rows) == 2
        assert all("CREATE UNIQUE" not in (r[1] or "").upper() for r in rows)
        # Transactional service checks still reject new duplicates.
        with pytest.raises(ConflictError):
            services.add_supply(s, "BANDAGE")


def test_h3_double_status_transition_and_void_conflict(store, clinic):
    appt = services.book_appointment(
        store, clinic["pet"]["id"], clinic["vet"]["id"],
        "2030-01-01T09:00", "2030-01-01T09:30")
    services.set_appointment_status(store, appt["id"], "cancelled")
    with pytest.raises(ConflictError):
        services.set_appointment_status(store, appt["id"], "cancelled")
    charge = services.add_charge(
        store, clinic["pet"]["id"], "Checkup", 1, 1000, TODAY)
    services.void_charge(store, charge["id"])
    with pytest.raises(ConflictError):
        services.void_charge(store, charge["id"])


# ---------------------------------------------------------------------------
# M1: CSV import status/archived/dedup/exit code
# ---------------------------------------------------------------------------

def test_m1_import_honors_owner_archived_and_pet_status(store):
    result = io_csv.import_csv(store, "owners", io.StringIO(
        "name,archived\nGone Owner,1\nLive Owner,0\n"))
    assert result == {"imported": 2, "errors": []}
    owners = {o["name"]: o for o in store.list_owners(include_archived=True)}
    assert owners["Gone Owner"]["archived"] == 1
    assert owners["Live Owner"]["archived"] == 0
    gone_id = owners["Gone Owner"]["id"]
    result = io_csv.import_csv(store, "pets", io.StringIO(
        "owner_id,name,species,status,microchip\n"
        f"{gone_id},Old Pet,dog,deceased,CHIP-OLD\n"
        f"{gone_id},Filed Pet,cat,archived,CHIP-FILED\n"))
    assert result == {"imported": 2, "errors": []}
    statuses = {p["name"]: p["status"] for p in store.list_pets()}
    assert statuses == {"Old Pet": "deceased", "Filed Pet": "archived"}


def test_m1_import_pet_microchip_dedup(store, clinic):
    text = ("owner_id,name,species,microchip\n"
            f"{clinic['owner']['id']},Copy,dog,CHIP-1\n")
    result = io_csv.import_csv(store, "pets", io.StringIO(text))
    assert result["imported"] == 0
    assert len(result["errors"]) == 1
    assert "duplicate microchip" in result["errors"][0]["error"]
    assert len(store.list_pets()) == 1


def test_m1_import_payment_dedup_double_import(store, clinic):
    text = ("pet_id,amount,method,paid_date,note\n"
            f"{clinic['pet']['id']},10.00,cash,{TODAY},Paid\n")
    first = io_csv.import_csv(store, "payments", io.StringIO(text))
    second = io_csv.import_csv(store, "payments", io.StringIO(text))
    assert first == {"imported": 1, "errors": []}
    assert second["imported"] == 0
    assert "duplicate payment skipped" in second["errors"][0]["error"]
    assert len(store.list_payments()) == 1


def test_m1_cli_import_row_errors_exit_2(tmp_path):
    db = tmp_path / "x.db"
    code, _, _ = run_cli(db, "owner", "add", "--name", "Owner")
    assert code == 0
    path = tmp_path / "pets.csv"
    path.write_text("owner_id,name,species\n1,Good,dog\n1,Bad,dragon\n",
                    encoding="utf-8")
    code, out, _ = run_cli(db, "--json", "import", "pets", str(path))
    assert code == 2
    result = json.loads(out)
    assert result["imported"] == 1
    assert len(result["errors"]) == 1


# ---------------------------------------------------------------------------
# M2: bounds instead of crashes
# ---------------------------------------------------------------------------

def test_m2_adjust_stock_delta_bound(store):
    supply = services.add_supply(store, "Syringe", stock_qty=10)
    with pytest.raises(ValidationError):
        services.adjust_stock(store, supply["id"], 10**9 + 1)
    with pytest.raises(ValidationError):
        services.adjust_stock(store, supply["id"], -(10**9) - 1)


def test_m2_parse_money_length_cap():
    with pytest.raises(ValidationError):
        domain.parse_money_to_cents("9" * 10000)
    with pytest.raises(ValidationError):
        domain.parse_money_to_cents("9" * 16 + ".00")


def test_m2_vaccination_due_within_days_bound(store):
    with pytest.raises(ValidationError):
        reports.vaccination_due(store, TODAY, within_days=3651)
    assert reports.vaccination_due(store, TODAY, within_days=3650) == []


def test_m2_dashboard_and_revenue_date_overflow(store):
    assert reports.dashboard(store, "9999-12-31")["today"] == "9999-12-31"
    assert reports.dashboard(store, "0001-01-01")["today"] == "0001-01-01"
    assert reports.vaccination_due(store, "9999-12-31", within_days=3650) == []
    data = reports.revenue(store, "9999-12-30", "9999-12-31")
    assert len(data["by_day"]) == 2


def test_m2_cli_duration_bound(tmp_path):
    db = tmp_path / "x.db"
    run_cli(db, "owner", "add", "--name", "Owner")
    run_cli(db, "pet", "add", "--owner", "1", "--name", "Rex",
            "--species", "dog")
    run_cli(db, "staff", "add", "--name", "Vet", "--role", "vet")
    code, _, err = run_cli(
        db, "appointment", "book", "--pet", "1", "--vet", "1",
        "--starts-at", "2030-01-01T09:00", "--duration-minutes", "481")
    assert code == 2
    assert "duration" in err


def test_m2_io_csv_bad_csv_and_bad_utf8(store):
    with pytest.raises(ValidationError):
        io_csv.import_csv(store, "owners",
                      io.StringIO("name\n" + "x" * 200000 + "\n"))
    with pytest.raises(ValidationError):
        io_csv.import_csv(store, "owners", io.BytesIO(b"name\n\xff\xfe\n"))


def test_m2_cli_import_bad_utf8_exit_2(tmp_path):
    path = tmp_path / "bad.csv"
    path.write_bytes(b"name\n\xff\xfe\n")
    code, _, _ = run_cli(tmp_path / "x.db", "import", "owners", str(path))
    assert code == 2


# ---------------------------------------------------------------------------
# M3: streaming import
# ---------------------------------------------------------------------------

def test_m3_non_seekable_row_limit_aborts_without_consuming_all(store):
    consumed = 0

    def gen():
        nonlocal consumed
        yield "name\n"
        for i in range(io_csv.MAX_IMPORT_ROWS + 5000):
            consumed += 1
            yield f"Owner {i}\n"

    with pytest.raises(ValidationError):
        io_csv.import_csv(store, "owners", gen())
    assert consumed <= io_csv.MAX_IMPORT_ROWS + 1


def test_m3_seekable_oversized_imports_nothing(store):
    rows = "name\n" + "".join(
        f"Owner {i}\n" for i in range(io_csv.MAX_IMPORT_ROWS + 1))
    with pytest.raises(ValidationError):
        io_csv.import_csv(store, "owners", io.StringIO(rows))
    assert store.list_owners(include_archived=True) == []


def test_m3_non_seekable_byte_cap(store):
    def gen():
        yield "name\n"
        yield "x" * (io_csv.MAX_IMPORT_BYTES + 1) + "\n"
        yield "never reached\n"

    with pytest.raises(ValidationError):
        io_csv.import_csv(store, "owners", gen())


# ---------------------------------------------------------------------------
# M4/M5: web robustness
# ---------------------------------------------------------------------------

def test_m4_non_ascii_token_401_not_500(port):
    status, _, _ = request(
        port, "GET", "/", auth=False,
        headers={"Authorization": "Bearer café-token-123456"})
    assert status == 401


def test_m5_duplicate_content_length_and_transfer_encoding_400(port):
    body = json.dumps(PAYMENT)
    response = raw_request(port, (
        "POST /api/payments HTTP/1.1\r\nHost: 127.0.0.1\r\n"
        f"Authorization: Bearer {TOKEN}\r\n"
        "X-VetDesk-Request: 1\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\nContent-Length: {len(body)}\r\n"
        f"\r\n{body}"))
    assert " 400 " in response.splitlines()[0]
    response = raw_request(port, (
        "POST /api/payments HTTP/1.1\r\nHost: 127.0.0.1\r\n"
        f"Authorization: Bearer {TOKEN}\r\n"
        "X-VetDesk-Request: 1\r\nContent-Type: application/json\r\n"
        "Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n"))
    assert " 400 " in response.splitlines()[0]


def test_m5_error_response_closes_connection(port):
    status, headers, _ = request(port, "GET", "/", auth=False)
    assert status == 401
    assert ("Connection", "close") in headers


def test_m5_handler_timeout(server):
    assert server.RequestHandlerClass.timeout == 30


# ---------------------------------------------------------------------------
# M6: deceased/archived pets, archived owner in web, CLI balance
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("status", ["deceased", "archived"])
def test_m6_visit_and_vaccination_reject_inactive_pet(store, clinic, status):
    services.set_pet_status(store, clinic["pet"]["id"], status)
    with pytest.raises(ConflictError):
        services.record_visit(store, clinic["pet"]["id"], TODAY)
    with pytest.raises(ConflictError):
        services.record_vaccination(store, clinic["pet"]["id"], "rabies",
                                    TODAY)
    # Charges and payments remain allowed so balances can settle.
    services.add_charge(store, clinic["pet"]["id"], "Final bill", 1, 500,
                        TODAY)
    services.record_payment(store, clinic["pet"]["id"], 500, "cash", TODAY)
    assert store.pet_balance_cents(clinic["pet"]["id"]) == 0


def test_m6_web_pets_shows_archived_owner(tmp_path):
    db = str(tmp_path / "x.db")
    with Store(db) as s:
        owner = services.add_owner(s, "Archived Owner Name")
        services.add_pet(s, owner["id"], "Rex", "dog")
        services.archive_owner(s, owner["id"])
    srv = web.make_server(db, port=0, token=TOKEN)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        status, _, body = request(srv.server_address[1], "GET", "/pets")
        assert status == 200
        assert "Archived Owner Name" in body
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def test_m6_cli_balance_nonexistent_pet_exit_2(tmp_path):
    code, _, err = run_cli(tmp_path / "x.db", "balance", "--pet", "999")
    assert code == 2
    assert "not found" in err


# ---------------------------------------------------------------------------
# M7: control characters
# ---------------------------------------------------------------------------

def test_m7_control_characters_rejected():
    with pytest.raises(ValidationError):
        domain.validate_text("Rex\x1b[31m", "name")
    with pytest.raises(ValidationError):
        domain.validate_text("two\nlines", "name")
    with pytest.raises(ValidationError):
        domain.validate_text("tab\there", "name")
    with pytest.raises(ValidationError):
        domain.validate_text("bad\x85char", "name")
    # Notes-length fields allow newline and tab, nothing else.
    assert domain.validate_text(
        "line one\nline\ttwo", "notes", max_len=domain.MAX_NOTES)
    with pytest.raises(ValidationError):
        domain.validate_text("esc\x1b", "notes", max_len=domain.MAX_NOTES)


# ---------------------------------------------------------------------------
# M8: seed atomicity
# ---------------------------------------------------------------------------

def test_m8_seed_demo_is_transactional(store):
    with mock.patch.object(services, "add_supply",
                           side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError):
            services.seed_demo(store, base_date=TODAY)
    assert store.list_owners(include_archived=True) == []
    assert store.list_pets() == []


# ---------------------------------------------------------------------------
# LOW findings
# ---------------------------------------------------------------------------

def test_low_validate_datetime_zero_pads_year():
    assert domain.validate_datetime("0099-01-02T03:04", "starts_at") == \
        "0099-01-02T03:04"
    assert domain.validate_datetime(
        datetime.datetime(99, 1, 2, 3, 4), "starts_at") == \
        "0099-01-02T03:04"
    assert domain.validate_date("0099-01-02", "date") == "0099-01-02"


def test_low_dashboard_status_counts(store, clinic):
    pet_id, vet_id = clinic["pet"]["id"], clinic["vet"]["id"]

    def book(day, start, end):
        return services.book_appointment(
            store, pet_id, vet_id, f"{day}T{start}", f"{day}T{end}")

    today = "2026-06-15"
    book(today, "09:00", "09:30")                       # scheduled today
    done = book(today, "10:00", "10:30")
    for status in ("checked_in", "in_progress", "completed"):
        services.set_appointment_status(store, done["id"], status)
    missed = book(today, "11:00", "11:30")
    services.set_appointment_status(store, missed["id"], "no_show")
    future_missed = book("2026-06-16", "09:00", "09:30")
    services.set_appointment_status(store, future_missed["id"], "no_show")
    future_done = book("2026-06-16", "10:00", "10:30")
    for status in ("checked_in", "in_progress", "completed"):
        services.set_appointment_status(store, future_done["id"], status)
    book("2026-06-16", "11:00", "11:30")                # scheduled future
    data = reports.dashboard(store, today)
    assert data["appointments_today"] == 2      # scheduled + completed
    assert data["appointments_upcoming_7d"] == 1  # active statuses only


def test_low_csv_quote_formula_round_trip(store):
    assert domain.csv_safe_cell("'=cmd") == "''=cmd"
    assert domain.csv_safe_cell("'+cmd") == "''+cmd"
    services.add_owner(store, name="'=cmd", notes="'@SUM(A1)")
    buffer = io.StringIO()
    io_csv.export_csv(store, "owners", buffer)
    assert "''=cmd" in buffer.getvalue()
    with Store(":memory:") as fresh:
        result = io_csv.import_csv(
            fresh, "owners", io.StringIO(buffer.getvalue()))
        assert result["errors"] == []
        owner = fresh.list_owners()[0]
        assert owner["name"] == "'=cmd"
        assert owner["notes"] == "'@SUM(A1)"


def test_low_future_birth_date_rejected(store, clinic):
    future = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
    with pytest.raises(ValidationError):
        services.add_pet(store, clinic["owner"]["id"], "Future", "dog",
                         birth_date=future)
    with pytest.raises(ValidationError):
        services.update_pet(store, clinic["pet"]["id"], birth_date=future)
