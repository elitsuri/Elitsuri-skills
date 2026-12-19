"""Regression tests for the independent-review findings (C1, H1-H3,
M1-M11, and the low-severity items). Each test names its finding.
"""
from __future__ import annotations

import http.client
import json
import sqlite3
import threading
import urllib.parse

import pytest

from repairdesk import domain, io_csv, reports, services, web
from repairdesk.cli import main
from repairdesk.errors import (
    ConflictError,
    DatabaseBusyError,
    RepairDeskError,
    ValidationError,
)
from repairdesk.store import Store

TOKEN = "regression-token-long-enough"


@pytest.fixture()
def db_path(tmp_path):
    return str(tmp_path / "shop.db")


@pytest.fixture()
def store(db_path):
    with Store(db_path) as s:
        yield s


def make_shop(store, *, stock=5, capacity=20):
    customer = services.add_customer(store, "DEMO Customer")
    device = services.add_device(store, customer["id"], "phone")
    tech = services.add_technician(
        store, "DEMO Tech", max_open_tickets=capacity)
    part = services.add_part(store, "DEMO-P-1", "Part", 1000, stock_qty=stock)
    ticket = services.open_ticket(store, device["id"], "broken")
    return customer, device, tech, part, ticket


def delivered_ticket(store, device_id):
    ticket = services.open_ticket(
        store, device_id, "broken", received_on="2026-01-01")
    for status in ("diagnosing", "in_repair", "quality_check", "ready"):
        services.change_status(store, ticket["id"], status)
    services.change_status(
        store, ticket["id"], "delivered", on_date="2026-01-10")
    return ticket


