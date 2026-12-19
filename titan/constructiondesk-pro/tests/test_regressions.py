"""Regression tests for the independent QA / security review fixes.

Each test names the finding it pins down (H1-H4, M1-M10, QA, LOW).
"""

import csv
import http.client
import os
import re
import sqlite3
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from constructiondesk import domain, io_csv, reports, web
from constructiondesk.cli import main as cli_main
from constructiondesk.errors import (
    ConflictError,
    ConstructionDeskError,
    ValidationError,
)
from constructiondesk.services import ConstructionService
from constructiondesk.store import Store
from constructiondesk.web import make_server

TOKEN = "regression-token-1234567890"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_service():
    store = Store(":memory:")
    return store, ConstructionService(store)


def make_project(svc, contract=1_000_000):
    client = svc.add_client("Acme Builders")
    return svc.add_project(client["id"], "Tower", contract_cents=contract)


def export_rows(tmp_path, store):
    out = tmp_path / "out"
    io_csv.export_all(store, str(out))
    return out


def rewrite(out, table, mutate):
    path = out / f"{table}.csv"
    with open(path, encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    header = rows[0]
    dicts = [dict(zip(header, row)) for row in rows[1:]]
    mutate(dicts)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        for row in dicts:
            writer.writerow([row[name] for name in header])


def import_fails(tmp_path, store, match):
    out = export_rows(tmp_path, store)
    return out, match


def assert_import_rejected(out, match):
    target = Store(":memory:")
    try:
        with pytest.raises((ValidationError, ConflictError), match=match):
            io_csv.import_all(target, str(out))
        # All-or-nothing: nothing landed.
        total = sum(
            target.conn.execute(
                f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in io_csv.TABLES)
        assert total == 0
    finally:
        target.close()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class Client:
    def __init__(self, server):
        self.server = server
        self.port = server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.cookie = None

    def request(self, method, path, form=None, headers=None, raw=None):
        data = raw
        hdrs = dict(headers or {})
        if form is not None:
            data = urllib.parse.urlencode(form).encode("utf-8")
            hdrs.setdefault("Content-Type",
                            "application/x-www-form-urlencoded")
        if self.cookie and "Cookie" not in hdrs:
            hdrs["Cookie"] = self.cookie
        req = urllib.request.Request(
            self.base + path, data=data, headers=hdrs, method=method)
        try:
            with _OPENER.open(req, timeout=10) as resp:
                return resp.status, resp.headers, resp.read().decode(
                    "utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read().decode(
                "utf-8", "replace")

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def post(self, path, form, **kwargs):
        return self.request("POST", path, form=form, **kwargs)

    def login(self):
        _status, headers, body = self.get("/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', body).group(1)
        prelogin = headers.get("Set-Cookie").split(";", 1)[0]
        status, headers, _body = self.post(
            "/login", {"token": TOKEN, "csrf_token": csrf},
            headers={"Cookie": prelogin})
        assert status == 303
        for cookie in headers.get_all("Set-Cookie") or []:
            if cookie.startswith("constructiondesk_session=") \
                    and "Max-Age=0" not in cookie:
                self.cookie = cookie.split(";", 1)[0]
        return headers

    def csrf(self, path="/projects"):
        _status, _headers, body = self.get(path)
        return re.search(
            r'name="csrf_token" value="([^"]+)"', body).group(1)


@pytest.fixture()
def start(tmp_path, monkeypatch):
    servers = []
    counter = {"n": 0}

    def _start(setup=None, token=TOKEN, host="127.0.0.1"):
        counter["n"] += 1
        db_path = tmp_path / f"web-{counter['n']}.db"
        if setup is not None:
            setup(str(db_path))
        monkeypatch.delenv("CONSTRUCTIONDESK_TOKEN", raising=False)
        server = make_server(str(db_path), host=host, port=0, token=token)
        thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.02),
            daemon=True)
        thread.start()
        servers.append((server, thread))
        client = Client(server)
        client.db_path = str(db_path)
        return client

    yield _start
    for server, thread in servers:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def setup_project_with_invoice(db_path):
    store = Store(db_path)
    svc = ConstructionService(store)
    project = make_project(svc)
    invoice = svc.add_invoice(project["id"], 500_000,
                              "2026-01-01", "2026-02-01")
    store.close()
    return project["id"], invoice["id"]


# ---------------------------------------------------------------------------
# H1: CSV import cross-table invariants
# ---------------------------------------------------------------------------

def test_h1_payment_exceeding_invoice_rejected(tmp_path):
    store, svc = make_service()
    project = make_project(svc)
    invoice = svc.add_invoice(project["id"], 100_000,
                              "2026-01-01", "2026-02-01")
    svc.record_payment(invoice["id"], 100_000, "2026-01-15")
    out = export_rows(tmp_path, store)
    rewrite(out, "payments",
            lambda rows: rows[0].update(amount_cents="100001"))
    assert_import_rejected(out, "more than its amount")
    store.close()


def test_h1_invoice_status_must_match_paid_total(tmp_path):
    store, svc = make_service()
    project = make_project(svc)
    invoice = svc.add_invoice(project["id"], 100_000,
                              "2026-01-01", "2026-02-01")
    svc.record_payment(invoice["id"], 40_000, "2026-01-15")
    out = export_rows(tmp_path, store)
    rewrite(out, "invoices", lambda rows: rows[0].update(status="paid"))
    assert_import_rejected(out, "expected 'partially_paid'")
    store.close()


def test_h1_void_invoice_with_payments_rejected(tmp_path):
    store, svc = make_service()
    project = make_project(svc)
    invoice = svc.add_invoice(project["id"], 100_000,
                              "2026-01-01", "2026-02-01")
    svc.record_payment(invoice["id"], 10_000, "2026-01-15")
    out = export_rows(tmp_path, store)

    def mutate(rows):
        rows[0].update(status="void", void_reason="mistake")
    rewrite(out, "invoices", mutate)
    assert_import_rejected(out, "must not have payments")
    store.close()


def test_h1_approved_change_order_on_cancelled_project(tmp_path):
    store, svc = make_service()
    project = make_project(svc)
    order = svc.add_change_order(project["id"], "Extra", 50_000)
    svc.set_change_order_status(order["id"], "submitted")
    svc.set_change_order_status(order["id"], "approved")
    out = export_rows(tmp_path, store)
    rewrite(out, "projects",
            lambda rows: rows[0].update(status="cancelled"))
    assert_import_rejected(out, "cancelled but has an approved")
    store.close()


def test_h1_revised_contract_below_invoiced_rejected(tmp_path):
    store, svc = make_service()
    project = make_project(svc, contract=1_000_000)
    svc.add_invoice(project["id"], 900_000, "2026-01-01", "2026-02-01")
    order = svc.add_change_order(project["id"], "Cut", -50_000)
    svc.set_change_order_status(order["id"], "submitted")
    svc.set_change_order_status(order["id"], "approved")
    out = export_rows(tmp_path, store)
    rewrite(out, "change_orders",
            lambda rows: rows[0].update(amount_cents="-200000"))
    assert_import_rejected(out, "more than its revised contract")
    store.close()


def test_h1_task_dependency_cross_project_and_cycle(tmp_path):
    store, svc = make_service()
    p1 = make_project(svc)
    client2 = svc.add_client("Beta")
    p2 = svc.add_project(client2["id"], "Annex", contract_cents=1000)
    t1 = svc.add_task(p1["id"], "One")
    t2 = svc.add_task(p2["id"], "Two")
    out = export_rows(tmp_path, store)
    rewrite(out, "tasks", lambda rows: [
        row.update(depends_on_id=str(t1["id"]))
        for row in rows if row["id"] == str(t2["id"])])
    assert_import_rejected(out, "different project")
    store.close()

    store, svc = make_service()
    project = make_project(svc)
    a = svc.add_task(project["id"], "A")
    b = svc.add_task(project["id"], "B", depends_on_id=a["id"])
    out = export_rows(tmp_path / "second", store)
    rewrite(out, "tasks", lambda rows: [
        row.update(depends_on_id=str(b["id"]))
        for row in rows if row["id"] == str(a["id"])])
    assert_import_rejected(out, "cycle")
    store.close()


@pytest.mark.parametrize("status,progress", [
    ("done", "50"), ("pending", "10"), ("in_progress", "100"),
    ("blocked", "100"),
])
def test_h1_task_status_progress_consistency(tmp_path, status, progress):
    store, svc = make_service()
    project = make_project(svc)
    svc.add_task(project["id"], "Task")
    out = export_rows(tmp_path, store)
    rewrite(out, "tasks", lambda rows: rows[0].update(
        status=status, progress_percent=progress))
    assert_import_rejected(out, "progress_percent")
    store.close()


def test_h1_started_task_dependency_not_done(tmp_path):
    store, svc = make_service()
    project = make_project(svc)
    first = svc.add_task(project["id"], "First")
    svc.add_task(project["id"], "Second", depends_on_id=first["id"])
    out = export_rows(tmp_path, store)
    rewrite(out, "tasks", lambda rows: [
        row.update(status="blocked", progress_percent="20")
        for row in rows if row["title"] == "Second"])
    assert_import_rejected(out, "not 'done'")
    store.close()


def test_h1_expense_budget_line_cross_project(tmp_path):
    store, svc = make_service()
    p1 = make_project(svc)
    client2 = svc.add_client("Beta")
    p2 = svc.add_project(client2["id"], "Annex", contract_cents=1000)
    line = svc.add_budget_line(p2["id"], "Steel", 100_000)
    svc.add_expense(p1["id"], "Steel", 1000, "2026-01-10")
    out = export_rows(tmp_path, store)
    rewrite(out, "expenses",
            lambda rows: rows[0].update(budget_line_id=str(line["id"])))
    assert_import_rejected(out, "budget line .* different project")
    store.close()


def test_h1_material_planned_cost_cap(tmp_path):
    store, svc = make_service()
    project = make_project(svc)
    svc.add_material(project["id"], "Steel", "t", "10", 1000)
    out = export_rows(tmp_path, store)
    rewrite(out, "materials", lambda rows: rows[0].update(
        planned_qty_milli="1000000000000", unit_cost_cents="1000000"))
    assert_import_rejected(out, "planned cost exceeds")
    store.close()


@pytest.mark.parametrize("table,changes,match", [
    ("projects", {"start_date": "2026-02-01", "end_date": "2026-01-01"},
     "end_date"),
    ("invoices", {"due_date": "2025-12-31"}, "due_date"),
    ("subcontracts", {"start_date": "2026-02-01",
                      "end_date": "2026-01-01"}, "end_date"),
    ("safety_checks", {"resolved": "1", "resolved_date": "2026-01-20"},
     "only a failed"),
    ("safety_checks", {"corrective_due": "2026-01-01"},
     "corrective_due"),
])
def test_h1_row_date_and_safety_consistency(tmp_path, table, changes,
                                            match):
    store, svc = make_service()
    project = make_project(svc)
    svc.add_invoice(project["id"], 1000, "2026-01-10", "2026-02-10")
    sub = svc.add_subcontractor("Sub Co")
    svc.add_subcontract(project["id"], sub["id"], "Steel", 1000,
                        start_date="2026-01-01", end_date="2026-03-01")
    svc.add_safety_check(project["id"], "2026-01-10", "Insp", "Rails",
                         "pass")
    out = export_rows(tmp_path, store)
    rewrite(out, table, lambda rows: rows[0].update(changes))
    assert_import_rejected(out, match)
    store.close()


# ---------------------------------------------------------------------------
# H2/H3: prelogin cap, bearer throttle, token strength
# ---------------------------------------------------------------------------

def test_h2_prelogin_records_capped(start, monkeypatch):
    monkeypatch.setattr(web, "MAX_PRELOGIN_RECORDS", 8)
    client = start()
    for _ in range(30):
        status, _headers, _body = client.get("/login")
        assert status == 200
    assert len(client.server.prelogin) <= 8


def test_h3_bearer_guessing_throttled(start):
    client = start()
    for _ in range(10):
        status, _h, _b = client.get(
            "/", headers={"Authorization": "Bearer wrong-token-value"})
        assert status == 303  # unauthenticated -> login redirect
    status, headers, _b = client.get(
        "/", headers={"Authorization": "Bearer wrong-token-value"})
    assert status == 429
    assert headers.get("X-Content-Type-Options") == "nosniff"
    # The real token still works (throttling targets failures).
    status, _h, _b = client.get(
        "/", headers={"Authorization": f"Bearer {TOKEN}"})
    assert status == 200


@pytest.mark.parametrize("token", [
    "short",
    "abcdefghijklmnopqrstuvw",       # 23 chars: below the 24 minimum
    "a" * 32,                        # repeated character
    "ababababababababababababab",    # two distinct characters
])
def test_h3_weak_token_non_loopback_rejected(tmp_path, token):
    with pytest.raises(ValueError, match="weak access token"):
        make_server(str(tmp_path / "x.db"), host="0.0.0.0", port=0,
                    token=token)


def test_h3_strong_token_non_loopback_accepted(tmp_path):
    server = make_server(str(tmp_path / "x.db"), host="0.0.0.0", port=0,
                         token="correct-horse-battery-staple-42")
    server.server_close()


def test_h3_weak_token_loopback_warns_but_works(tmp_path, capsys):
    server = make_server(str(tmp_path / "x.db"), host="127.0.0.1",
                         port=0, token="weak")
    try:
        assert "warning" in capsys.readouterr().err
    finally:
        server.server_close()


# ---------------------------------------------------------------------------
# H4: DB timeout semantics + idempotency keys
# ---------------------------------------------------------------------------

def test_h4_queued_job_cancelled_on_timeout_never_runs():
    worker = web._DbWorker(":memory:")
    release = threading.Event()
    ran = []
    blocker = threading.Thread(
        target=lambda: worker.call(
            lambda svc, store: release.wait(timeout=10)))
    blocker.start()
    time.sleep(0.2)  # blocker is running; next job stays queued
    try:
        with pytest.raises(RuntimeError, match="safe to retry"):
            worker.call(lambda svc, store: ran.append(True), timeout=0.2)
    finally:
        release.set()
        blocker.join(timeout=5)
    time.sleep(0.2)
    assert ran == []  # cancelled job never executed
    worker.stop()


def test_h4_running_job_timeout_reports_unknown_outcome(monkeypatch):
    monkeypatch.setattr(web, "DB_TIMEOUT_GRACE_SECONDS", 0.1)
    worker = web._DbWorker(":memory:")
    finished = []
    try:
        with pytest.raises(RuntimeError, match="outcome is unknown"):
            worker.call(
                lambda svc, store: (time.sleep(0.6),
                                    finished.append(True)),
                timeout=0.1)
        time.sleep(0.8)
        assert finished == [True]  # it did run; caller was told unknown
    finally:
        worker.stop()


def test_h4_duplicate_payment_submission_is_noop(start):
    ids = {}
    client = start(setup=lambda path: ids.update(
        zip(("project", "invoice"),
            setup_project_with_invoice(path))))
    client.login()
    status, _h, body = client.get(f"/project?id={ids['project']}")
    assert status == 200
    # Every money form carries a one-time key.
    assert body.count('name="idempotency_key"') >= 5
    payment_form = re.search(
        r'<form[^>]*action="/payments".*?</form>', body, re.S).group(0)
    key = re.search(
        r'name="idempotency_key" value="([^"]+)"', payment_form).group(1)
    form = {
        "csrf_token": client.csrf(f"/project?id={ids['project']}"),
        "idempotency_key": key,
        "project_id": str(ids["project"]),
        "invoice_id": str(ids["invoice"]),
        "amount": "100.00",
        "payment_date": "2026-01-15",
        "method": "card",
        "next": f"/project?id={ids['project']}",
    }
    status, headers, _b = client.post("/payments", form)
    assert status == 303
    assert "error=" not in (headers.get("Location") or "")
    # Exact resubmission (double-click / retry): no second payment.
    status, headers, _b = client.post("/payments", form)
    assert status == 303
    assert "Duplicate" in urllib.parse.unquote(
        headers.get("Location") or "")
    conn = sqlite3.connect(client.db_path)
    try:
        count = conn.execute("SELECT COUNT(*) FROM payments").fetchone()[0]
    finally:
        conn.close()
    assert count == 1


# ---------------------------------------------------------------------------
# M1: task predecessor / blocked rules
# ---------------------------------------------------------------------------

def test_m1_reopening_predecessor_with_started_dependent():
    _store, svc = make_service()
    project = make_project(svc)
    first = svc.add_task(project["id"], "First")
    second = svc.add_task(project["id"], "Second",
                          depends_on_id=first["id"])
    svc.set_task_progress(first["id"], 100)
    svc.set_task_progress(second["id"], 40)
    with pytest.raises(ConflictError, match="dependent"):
        svc.set_task_progress(first["id"], 80)
    with pytest.raises(ConflictError, match="dependent"):
        svc.set_task_progress(first["id"], 0, status="cancelled")


def test_m1_blocked_and_pending_progress_rules():
    _store, svc = make_service()
    project = make_project(svc)
    first = svc.add_task(project["id"], "First")
    second = svc.add_task(project["id"], "Second",
                          depends_on_id=first["id"])
    # Blocked with progress while dependency is not done: refused.
    with pytest.raises(ConflictError):
        svc.set_task_progress(second["id"], 20, status="blocked")
    # Blocked at zero while waiting: allowed, and cancelling it too.
    assert svc.set_task_progress(
        second["id"], 0, status="blocked")["status"] == "blocked"
    assert svc.set_task_progress(
        second["id"], 0, status="cancelled")["status"] == "cancelled"
    # Pending must mean progress 0.
    third = svc.add_task(project["id"], "Third")
    with pytest.raises(ValidationError, match="pending"):
        svc.set_task_progress(third["id"], 10, status="pending")


# ---------------------------------------------------------------------------
# M2/M3: formula guard recursion, symlink + atomic export/import
# ---------------------------------------------------------------------------

def test_m2_formula_guard_iterative():
    text = "'" * 100_000 + "=SUM(A1)"
    escaped = io_csv.escape_cell(text)
    assert escaped == "'" + text
    assert io_csv.unescape_cell(escaped) == text


def test_m3_export_refuses_symlinked_parent(tmp_path):
    store, svc = make_service()
    svc.add_client("Acme")
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    os.symlink(real, link)
    with pytest.raises(ValidationError, match="symlink"):
        io_csv.export_all(store, str(link / "sub"))
    store.close()


def test_m3_failed_export_leaves_previous_backup_intact(tmp_path,
                                                         monkeypatch):
    store, svc = make_service()
    svc.add_client("Original")
    out = tmp_path / "out"
    io_csv.export_all(store, str(out))
    before = (out / "clients.csv").read_bytes()
    svc.add_client("Second")

    def boom(value):
        raise RuntimeError("simulated write failure")
    monkeypatch.setattr(io_csv, "escape_cell", boom)
    with pytest.raises(RuntimeError):
        io_csv.export_all(store, str(out))
    assert (out / "clients.csv").read_bytes() == before
    assert not [name for name in os.listdir(out)
                if name.startswith(".constructiondesk-export")]
    store.close()


def test_m3_import_refuses_symlinked_directory(tmp_path):
    store, svc = make_service()
    svc.add_client("Acme")
    out = export_rows(tmp_path, store)
    link = tmp_path / "linkdir"
    os.symlink(out, link)
    target = Store(":memory:")
    with pytest.raises(ValidationError, match="symlink"):
        io_csv.import_all(target, str(link))
    target.close()
    store.close()


# ---------------------------------------------------------------------------
# M4/M5: invoice numbers, import caps aligned with the service
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("number", ["INV-ABC", "INV-1234567890123",
                                    "INV-0", "1234", "INV-"])
def test_m4_import_invoice_number_format(tmp_path, number):
    store, svc = make_service()
    project = make_project(svc)
    svc.add_invoice(project["id"], 1000, "2026-01-01", "2026-02-01")
    out = export_rows(tmp_path, store)
    rewrite(out, "invoices",
            lambda rows: rows[0].update(number=number))
    # 13 digits trips the 16-character cap first; both are refusals.
    assert_import_rejected(out, "INV-|too long")
    store.close()


def test_m4_invoice_number_generation_ignores_legacy_numbers():
    store, svc = make_service()
    project = make_project(svc)
    for number in ("INV-ABC", "INV-9999999999999", "INV-0007"):
        store.conn.execute(
            "INSERT INTO invoices (project_id, number, amount_cents,"
            " issue_date, due_date, status) VALUES (?, ?, 1,"
            " '2026-01-01', '2026-02-01', 'void')",
            (project["id"], number))
    invoice = svc.add_invoice(project["id"], 1000,
                              "2026-01-02", "2026-02-02")
    assert invoice["number"] == "INV-0008"
    store.close()


def test_m5_service_maximum_lengths_roundtrip(tmp_path):
    store, svc = make_service()
    project = make_project(svc)
    svc.add_task(project["id"], "T" * 240)
    svc.add_material(project["id"], "Steel", "u" * 40, "1", 100)
    svc.add_change_order(project["id"], "C" * 240, 100)
    out = export_rows(tmp_path, store)
    target = Store(":memory:")
    counts = io_csv.import_all(target, str(out))
    assert counts["tasks"] == 1 and counts["materials"] == 1
    target.close()
    store.close()


def test_m5_import_caps_match_service(tmp_path):
    store, svc = make_service()
    project = make_project(svc)
    svc.add_task(project["id"], "Task")
    out = export_rows(tmp_path, store)
    rewrite(out, "tasks",
            lambda rows: rows[0].update(title="T" * 241))
    assert_import_rejected(out, "too long")
    store.close()


@pytest.mark.parametrize("table,changes,match", [
    ("clients", {"email": "no-dot@example"}, "invalid email"),
    ("daily_logs", {"crew_count": "10001"}, "crew_count"),
])
def test_m5_import_email_and_crew_caps(tmp_path, table, changes, match):
    store, svc = make_service()
    project = make_project(svc)
    svc.add_daily_log(project["id"], "2026-01-10", 5)
    out = export_rows(tmp_path, store)
    rewrite(out, table, lambda rows: rows[0].update(changes))
    assert_import_rejected(out, match)
    store.close()


# ---------------------------------------------------------------------------
# M6: huge-digit integers are 400s, not 500s
# ---------------------------------------------------------------------------

def test_m6_huge_content_length_and_ids(start):
    client = start()
    client.login()
    huge = "9" * 5000
    status, _h, _b = client.get(f"/project?id={huge}")
    assert status == 400
    conn = http.client.HTTPConnection("127.0.0.1", client.port, timeout=10)
    try:
        conn.putrequest("POST", "/clients", skip_accept_encoding=True)
        conn.putheader("Cookie", client.cookie)
        conn.putheader("Content-Type",
                       "application/x-www-form-urlencoded")
        conn.putheader("Content-Length", huge)
        conn.endheaders()
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 400
    finally:
        conn.close()
    # Huge form id: flash error redirect, never a 500.
    status, headers, _b = client.post("/payments", {
        "csrf_token": client.csrf("/projects"),
        "invoice_id": huge, "amount": "1.00",
        "payment_date": "2026-01-15"})
    assert status == 303
    assert "error=" in (headers.get("Location") or "")


def test_m6_cli_huge_id_is_clean_error(tmp_path, capsys):
    with pytest.raises(SystemExit) as excinfo:
        cli_main(["--db", str(tmp_path / "x.db"), "client", "show",
                  "9" * 5000])
    assert excinfo.value.code == 2
    assert "error:" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# M7: connection cap, error surfacing, request deadline
# ---------------------------------------------------------------------------

def test_m7_connection_cap_returns_503(start):
    client = start()
    slots = client.server._connection_slots
    acquired = 0
    while slots.acquire(blocking=False):
        acquired += 1
    try:
        status, headers, _b = client.get("/login")
        assert status == 503
        assert headers.get("X-Frame-Options") == "DENY"
    finally:
        for _ in range(acquired):
            slots.release()
    status, _h, _b = client.get("/login")
    assert status == 200


def test_m7_dashboard_surfaces_report_error(start, monkeypatch):
    def boom(store, today):
        raise RuntimeError("report exploded")
    monkeypatch.setattr(reports, "dashboard", boom)
    client = start()
    client.login()
    status, _h, body = client.get("/")
    assert status == 200
    assert "could not be loaded" in body
    assert "report exploded" in body


def test_m7_deadline_reader_expires():
    class Raw:
        def readline(self, size=-1):
            return b"GET / HTTP/1.1\r\n"

        def read(self, size=-1):
            return b""

        def close(self):
            pass

    class Conn:
        def settimeout(self, value):
            pass

    reader = web._DeadlineReader(Raw(), Conn(), time.monotonic() - 1)
    with pytest.raises(TimeoutError):
        reader.readline()


# ---------------------------------------------------------------------------
# M8: Secure cookie behind TLS proxy
# ---------------------------------------------------------------------------

def test_m8_secure_cookie_env(start, monkeypatch):
    monkeypatch.setenv("CONSTRUCTIONDESK_COOKIE_SECURE", "1")
    client = start()
    _status, headers, _body = client.get("/login")
    assert "Secure" in (headers.get("Set-Cookie") or "")
    session_headers = client.login()
    cookies = session_headers.get_all("Set-Cookie") or []
    assert any("constructiondesk_session=" in c and "Secure" in c
               for c in cookies)


# ---------------------------------------------------------------------------
# M9: store symlink refusal + permissions
# ---------------------------------------------------------------------------

def test_m9_store_refuses_symlinked_db_path(tmp_path):
    real = tmp_path / "real.db"
    Store(str(real)).close()
    link = tmp_path / "link.db"
    os.symlink(real, link)
    with pytest.raises(ConstructionDeskError, match="symlink"):
        Store(str(link))


def test_m9_store_tightens_existing_db_permissions(tmp_path):
    path = tmp_path / "data.db"
    Store(str(path)).close()
    os.chmod(path, 0o644)
    Store(str(path)).close()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


# ---------------------------------------------------------------------------
# M10: closed projects + dashboard definitions
# ---------------------------------------------------------------------------

def test_m10_completed_and_cancelled_reject_new_records():
    _store, svc = make_service()
    project = make_project(svc)
    sub = svc.add_subcontractor("Sub Co")
    svc.set_project_status(project["id"], "active")
    svc.set_project_status(project["id"], "completed")
    pid = project["id"]
    for add in (
            lambda: svc.add_task(pid, "Late task"),
            lambda: svc.add_budget_line(pid, "Steel", 100),
            lambda: svc.add_material(pid, "Steel", "t", "1", 100),
            lambda: svc.add_expense(pid, "Steel", 100, "2026-01-10"),
            lambda: svc.add_subcontract(pid, sub["id"], "Steel", 100),
            lambda: svc.add_change_order(pid, "Extra", 100),
            lambda: svc.add_safety_check(pid, "2026-01-10", "I", "R",
                                         "pass"),
            lambda: svc.add_daily_log(pid, "2026-01-10", 3),
    ):
        with pytest.raises(ConflictError, match="completed"):
            add()
    # Final billing and payment still work on a completed project.
    invoice = svc.add_invoice(pid, 100_000, "2026-01-10", "2026-02-10")
    payment = svc.record_payment(invoice["id"], 100_000, "2026-01-20")
    assert payment["invoice_status"] == "paid"


def test_m10_cancelled_rejects_invoice_but_allows_payment():
    _store, svc = make_service()
    project = make_project(svc)
    invoice = svc.add_invoice(project["id"], 100_000,
                              "2026-01-01", "2026-02-01")
    svc.set_project_status(project["id"], "cancelled")
    with pytest.raises(ConflictError, match="cancelled"):
        svc.add_invoice(project["id"], 1000, "2026-01-10", "2026-02-10")
    with pytest.raises(ConflictError, match="cancelled"):
        svc.add_task(project["id"], "Late")
    assert svc.record_payment(
        invoice["id"], 100_000, "2026-01-20")["invoice_status"] == "paid"


def test_m10_dashboard_total_contract_includes_on_hold():
    store, svc = make_service()
    client = svc.add_client("Acme")
    held = svc.add_project(client["id"], "Held", contract_cents=300_000)
    svc.set_project_status(held["id"], "on_hold")
    cancelled = svc.add_project(client["id"], "Gone",
                                contract_cents=200_000)
    svc.set_project_status(cancelled["id"], "cancelled")
    svc.add_project(client["id"], "Live", contract_cents=100_000)
    dash = reports.dashboard(store, "2026-01-15")
    assert dash["total_contract_cents"] == 400_000  # held + live
    assert dash["active_projects"] == 1  # only the planned/live one
    store.close()


# ---------------------------------------------------------------------------
# QA defects + LOW quick wins
# ---------------------------------------------------------------------------

def test_qa_reimport_into_nonempty_is_friendly(tmp_path):
    store, svc = make_service()
    svc.seed_demo()
    out = export_rows(tmp_path, store)
    with pytest.raises(ConflictError, match="already exists"):
        io_csv.import_all(store, str(out))
    with pytest.raises(ConflictError, match="replace"):
        io_csv.import_all(store, str(out))
    store.close()


def test_qa_readme_docker_run_names_image():
    readme = os.path.join(os.path.dirname(__file__), "..", "README.md")
    with open(readme, encoding="utf-8") as handle:
        text = handle.read()
    docker = text[text.index("docker build"):text.index("## Documentation")]
    assert "docker run" in docker
    assert "constructiondesk-pro" in docker.split("docker run", 1)[1]


def test_low_unknown_method_headers_and_server_version(start):
    client = start()
    conn = http.client.HTTPConnection("127.0.0.1", client.port, timeout=10)
    try:
        conn.request("FOO", "/")
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 501
        assert resp.getheader("X-Content-Type-Options") == "nosniff"
        csp = resp.getheader("Content-Security-Policy") or ""
        assert "frame-ancestors 'none'" in csp
        assert "base-uri 'none'" in csp
        assert "form-action 'self'" in csp
        server = resp.getheader("Server") or ""
        assert server == "ConstructionDeskPro"  # no version leaked
    finally:
        conn.close()


@pytest.mark.parametrize("text", [
    "bad\x85name",          # C1 control
    "bad\u202ename",        # bidi override
    "bad\u2066name",        # bidi isolate
    "bad\u200ename",        # bidi mark
])
def test_low_clean_text_rejects_c1_and_bidi(text):
    with pytest.raises(ValidationError, match="control"):
        domain.clean_text(text, "name")


def test_low_reports_use_snapshot_transaction():
    store, svc = make_service()
    make_project(svc)
    calls = {"n": 0}
    original = store.read_transaction

    from contextlib import contextmanager

    @contextmanager
    def counting():
        calls["n"] += 1
        with original():
            yield store.conn

    store.read_transaction = counting
    reports.dashboard(store, "2026-01-15")
    assert calls["n"] >= 1
    store.close()
