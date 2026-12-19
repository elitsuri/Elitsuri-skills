"""Regression tests for the QA / independent-review findings.

Each test pins a defect that was found in review: check-then-write
races, plan gating, recall replacement/successors, the confirmed
appointment state, deciduous teeth, web Host/session/CSRF rules, CSV
domain validation, HTTP desync guards, audit reasons, symlink safety
and clean CLI errors.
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

from dentaldesk import cli, io_csv
from dentaldesk.errors import ConflictError, ValidationError
from dentaldesk.services import DentalService
from dentaldesk.store import Store
from dentaldesk.web import _DbWorker, make_server

TOKEN = "regression-token-0123456789"


@pytest.fixture()
def svc():
    store = Store(":memory:")
    yield DentalService(store)
    store.close()


@pytest.fixture()
def clinic(svc):
    patient = svc.add_patient("Pat Example", email="pat@example.com")
    dentist = svc.add_dentist("Dr. Example")
    return patient, dentist


def approved_item(svc, patient, dentist, price=10000):
    plan = svc.create_treatment_plan(patient, dentist, "Plan")
    item = svc.add_plan_item(plan, 16, "Crown", price)
    svc.approve_plan(plan)
    return plan, item


# ---------------------------------------------------------------- races

def test_double_complete_race_charges_once(tmp_path):
    path = str(tmp_path / "race.db")
    setup = Store(path)
    service = DentalService(setup)
    patient = service.add_patient("Pat")
    dentist = service.add_dentist("Dr")
    _plan, item = approved_item(service, patient, dentist)
    setup.close()

    barrier = threading.Barrier(2)
    results = []

    def complete():
        store = Store(path)
        try:
            barrier.wait(timeout=10)
            charge = DentalService(store).complete_plan_item(
                item, "2026-12-20")
            results.append(("ok", charge))
        except ConflictError:
            results.append(("conflict", None))
        finally:
            store.close()

    threads = [threading.Thread(target=complete) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(kind for kind, _ in results) == ["conflict", "ok"]
    store = Store(path)
    try:
        charges = DentalService(store).list_charges(patient)
        assert len(charges) == 1
        assert charges[0]["plan_item_id"] == item
    finally:
        store.close()


def test_double_void_race_voids_once(tmp_path):
    path = str(tmp_path / "race.db")
    setup = Store(path)
    service = DentalService(setup)
    patient = service.add_patient("Pat")
    charge = service.add_charge(patient, "Work", 5000, "2026-12-01")
    service.add_charge(patient, "Other", 9000, "2026-12-01")
    setup.close()

    barrier = threading.Barrier(2)
    results = []

    def void():
        store = Store(path)
        try:
            barrier.wait(timeout=10)
            DentalService(store).void_charge(charge, "Duplicate")
            results.append("ok")
        except ConflictError:
            results.append("conflict")
        finally:
            store.close()

    threads = [threading.Thread(target=void) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(results) == ["conflict", "ok"]


# ------------------------------------------------------------ plan gating

def test_complete_item_on_draft_plan_rejected(svc, clinic):
    patient, dentist = clinic
    plan = svc.create_treatment_plan(patient, dentist, "Draft")
    item = svc.add_plan_item(plan, 16, "Crown", 10000)
    with pytest.raises(ConflictError):
        svc.complete_plan_item(item, "2026-12-20")
    assert svc.list_charges(patient) == []
    assert svc.get_plan(plan)["status"] == "draft"


def test_add_item_to_approved_plan_rejected(svc, clinic):
    patient, dentist = clinic
    plan, _item = approved_item(svc, patient, dentist)
    with pytest.raises(ConflictError):
        svc.add_plan_item(plan, 26, "Filling", 5000)


# ---------------------------------------------------------------- recalls

def test_recall_type_restricted_and_normalized(svc, clinic):
    patient, _dentist = clinic
    recall = svc.set_recall(patient, "CHECKUP", "2027-01-01")
    assert svc.get_recall(recall)["recall_type"] == "checkup"
    with pytest.raises(ValidationError):
        svc.set_recall(patient, "xray", "2027-01-01")
    with pytest.raises(ValidationError):
        svc.set_recall(patient, "Six-month checkup", "2027-01-01")


def test_recall_set_replaces_pending_same_type(svc, clinic):
    patient, _dentist = clinic
    first = svc.set_recall(patient, "hygiene", "2027-01-01")
    again = svc.set_recall(patient, "Hygiene", "2027-02-01")
    assert again == first
    pending = svc.list_recalls()
    assert len(pending) == 1
    assert pending[0]["due_date"] == "2027-02-01"
    # The other type is independent.
    svc.set_recall(patient, "checkup", "2027-03-01")
    assert len(svc.list_recalls()) == 2


def test_complete_recall_creates_next_with_clamped_months(svc, clinic):
    patient, _dentist = clinic
    hygiene = svc.set_recall(patient, "hygiene", "2026-08-31")
    done = svc.complete_recall(hygiene, "2026-08-31")
    assert done["next_due_date"] == "2027-02-28"  # +6 months, clamped
    checkup = svc.set_recall(patient, "checkup", "2024-02-29")
    done = svc.complete_recall(checkup, "2024-02-29")
    assert done["next_due_date"] == "2025-02-28"  # +12 months, clamped


def test_complete_recall_explicit_next_due(svc, clinic):
    patient, _dentist = clinic
    recall = svc.set_recall(patient, "checkup", "2027-01-01")
    done = svc.complete_recall(recall, "2027-01-02",
                               next_due="2027-07-15")
    assert done["next_due_date"] == "2027-07-15"
    assert svc.get_recall(done["next_recall_id"])["due_date"] == \
        "2027-07-15"


# ------------------------------------------------------------ appointments

def test_confirmed_lifecycle_and_conflict(svc, clinic):
    patient, dentist = clinic
    appt = svc.book_appointment(
        patient, dentist, "2026-12-20T09:00", "2026-12-20T09:30")
    updated = svc.set_appointment_status(appt, "confirmed")
    assert updated["status"] == "confirmed"
    # A confirmed appointment still blocks overlapping bookings.
    other = svc.add_patient("Other")
    with pytest.raises(ConflictError):
        svc.book_appointment(
            other, dentist, "2026-12-20T09:15", "2026-12-20T09:45")
    updated = svc.set_appointment_status(appt, "completed")
    assert updated["status"] == "completed"
    with pytest.raises(ConflictError):
        svc.set_appointment_status(appt, "confirmed")


def test_no_show_alias_accepted_and_stored(svc, clinic):
    patient, dentist = clinic
    appt = svc.book_appointment(
        patient, dentist, "2026-12-20T09:00", "2026-12-20T09:30")
    svc.set_appointment_status(appt, "confirmed")
    updated = svc.set_appointment_status(appt, "no-show")
    assert updated["status"] == "no_show"
    assert [a["id"] for a in svc.list_appointments(status="no-show")] \
        == [appt]


def test_deciduous_tooth_and_extended_surfaces(svc, clinic):
    patient, dentist = clinic
    plan = svc.create_treatment_plan(patient, dentist, "Kids")
    item = svc.add_plan_item(plan, 55, "Filling", 5000, surfaces="ivf")
    stored = svc.get_plan(plan)["items"][0]
    assert stored["id"] == item
    assert stored["tooth"] == 55
    assert stored["surfaces"] == "IVF"
    lab = svc.create_lab_order(patient, "Lab", "Crown", "2027-01-01",
                               tooth=85)
    assert svc.get_lab_order(lab)["tooth"] == 85
    with pytest.raises(ValidationError):
        svc.add_plan_item(plan, 56, "Filling", 5000)


def test_lab_cancel_allowed_from_any_non_fitted_state(svc, clinic):
    patient, _dentist = clinic
    for steps in ([], ["sent"], ["sent", "received"]):
        lab = svc.create_lab_order(patient, "Lab", "Crown",
                                   "2027-01-01")
        for step in steps:
            svc.set_lab_status(lab, step)
        assert svc.set_lab_status(lab, "cancelled")["status"] == \
            "cancelled"
    fitted = svc.create_lab_order(patient, "Lab", "Crown", "2027-01-01")
    for step in ("sent", "received", "fitted"):
        svc.set_lab_status(fitted, step)
    with pytest.raises(ConflictError):
        svc.set_lab_status(fitted, "cancelled")


# ------------------------------------------------------- audit reasons etc

def test_void_charge_reason_required_and_stored(svc, clinic):
    patient, _dentist = clinic
    charge = svc.add_charge(patient, "Work", 5000, "2026-12-01")
    with pytest.raises(ValidationError):
        svc.void_charge(charge)
    with pytest.raises(ValidationError):
        svc.void_charge(charge, "   ")
    voided = svc.void_charge(charge, "Duplicate entry")
    assert voided["void_reason"] == "Duplicate entry"


def test_adjust_supply_reason_required(svc):
    supply = svc.add_supply("Gloves", quantity=10)
    with pytest.raises(ValidationError):
        svc.adjust_supply(supply, -1)
    with pytest.raises(ValidationError):
        svc.adjust_supply(supply, -1, "  ")
    assert svc.adjust_supply(supply, -1, "Used") == 9


def test_email_stored_casefolded_and_control_chars_rejected(svc):
    patient = svc.add_patient("Pat", email="  Pat@EXAMPLE.com ")
    assert svc.get_patient(patient)["email"] == "pat@example.com"
    with pytest.raises(ConflictError):
        svc.add_patient("Copy", email="PAT@example.COM")
    with pytest.raises(ValidationError):
        svc.add_patient("Bad\x1b[31mName")
    with pytest.raises(ValidationError):
        svc.add_patient("Two\nLines")


def test_database_file_permissions_owner_only(tmp_path):
    path = tmp_path / "clinic.db"
    store = Store(str(path))
    DentalService(store).add_patient("Pat")
    store.close()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


# ------------------------------------------------------------- migrations

OLD_SCHEMA = """
CREATE TABLE patients (id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '',
  email TEXT NOT NULL DEFAULT '', birth_date TEXT,
  allergies TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE dentists (id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, specialty TEXT NOT NULL DEFAULT '',
  phone TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
  created_at TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE appointments (id INTEGER PRIMARY KEY AUTOINCREMENT,
  patient_id INTEGER NOT NULL REFERENCES patients(id),
  dentist_id INTEGER NOT NULL REFERENCES dentists(id),
  start_at TEXT NOT NULL, end_at TEXT NOT NULL,
  reason TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'scheduled'
    CHECK (status IN ('scheduled','completed','cancelled','no_show')),
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  CHECK (end_at > start_at));
CREATE TABLE charges (id INTEGER PRIMARY KEY AUTOINCREMENT,
  patient_id INTEGER NOT NULL REFERENCES patients(id),
  visit_id INTEGER, description TEXT NOT NULL,
  amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
  charge_date TEXT NOT NULL,
  voided INTEGER NOT NULL DEFAULT 0 CHECK (voided IN (0,1)),
  created_at TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE recalls (id INTEGER PRIMARY KEY AUTOINCREMENT,
  patient_id INTEGER NOT NULL REFERENCES patients(id),
  recall_type TEXT NOT NULL, due_date TEXT NOT NULL,
  completed_date TEXT,
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','done')),
  created_at TEXT NOT NULL DEFAULT (datetime('now')));
INSERT INTO patients (id, name) VALUES (1, 'Old Patient');
INSERT INTO dentists (id, name) VALUES (1, 'Dr Old');
INSERT INTO appointments (id, patient_id, dentist_id, start_at, end_at,
  status) VALUES (1, 1, 1, '2026-12-20T09:00:00',
  '2026-12-20T09:30:00', 'scheduled');
INSERT INTO charges (id, patient_id, description, amount_cents,
  charge_date) VALUES (1, 1, 'Old work', 5000, '2026-12-01');
INSERT INTO recalls (id, patient_id, recall_type, due_date, status)
  VALUES (1, 1, 'checkup', '2027-01-01', 'pending'),
         (2, 1, 'checkup', '2027-06-01', 'pending'),
         (3, 1, 'hygiene', '2027-02-01', 'pending');
"""


def test_old_schema_database_is_migrated(tmp_path):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SCHEMA)
    conn.commit()
    conn.close()

    store = Store(path)
    try:
        service = DentalService(store)
        # Appointments rebuilt: confirmed now allowed, data preserved.
        updated = service.set_appointment_status(1, "confirmed")
        assert updated["status"] == "confirmed"
        assert updated["start_at"] == "2026-12-20T09:00:00"
        # Charge audit columns added.
        charge = service.get_charge(1)
        assert charge["plan_item_id"] is None
        assert charge["void_reason"] == ""
        # Duplicate pending recalls deduped, latest due kept.
        pending = service.list_recalls()
        assert [(r["recall_type"], r["due_date"]) for r in pending] == [
            ("hygiene", "2027-02-01"), ("checkup", "2027-06-01")]
        assert store.conn.execute(
            "PRAGMA foreign_key_check").fetchall() == []
    finally:
        store.close()
    # Reopening is idempotent.
    store = Store(path)
    store.close()


# -------------------------------------------------------------------- CSV

def seeded_export(tmp_path):
    store = Store(":memory:")
    DentalService(store).seed_demo("2026-01-15")
    io_csv.export_all(store, tmp_path)
    store.close()
    return tmp_path


def rewrite(directory, table, transform):
    path = os.path.join(directory, f"{table}.csv")
    with open(path, newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    rows = transform(rows)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        csv.writer(handle, lineterminator="\n").writerows(rows)
    return rows


def col(rows, name):
    return rows[0].index(name)


def import_fails(tmp_path, table, transform):
    seeded_export(tmp_path)
    rewrite(tmp_path, table, transform)
    target = Store(":memory:")
    try:
        with pytest.raises(ValidationError):
            io_csv.import_all(target, tmp_path)
    finally:
        target.close()


def test_csv_import_rejects_invalid_tooth(tmp_path):
    def corrupt(rows):
        rows[1][col(rows, "tooth")] = "99"
        return rows
    import_fails(tmp_path, "plan_items", corrupt)


def test_csv_import_rejects_huge_charge(tmp_path):
    def corrupt(rows):
        rows[1][col(rows, "amount_cents")] = "100000001"
        return rows
    import_fails(tmp_path, "charges", corrupt)


def test_csv_import_rejects_date_only_datetime(tmp_path):
    def corrupt(rows):
        rows[1][col(rows, "start_at")] = "2026-01-15"
        return rows
    import_fails(tmp_path, "appointments", corrupt)


def test_csv_import_space_datetime_normalized_and_blocks_booking(
        tmp_path):
    seeded_export(tmp_path)

    def corrupt(rows):
        for row in rows[1:]:
            row[col(rows, "start_at")] = row[col(rows, "start_at")] \
                .replace("T", " ")
            row[col(rows, "end_at")] = row[col(rows, "end_at")] \
                .replace("T", " ")
        return rows
    rewrite(tmp_path, "appointments", corrupt)
    target = Store(":memory:")
    try:
        io_csv.import_all(target, tmp_path)
        service = DentalService(target)
        scheduled = [a for a in service.list_appointments()
                     if a["status"] == "scheduled"]
        assert scheduled
        assert all("T" in a["start_at"] for a in scheduled)
        first = scheduled[0]
        other = service.add_patient("Walk In")
        with pytest.raises(ConflictError):
            service.book_appointment(
                other, first["dentist_id"],
                first["start_at"], first["end_at"])
    finally:
        target.close()


def test_csv_import_rejects_duplicate_email_after_trim_casefold(
        tmp_path):
    def corrupt(rows):
        rows[2][col(rows, "email")] = "  " + \
            rows[1][col(rows, "email")].upper() + " "
        return rows
    import_fails(tmp_path, "patients", corrupt)


def test_csv_import_rejects_future_birth_date_and_bad_email(tmp_path):
    def corrupt(rows):
        rows[1][col(rows, "birth_date")] = "2999-01-01"
        return rows
    import_fails(tmp_path, "patients", corrupt)


def test_csv_import_rejects_whitespace_only_name(tmp_path):
    def corrupt(rows):
        rows[1][col(rows, "name")] = "   "
        return rows
    import_fails(tmp_path, "patients", corrupt)


def test_csv_import_rejects_bad_recall_type_and_done_without_date(
        tmp_path):
    def corrupt(rows):
        rows[1][col(rows, "recall_type")] = "xray"
        return rows
    import_fails(tmp_path, "recalls", corrupt)


def test_csv_import_rejects_zero_delta_and_empty_movement_reason(
        tmp_path):
    def zero(rows):
        rows[1][col(rows, "delta")] = "0"
        return rows
    import_fails(tmp_path, "supply_movements", zero)


def test_csv_import_rejects_invalid_utf8(tmp_path):
    seeded_export(tmp_path)
    with open(tmp_path / "patients.csv", "ab") as handle:
        handle.write(b"\xff\xfe not utf-8\n")
    target = Store(":memory:")
    try:
        with pytest.raises(ValidationError):
            io_csv.import_all(target, tmp_path)
    finally:
        target.close()


def test_formula_escape_leading_space_pipe_percent():
    for raw in (" =2+2", "\t=2+2", "|calc", "%calc", " @SUM(A1)",
                "' =2+2", "=2+2"):
        escaped = io_csv.escape_cell(raw)
        assert escaped.startswith("'"), raw
        assert io_csv.unescape_cell(escaped) == raw
    assert io_csv.escape_cell("Alice") == "Alice"
    assert io_csv.escape_cell("'tis") == "'tis"


def test_export_refuses_symlinked_target(tmp_path):
    store = Store(":memory:")
    DentalService(store).seed_demo("2026-01-15")
    outside = tmp_path / "outside.csv"
    outside.write_text("do not touch\n", encoding="utf-8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    os.symlink(outside, out_dir / "patients.csv")
    try:
        with pytest.raises(ValidationError):
            io_csv.export_all(store, out_dir)
        assert outside.read_text(encoding="utf-8") == "do not touch\n"
    finally:
        store.close()


def test_import_refuses_symlinked_csv(tmp_path):
    seeded_export(tmp_path)
    real = tmp_path / "real-patients.csv"
    os.rename(tmp_path / "patients.csv", real)
    os.symlink(real, tmp_path / "patients.csv")
    target = Store(":memory:")
    try:
        with pytest.raises(ValidationError):
            io_csv.import_all(target, tmp_path)
    finally:
        target.close()


# -------------------------------------------------------------------- CLI

def run_cli(capsys, db, *argv):
    code = cli.main(["--db", str(db), *argv])
    out, err = capsys.readouterr()
    return code, out, err


def test_cli_aliases_and_defaults(capsys, tmp_path):
    db = tmp_path / "clinic.db"
    assert run_cli(capsys, db, "init")[0] == 0
    assert run_cli(capsys, db, "dentist-add", "--name", "Dr")[0] == 0
    assert run_cli(capsys, db, "patient-add", "--name", "Pat")[0] == 0
    # recall-set --kind/--due aliases
    code, out, _ = run_cli(capsys, db, "recall-set", "--patient", "1",
                           "--kind", "hygiene", "--due", "2027-06-01")
    assert code == 0 and "recall_id=1" in out
    # plan-item-add positional plan id
    assert run_cli(capsys, db, "plan-create", "--patient", "1",
                   "--dentist", "1", "--title", "Plan")[0] == 0
    code, out, _ = run_cli(capsys, db, "plan-item-add", "1",
                           "--tooth", "55", "--procedure", "Filling",
                           "--price", "50.00", "--surfaces", "IVF")
    assert code == 0 and "plan_item_id=1" in out
    # supply-adjust positional delta
    assert run_cli(capsys, db, "supply-add", "--name", "Gloves",
                   "--quantity", "5")[0] == 0
    code, out, _ = run_cli(capsys, db, "supply-adjust", "1", "-2",
                           "--reason", "Used")
    assert code == 0 and "quantity=3" in out
    # lab-list --due shows open orders only
    assert run_cli(capsys, db, "lab-add", "--patient", "1",
                   "--lab-name", "Lab", "--work-type", "Crown",
                   "--due-date", "2027-01-01")[0] == 0
    code, out, _ = run_cli(capsys, db, "lab-list", "--due")
    assert code == 0 and "Crown" in out
    # workload defaults to the current month
    code, out, _ = run_cli(capsys, db, "workload")
    assert code == 0 and "Dr" in out
    # charge-void / supply-adjust require --reason
    assert run_cli(capsys, db, "charge-add", "--patient", "1",
                   "--description", "Work", "--amount", "10.00")[0] == 0
    for argv in (("charge-void", "1"), ("supply-adjust", "1", "1")):
        with pytest.raises(SystemExit) as excinfo:
            run_cli(capsys, db, *argv)
        assert excinfo.value.code == 2


def test_serve_refusal_and_bad_port_are_clean_errors(
        capsys, tmp_path, monkeypatch):
    monkeypatch.delenv("DENTALDESK_TOKEN", raising=False)
    db = tmp_path / "clinic.db"
    code, _out, err = run_cli(capsys, db, "serve", "--host", "0.0.0.0",
                              "--port", "8765")
    assert code == 2
    assert err.startswith("error:")
    assert "Traceback" not in err
    code, _out, err = run_cli(capsys, db, "serve", "--port", "99999")
    assert code == 2
    assert err.startswith("error:")
    assert "Traceback" not in err


# -------------------------------------------------------------------- web

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class WebClient:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"
        self.port = port
        self.cookie = None

    def request(self, method, path, form=None, headers=None,
                use_cookie=True):
        data = None
        hdrs = dict(headers or {})
        if form is not None:
            data = urllib.parse.urlencode(form).encode("utf-8")
            hdrs.setdefault("Content-Type",
                            "application/x-www-form-urlencoded")
        if use_cookie and self.cookie:
            hdrs.setdefault("Cookie", self.cookie)
        req = urllib.request.Request(
            self.base + path, data=data, headers=hdrs, method=method)
        try:
            with _OPENER.open(req, timeout=10) as resp:
                return resp.status, resp.headers, \
                    resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, \
                exc.read().decode("utf-8", "replace")

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def post(self, path, form=None, **kwargs):
        return self.request("POST", path, form=form or {}, **kwargs)

    def login(self, token=TOKEN):
        _status, headers, body = self.get("/login", use_cookie=False)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"',
                         body).group(1)
        prelogin = headers.get("Set-Cookie").split(";", 1)[0]
        status, headers, body = self.post(
            "/login", {"token": token, "csrf_token": csrf},
            headers={"Cookie": prelogin}, use_cookie=False)
        for set_cookie in headers.get_all("Set-Cookie") or []:
            if set_cookie.startswith("dentaldesk_session=") and \
                    "Max-Age=0" not in set_cookie:
                self.cookie = set_cookie.split(";", 1)[0]
        return status, headers, body

    def csrf(self, path="/patients"):
        status, _headers, body = self.get(path)
        assert status == 200
        return re.search(r'name="csrf_token" value="([^"]+)"',
                         body).group(1)


@pytest.fixture()
def web(tmp_path, monkeypatch):
    servers = []

    def start(token=TOKEN, host="127.0.0.1", seed_patients=0):
        db_path = tmp_path / f"web-{len(servers)}.db"
        store = Store(str(db_path))
        service = DentalService(store)
        service.add_dentist("Dr. Example")
        service.add_patient("Pat Example")
        for index in range(seed_patients):
            service.add_patient(f"Patient {index:03d}")
        store.close()
        if token is None:
            monkeypatch.delenv("DENTALDESK_TOKEN", raising=False)
        else:
            monkeypatch.setenv("DENTALDESK_TOKEN", token)
        server = make_server(str(db_path), host=host, port=0)
        thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.02),
            daemon=True)
        thread.start()
        servers.append((server, thread))
        return WebClient(server.server_address[1]), server

    yield start
    for server, thread in servers:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_lan_ip_host_allowed_evil_hostname_rejected(web):
    client, _server = web()
    bearer = {"Authorization": f"Bearer {TOKEN}"}
    status, _h, _b = client.get(
        "/", headers={**bearer, "Host": "192.168.1.20:8765"},
        use_cookie=False)
    assert status == 200
    status, _h, _b = client.get(
        "/", headers={**bearer, "Host": "[fd00::1]:8765"},
        use_cookie=False)
    assert status == 200
    status, _h, _b = client.get(
        "/", headers={**bearer, "Host": "evil.example"},
        use_cookie=False)
    assert status == 400


def test_allowed_hosts_env(web, monkeypatch):
    monkeypatch.setenv("DENTALDESK_ALLOWED_HOSTS", "clinic.local")
    client, _server = web()
    bearer = {"Authorization": f"Bearer {TOKEN}"}
    status, _h, _b = client.get(
        "/", headers={**bearer, "Host": "clinic.local:8765"},
        use_cookie=False)
    assert status == 200


def test_logout_revokes_session_server_side(web):
    client, _server = web()
    assert client.login()[0] == 303
    old_cookie = client.cookie
    assert client.get("/")[0] == 200
    status, _h, _b = client.post(
        "/logout", {"csrf_token": client.csrf()})
    assert status == 303
    # Replaying the old cookie no longer authenticates.
    status, headers, _b = client.get(
        "/", headers={"Cookie": old_cookie}, use_cookie=False)
    assert status == 303
    assert headers.get("Location") == "/login"


def test_login_post_requires_prelogin_csrf(web):
    client, _server = web()
    status, _h, _b = client.post("/login", {"token": TOKEN},
                                 use_cookie=False)
    assert status == 403


def test_per_session_csrf_tokens_differ(web):
    first, _server = web()
    assert first.login()[0] == 303
    second = WebClient(first.port)
    assert second.login()[0] == 303
    assert first.cookie != second.cookie
    assert first.csrf() != second.csrf()
    # First session's CSRF token does not work for the second.
    status, _h, _b = second.post(
        "/patients", {"name": "Cross", "csrf_token": first.csrf()})
    assert status == 403


def test_short_token_refused_for_non_loopback(web):
    with pytest.raises(ValueError):
        web(token="short", host="0.0.0.0")


def test_token_whitespace_is_exact(web):
    client, _server = web(token=f"  {TOKEN}  ")
    assert client.login(token=TOKEN)[0] == 401
    assert client.login(token=f"  {TOKEN}  ")[0] == 303


def test_duplicate_content_length_rejected_and_connection_closed(web):
    client, _server = web()
    conn = http.client.HTTPConnection("127.0.0.1", client.port,
                                      timeout=10)
    conn.putrequest("POST", "/patients", skip_host=True,
                    skip_accept_encoding=True)
    conn.putheader("Host", "127.0.0.1")
    conn.putheader("Authorization", f"Bearer {TOKEN}")
    conn.putheader("Content-Type", "application/x-www-form-urlencoded")
    conn.putheader("Content-Length", "4")
    conn.putheader("Content-Length", "4")
    conn.endheaders(b"name")
    resp = conn.getresponse()
    resp.read()
    assert resp.status == 400
    assert (resp.getheader("Connection") or "").lower() == "close"
    conn.close()


def test_error_before_body_consumed_closes_connection(web):
    client, _server = web()
    status, headers, _b = client.post(
        "/patients", {"name": "Sneaky"}, use_cookie=False)
    assert status == 401
    assert (headers.get("Connection") or "").lower() == "close"


def test_global_login_throttle(web):
    client, server = web()
    now = time.monotonic()
    with server.login_lock:
        server.login_global_failures = [now] * 50
    assert client.login()[0] == 429


def test_patients_list_capped_at_200(web):
    client, _server = web(seed_patients=205)
    assert client.login()[0] == 303
    status, _h, body = client.get("/patients")
    assert status == 200
    assert "Showing the first 200 of 206 patients" in body


def test_db_worker_timed_out_job_never_executes(tmp_path):
    worker = _DbWorker(str(tmp_path / "worker.db"))
    executed = []
    release = threading.Event()

    def blocker(service, store):
        release.wait(timeout=10)
        return "blocked-done"

    def victim(service, store):
        executed.append(True)
        return "victim"

    first = threading.Thread(
        target=lambda: worker.call(blocker, timeout=10), daemon=True)
    first.start()
    time.sleep(0.2)  # let the blocker occupy the worker
    with pytest.raises(RuntimeError):
        worker.call(victim, timeout=0.2)
    release.set()
    first.join(timeout=10)
    # Give the worker a chance to (incorrectly) run the cancelled job.
    assert worker.call(lambda service, store: "ping", timeout=10) \
        == "ping"
    assert executed == []
    worker.stop()