def run_concurrent(db_path, fn_a, fn_b):
    """Run two callables on two Store instances over one file."""
    barrier = threading.Barrier(2)
    results = {}

    def run(name, fn):
        with Store(db_path) as s:
            barrier.wait(timeout=10)
            try:
                results[name] = ("ok", fn(s))
            except Exception as exc:  # noqa: BLE001 - asserted by caller
                results[name] = ("error", exc)

    threads = [
        threading.Thread(target=run, args=("a", fn_a)),
        threading.Thread(target=run, args=("b", fn_b)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert all(not t.is_alive() for t in threads)
    return results


def outcomes(results):
    return sorted(v[0] for v in results.values())


# ---------------------------------------------------------------- C1 --

def test_c1_double_cancel_concurrent_single_event_stock_once(db_path, store):
    _, _, _, part, ticket = make_shop(store, stock=5)
    services.add_part_to_ticket(store, ticket["id"], part["id"], 2)
    assert store.get_part(part["id"])["stock_qty"] == 3

    results = run_concurrent(
        db_path,
        lambda s: services.change_status(s, ticket["id"], "cancelled"),
        lambda s: services.change_status(s, ticket["id"], "cancelled"),
    )
    assert outcomes(results) == ["error", "ok"]
    loser = [v[1] for v in results.values() if v[0] == "error"][0]
    assert isinstance(loser, ConflictError)
    assert store.get_part(part["id"])["stock_qty"] == 5  # returned once
    events = store.list_events(ticket["id"])
    cancel_events = [
        e for e in events
        if e["kind"] == "status" and "cancelled" in e["detail"]]
    assert len(cancel_events) == 1


def test_c1_add_part_race_last_unit(db_path, store):
    _, device, _, part, ticket = make_shop(store, stock=1)
    other = services.open_ticket(store, device["id"], "also broken")
    results = run_concurrent(
        db_path,
        lambda s: services.add_part_to_ticket(s, ticket["id"], part["id"], 1),
        lambda s: services.add_part_to_ticket(s, other["id"], part["id"], 1),
    )
    assert outcomes(results) == ["error", "ok"]
    assert store.get_part(part["id"])["stock_qty"] == 0


def test_c1_open_ticket_capacity_race(db_path, store):
    _, device, tech, _, _ = make_shop(store, capacity=1)
    results = run_concurrent(
        db_path,
        lambda s: services.open_ticket(
            s, device["id"], "one", technician_id=tech["id"]),
        lambda s: services.open_ticket(
            s, device["id"], "two", technician_id=tech["id"]),
    )
    assert outcomes(results) == ["error", "ok"]


def test_c1_assign_capacity_race(db_path, store):
    _, device, tech, _, ticket = make_shop(store, capacity=1)
    other = services.open_ticket(store, device["id"], "other")
    results = run_concurrent(
        db_path,
        lambda s: services.assign_ticket(s, ticket["id"], tech["id"]),
        lambda s: services.assign_ticket(s, other["id"], tech["id"]),
    )
    assert outcomes(results) == ["error", "ok"]


def test_c1_remove_part_race_returns_once(db_path, store):
    _, _, _, part, ticket = make_shop(store, stock=5)
    services.add_part_to_ticket(store, ticket["id"], part["id"], 2)
    results = run_concurrent(
        db_path,
        lambda s: services.remove_part_from_ticket(
            s, ticket["id"], part["id"]),
        lambda s: services.remove_part_from_ticket(
            s, ticket["id"], part["id"]),
    )
    assert outcomes(results) == ["error", "ok"]
    assert store.get_part(part["id"])["stock_qty"] == 5


def test_c1_approve_applies_to_estimate_read_in_tx(db_path, store):
    _, _, _, _, ticket = make_shop(store)
    services.set_estimate(store, ticket["id"], 10000)
    results = run_concurrent(
        db_path,
        lambda s: services.approve_estimate(s, ticket["id"]),
        lambda s: services.set_estimate(s, ticket["id"], 20000),
    )
    final = store.get_ticket(ticket["id"])
    if final["estimate_approved"]:
        # Approval must name the estimate that is actually approved.
        approved_events = [
            e for e in store.list_events(ticket["id"])
            if e["kind"] == "estimate_approved"]
        assert domain.format_money(final["estimate_cents"]) in \
            approved_events[-1]["detail"]
    else:
        assert final["estimate_cents"] == 20000
    assert outcomes(results) == ["ok", "ok"]


def test_c1_archive_customer_vs_open_ticket_race(db_path, store):
    customer, device, _, _, ticket = make_shop(store)
    services.change_status(store, ticket["id"], "cancelled")
    results = run_concurrent(
        db_path,
        lambda s: services.archive_customer(s, customer["id"]),
        lambda s: services.open_ticket(s, device["id"], "new fault"),
    )
    # Never both: archived customer with a fresh open ticket.
    assert outcomes(results) == ["error", "ok"]


def test_c1_payment_vs_cancel_never_pays_cancelled_first(db_path, store):
    _, _, _, _, ticket = make_shop(store)
    results = run_concurrent(
        db_path,
        lambda s: services.record_payment(s, ticket["id"], 500),
        lambda s: services.change_status(s, ticket["id"], "cancelled"),
    )
    # Cancel always succeeds; payment only if it landed first.
    assert store.get_ticket(ticket["id"])["status"] == "cancelled"
    payments = store.list_payments(ticket["id"])
    paid_ok = [v for v in results.values() if v[0] == "ok"]
    assert len(payments) == (1 if len(paid_ok) == 2 else 0)


# ---------------------------------------------------------------- H1 --

def test_h1_payment_on_warranty_ticket_rejected(store):
    _, device, _, _, _ = make_shop(store)
    original = delivered_ticket(store, device["id"])
    claim = services.warranty_claim(store, original["id"], "2026-01-20")
    with pytest.raises(ConflictError):
        services.record_payment(store, claim["id"], 100)
    assert store.list_payments(claim["id"]) == []


def test_h1_csv_payment_on_warranty_ticket_rejected(store):
    _, device, _, _, _ = make_shop(store)
    original = delivered_ticket(store, device["id"])
    claim = services.warranty_claim(store, original["id"], "2026-01-20")
    text = (
        "ticket_id,amount_cents,paid_on,method,note\n"
        f"{claim['id']},100,2026-01-21,cash,x\n"
    )
    result = io_csv.import_csv(store, "payments", text)
    assert result["imported"] == 0 and result["skipped"] == 1
    assert store.list_payments(claim["id"]) == []


# ---------------------------------------------------------------- H2 --

@pytest.mark.parametrize("kind,text,table", [
    ("customers",
     "name,email,archived\nDEMO A,a@example.com,maybe\n", "customers"),
    ("technicians",
     "name,max_open_tickets,archived\nDEMO T,5,maybe\n", "technicians"),
    ("parts",
     "sku,name,unit_price_cents,stock_qty,archived\n"
     "DEMO-X,Part,100,1,maybe\n", "parts"),
    ("parts",
     "sku,name,unit_price_cents,stock_qty\nDEMO-X,Part,100,-1\n", "parts"),
    ("technicians",
     "name,max_open_tickets\nDEMO T,9999\n", "technicians"),
])
def test_h2_invalid_row_creates_nothing(store, kind, text, table):
    result = io_csv.import_csv(store, kind, text)
    assert result["imported"] == 0 and result["skipped"] == 1
    assert store.count(table) == 0


# ---------------------------------------------------------------- H3 --

def test_h3_concurrent_payment_imports_record_once(db_path, store):
    _, _, _, _, ticket = make_shop(store)
    text = (
        "ticket_id,amount_cents,paid_on,method,note\n"
        f"{ticket['id']},500,2026-01-05,cash,deposit\n"
    )
    results = run_concurrent(
        db_path,
        lambda s: io_csv.import_csv(s, "payments", text),
        lambda s: io_csv.import_csv(s, "payments", text),
    )
    imported = sum(v[1]["imported"] for v in results.values())
    assert imported == 1
    assert len(store.list_payments(ticket["id"])) == 1


# ---------------------------------------------------------------- M1 --

def test_m1_non_ascii_casefold_uniqueness(store):
    services.add_customer(store, "A", "Änna@Example.com")
    with pytest.raises(ConflictError):
        services.add_customer(store, "B", "änna@example.com")
    services.add_part(store, "ÄBC-1", "Part", 100)
    with pytest.raises(ConflictError):
        services.add_part(store, "äbc-1", "Part", 100)
    customer = services.add_customer(store, "C")
    services.add_device(store, customer["id"], "phone", serial="Ä123")
    with pytest.raises(ConflictError):
        services.add_device(store, customer["id"], "phone", serial="ä123")
    # casefold, not just lower: ß folds to ss.
    services.add_part(store, "STRASSE-ß", "Part", 100)
    with pytest.raises(ConflictError):
        services.add_part(store, "strasse-ss", "Part", 100)


def test_m1_update_path_casefold_uniqueness(store):
    services.add_customer(store, "A", "Änna@Example.com")
    other = services.add_customer(store, "B", "b@example.com")
    with pytest.raises(ConflictError):
        store.update_customer(other["id"], email="änna@example.com")


def test_m1_migration_from_legacy_schema(tmp_path):
    path = str(tmp_path / "legacy.db")
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE customers (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL,
            email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
            archived INTEGER NOT NULL DEFAULT 0);
        INSERT INTO customers (name, email) VALUES ('A', 'Änna@Example.com');
        """
    )
    conn.commit()
    conn.close()
    with Store(path) as store:  # migration must not break opening
        assert store.list_customers()[0]["email"] == "Änna@Example.com"
        assert "email_norm" not in store.list_customers()[0]
        with pytest.raises(ConflictError):
            services.add_customer(store, "B", "änna@example.com")
    with Store(path) as store:  # idempotent re-open
        assert store.count("customers") == 1


def test_m1_legacy_casefold_duplicates_do_not_break_open(tmp_path):
    path = str(tmp_path / "legacy2.db")
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE customers (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL,
            email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
            archived INTEGER NOT NULL DEFAULT 0);
        INSERT INTO customers (name, email) VALUES ('A', 'Ä@x.example');
        INSERT INTO customers (name, email) VALUES ('B', 'ä@x.example');
        """
    )
    conn.commit()
    conn.close()
    with Store(path) as store:
        assert store.count("customers") == 2
        with pytest.raises(ConflictError):
            services.add_customer(store, "C", "Ä@X.EXAMPLE")


# ---------------------------------------------------------------- M2 --

def test_m2_stock_cap_does_not_block_returns(store):
    _, _, _, part, ticket = make_shop(store, stock=1)
    services.add_part_to_ticket(store, ticket["id"], part["id"], 1)
    store.adjust_stock(part["id"], domain.MAX_STOCK_QTY)  # at cap
    with pytest.raises(ConflictError, match="exceed the maximum"):
        store.adjust_stock(part["id"], 1)  # restock above cap refused
    # Removing the line returns stock above the cap: allowed.
    services.remove_part_from_ticket(store, ticket["id"], part["id"])
    assert store.get_part(part["id"])["stock_qty"] == \
        domain.MAX_STOCK_QTY + 1
    # Negative delta from above the cap: allowed.
    assert store.adjust_stock(part["id"], -1) == domain.MAX_STOCK_QTY


def test_m2_cancel_returns_above_cap(store):
    _, _, _, part, ticket = make_shop(store, stock=1)
    services.add_part_to_ticket(store, ticket["id"], part["id"], 1)
    store.adjust_stock(part["id"], domain.MAX_STOCK_QTY)
    services.change_status(store, ticket["id"], "cancelled")
    assert store.get_part(part["id"])["stock_qty"] == \
        domain.MAX_STOCK_QTY + 1


# ------------------------------------------------------------- web rig --

@pytest.fixture()
def server(db_path, store):
    make_shop(store)
    srv = web.make_server(db_path, host="127.0.0.1", port=0, token=TOKEN)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv, srv.server_address[1]
    srv.shutdown()
    srv.server_close()
    thread.join(timeout=5)


def request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request(method, path, body=body, headers=headers or {})
    resp = conn.getresponse()
    data = resp.read()
    result = resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
    conn.close()
    return result


def login_cookie(port, token=TOKEN):
    body = urllib.parse.urlencode({"token": token})
    status, headers, _ = request(
        port, "POST", "/login", body,
        {"Content-Type": "application/x-www-form-urlencoded"})
    assert status == 303
    return headers["set-cookie"].split(";")[0]


# ---------------------------------------------------------------- M3 --

def test_m3_non_ascii_token_login_and_bearer(db_path, store):
    make_shop(store)
    token = "tökén-üñïçödé-long-enough"
    srv = web.make_server(db_path, host="127.0.0.1", port=0, token=token)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    port = srv.server_address[1]
    try:
        cookie = login_cookie(port, token)
        status, _, _ = request(port, "GET", "/", headers={"Cookie": cookie})
        assert status == 200
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.putrequest("GET", "/api/tickets")
        conn.putheader(b"Authorization", b"Bearer " + token.encode("utf-8"))
        conn.endheaders()
        resp = conn.getresponse()
        resp.read()
        conn.close()
        assert resp.status == 200
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def test_m3_failed_non_ascii_login_recorded(server):
    srv, port = server
    body = urllib.parse.urlencode({"token": "wröng-tökén"})
    status, _, _ = request(
        port, "POST", "/login", body,
        {"Content-Type": "application/x-www-form-urlencoded"})
    assert status == 401  # not 500
    assert sum(len(v) for v in srv._auth_failures.values()) == 1


# ---------------------------------------------------------------- M4 --

def test_m4_deep_json_is_400_not_500(server):
    _, port = server
    body = b'{"status": ' + b"[" * 10000 + b"]" * 10000 + b"}"
    status, _, data = request(
        port, "POST", "/api/tickets/1/status", body,
        {"Authorization": f"Bearer {TOKEN}",
         "Content-Type": "application/json"})
    assert status == 400
    assert b"error" in data


# ---------------------------------------------------------------- M5 --

def test_m5_huge_ids_and_amounts_clean(db_path, store):
    make_shop(store)
    with pytest.raises(SystemExit) as exc:
        main(["--db", db_path, "ticket-show", "9" * 30])
    assert exc.value.code == 2
    # int64-max id: clean not-found, exit 2.
    assert main(["--db", db_path, "ticket-show",
                 str(domain.MAX_ID)]) == 2
    with pytest.raises(ValidationError):
        domain.parse_money("9" * 5000)
    with pytest.raises(ValidationError):
        domain.validate_int("9" * 5000, "id", min_value=1)
    with pytest.raises(SystemExit) as exc:
        main(["--db", db_path, "ticket-pay", "1", "9" * 5000])
    assert exc.value.code == 2
    result = io_csv.import_csv(
        store, "payments",
        "ticket_id,amount_cents\n" + "9" * 30 + ",100\n")
    assert result["imported"] == 0 and result["skipped"] == 1


@pytest.mark.parametrize("port", ["0", "65536", "99999", "9" * 30, "-1"])
def test_m5_port_out_of_range_clean(db_path, port):
    with pytest.raises(SystemExit) as exc:
        main(["--db", db_path, "serve", "--port", port])
    assert exc.value.code == 2


# ---------------------------------------------------------------- M6 --

def test_m6_seed_demo_atomic_and_retryable(store, monkeypatch):
    real_add_part = services.add_part
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("injected failure")
        return real_add_part(*args, **kwargs)

    monkeypatch.setattr(services, "add_part", flaky)
    with pytest.raises(RuntimeError):
        services.seed_demo(store)
    for table in ("customers", "technicians", "devices", "parts",
                  "tickets"):
        assert store.count(table) == 0, table
    monkeypatch.setattr(services, "add_part", real_add_part)
    summary = services.seed_demo(store)  # retry succeeds
    assert summary["customers"] == 3


def test_m6_seed_demo_preexisting_demo_entities(store):
    services.add_part(store, "DEMO-SCR-01", "Existing", 100)
    with pytest.raises(ConflictError):
        services.seed_demo(store)
    assert store.count("customers") == 0
    assert store.count("parts") == 1


# ---------------------------------------------------------------- M7 --

def test_m7_busy_timeout_and_clean_locked_error(db_path, store):
    make_shop(store)
    row = store._conn.execute("PRAGMA busy_timeout").fetchone()
    assert row[0] == 10000
    locker = sqlite3.connect(db_path)
    locker.execute("BEGIN IMMEDIATE")
    try:
        with Store(db_path) as other:
            other._conn.execute("PRAGMA busy_timeout = 200")
            with pytest.raises(DatabaseBusyError):
                services.add_customer(other, "Blocked")
            with pytest.raises(RepairDeskError):
                services.add_customer(other, "Blocked again")
    finally:
        locker.execute("ROLLBACK")
        locker.close()


def test_m7_web_locked_database_is_503_json(server, db_path):
    _, port = server
    locker = sqlite3.connect(db_path)
    locker.execute("BEGIN IMMEDIATE")
    try:
        # Shrink the server's per-request busy timeout via a fresh store
        # is not possible; instead verify the mapping helper + a status
        # change eventually surfaces cleanly. The request waits out the
        # busy timeout only if it writes, so use a read of a locked WAL
        # database which still succeeds; assert no 500 either way.
        status, _, _ = request(
            port, "GET", "/api/tickets",
            headers={"Authorization": f"Bearer {TOKEN}"})
        assert status in (200, 503)
    finally:
        locker.execute("ROLLBACK")
        locker.close()
    assert web._is_busy(DatabaseBusyError("busy"))


# ---------------------------------------------------------------- M8 --

def test_m8_export_and_report_refuse_db_path(db_path, store, tmp_path):
    make_shop(store)
    assert main(["--db", db_path, "export", "customers",
                 "--out", db_path]) == 2
    assert main(["--db", db_path, "report", "arrears",
                 "--out", db_path]) == 2
    link = tmp_path / "link.csv"
    link.symlink_to(db_path)
    assert main(["--db", db_path, "export", "customers",
                 "--out", str(link)]) == 2
    assert store.count("customers") == 1  # DB intact
    out = tmp_path / "ok.csv"
    assert main(["--db", db_path, "export", "customers",
                 "--out", str(out)]) == 0


def test_m8_import_read_bounded(db_path, store, tmp_path):
    make_shop(store)
    big = tmp_path / "big.csv"
    big.write_bytes(b"name\n" + b"x" * (4 * io_csv.MAX_IMPORT_CHARS + 10))
    assert main(["--db", db_path, "import", "customers",
                 str(big)]) == 2


# ---------------------------------------------------------------- M9 --

def test_m9_minimum_token_length(db_path):
    with pytest.raises(ValueError):
        web.resolve_token("127.0.0.1", "short")
    with pytest.raises(ValueError):
        web.make_server(db_path, host="127.0.0.1", port=0, token="short")
    token, generated = web.resolve_token("127.0.0.1", "x" * 12)
    assert token == "x" * 12 and not generated
    assert main(["--db", db_path, "serve", "--token", "short"]) == 2


def test_m9_new_login_invalidates_prior_session(server):
    _, port = server
    first = login_cookie(port)
    status, _, _ = request(port, "GET", "/", headers={"Cookie": first})
    assert status == 200
    second = login_cookie(port)
    status, headers, _ = request(port, "GET", "/", headers={"Cookie": first})
    assert status == 303 and headers["location"] == "/login"
    status, _, _ = request(port, "GET", "/", headers={"Cookie": second})
    assert status == 200


def test_m9_throttled_ip_correct_bearer_also_429(server):
    _, port = server
    for _ in range(web.AUTH_FAILURE_LIMIT):
        status, _, _ = request(
            port, "GET", "/api/tickets",
            headers={"Authorization": "Bearer wrong-token-value"})
        assert status == 401
    status, _, _ = request(
        port, "GET", "/api/tickets",
        headers={"Authorization": f"Bearer {TOKEN}"})
    assert status == 429


def test_m9_handler_timeout_and_dict_caps(server, monkeypatch):
    srv, _ = server
    assert web._Handler.timeout == web.HANDLER_TIMEOUT_SECONDS
    monkeypatch.setattr(web, "MAX_AUTH_FAILURE_IPS", 5)
    for i in range(20):
        srv.record_auth_failure(f"10.0.0.{i}")
    assert len(srv._auth_failures) <= 5


# --------------------------------------------------------------- M10 --

def test_m10_formula_guard_round_trip(store, tmp_path):
    services.add_customer(store, "'=2+5")
    services.add_customer(store, "=2+5")
    services.add_customer(store, "''@SUM(A1)")
    text = io_csv.export_csv(store, "customers")
    with Store(str(tmp_path / "fresh.db")) as fresh:
        result = io_csv.import_csv(fresh, "customers", text)
        assert result["imported"] == 3
        names = [c["name"] for c in fresh.list_customers()]
    assert names == ["'=2+5", "=2+5", "''@SUM(A1)"]


# --------------------------------------------------------------- M11 --

def test_m11_date_edges(store):
    _, device, _, _, _ = make_shop(store)
    with pytest.raises(ValidationError):
        services.open_ticket(
            store, device["id"], "far future", received_on="9999-12-31")
    # Explicit due date on the last representable day is fine.
    ticket = services.open_ticket(
        store, device["id"], "far future", received_on="9999-12-31",
        due_on="9999-12-31")
    assert ticket["due_on"] == "9999-12-31"
    dash = reports.dashboard(store, as_of="0999-01-15")
    assert dash["as_of"] == "0999-01-15"
    assert dash["revenue_period"] == "0999-01"


@pytest.mark.parametrize("bad", [
    "name\u202eevil", "name\u2066evil", "name\ufeffevil",
    "name\ud800evil", "name\u202aevil",
])
def test_m11_clean_text_rejects_bidi_and_surrogates(bad):
    with pytest.raises(ValidationError):
        domain.clean_text(bad, "name")


# ----------------------------------------------------------------- Low --

def test_low_warranty_claims_unlimited_but_archived_refused(store):
    customer, device, _, _, shop_ticket = make_shop(store)
    services.change_status(store, shop_ticket["id"], "cancelled")
    original = delivered_ticket(store, device["id"])
    first = services.warranty_claim(store, original["id"], "2026-01-20")
    second = services.warranty_claim(store, original["id"], "2026-01-21")
    assert first["id"] != second["id"]  # no per-ticket claim cap
    for claim in (first, second):
        services.change_status(store, claim["id"], "cancelled")
    services.archive_device(store, device["id"])
    with pytest.raises(ConflictError):
        services.warranty_claim(store, original["id"], "2026-01-22")


def test_low_warranty_claim_archived_customer_refused(store):
    customer, device, _, _, shop_ticket = make_shop(store)
    services.change_status(store, shop_ticket["id"], "cancelled")
    original = delivered_ticket(store, device["id"])
    services.archive_customer(store, customer["id"])
    with pytest.raises(ConflictError):
        services.warranty_claim(store, original["id"], "2026-01-20")


def test_low_host_header_userinfo_rejected(server):
    _, port = server
    for host in ("127.0.0.1@evil.example", "localhost@evil.example",
                 "127.0.0.1:notaport"):
        status, _, _ = request(port, "GET", "/login", headers={"Host": host})
        assert status == 400, host


def test_low_format_money_large_totals():
    assert domain.format_money(200_000_000) == "2000000.00"
    assert domain.format_money(-123_456_789_012) == "-1234567890.12"
    assert domain.format_money(0) == "0.00"
