"""Regression tests for the QA / reviewer findings (C1, H1-H3, M1-M5,
L1-L5 and the --date documentation defect).

Each test names the finding it pins down.  Fictional data only.
"""

import http.client
import re
import sqlite3
import sys
import threading
import urllib.parse
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hoteldesk import cli, io_csv, reports, web  # noqa: E402
from hoteldesk.errors import ConflictError, ValidationError  # noqa: E402
from hoteldesk.services import HotelService  # noqa: E402
from hoteldesk.store import Store  # noqa: E402

CHECK_IN = "2030-06-10"
CHECK_OUT = "2030-06-12"


@pytest.fixture()
def svc(tmp_path):
    store = Store(str(tmp_path / "hotel.db"))
    service = HotelService(store)
    service.update_settings(property_name="Test Hotel", currency="USD",
                            tax_bp=1000)
    double = service.add_room_type("Double", 2, "100.00")
    service.add_room(double["id"], "101", floor=1)
    service.add_room(double["id"], "102", floor=1)
    service.add_guest("Alice Example", "alice@example.com")
    service.add_guest("Bob Sample", "bob@example.com")
    yield service
    store.close()


def book(svc, guest_id=1, room_id=1, check_in=CHECK_IN,
         check_out=CHECK_OUT, **kwargs):
    return svc.create_reservation(guest_id, room_id, check_in, check_out,
                                  **kwargs)


# ----------------------------------------------------------------------
# Web helpers
# ----------------------------------------------------------------------

@contextmanager
def running_server(service, token=None):
    server = web.make_server(service, "127.0.0.1", 0, token=token)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    payload = None
    hdrs = dict(headers or {})
    if body is not None:
        payload = urllib.parse.urlencode(body)
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
    conn.request(method, path, body=payload, headers=hdrs)
    resp = conn.getresponse()
    text = resp.read().decode("utf-8", "replace")
    result = (resp.status, dict(resp.getheaders()), text)
    conn.close()
    return result


def fetch_csrf(port, path="/guests", headers=None):
    status, _, page = request(port, "GET", path, headers=headers)
    assert status == 200
    match = re.search(r'name="csrf" value="([0-9a-f]+)"', page)
    assert match, "no CSRF field rendered"
    return match.group(1)


# ----------------------------------------------------------------------
# QA: docs use --date (CLI flag), --on-date kept as an alias
# ----------------------------------------------------------------------

def test_user_guide_documents_date_flag_not_on_date():
    guide = (Path(__file__).resolve().parents[1]
             / "docs" / "USER_GUIDE.md").read_text(encoding="utf-8")
    for heading in ("reservation check-in ID [--date DATE]",
                    "reservation check-out ID [--date DATE]",
                    "maintenance status ID STATUS [--date DATE]",
                    "dashboard [--date DATE]"):
        assert heading in guide


def test_cli_on_date_alias_still_works(tmp_path, capsys):
    db = str(tmp_path / "cli.db")

    def run(*args):
        code = cli.main(["--db", db] + [str(a) for a in args])
        out, err = capsys.readouterr()
        return code, out, err

    assert run("init")[0] == 0
    assert run("room-type", "add", "--name", "Double", "--capacity", 2,
               "--base-rate", "100.00")[0] == 0
    assert run("room", "add", "--room-type-id", 1, "--number", "101")[0] == 0
    assert run("guest", "add", "--full-name", "Ada Example")[0] == 0
    assert run("reservation", "create", "--guest-id", 1, "--room-id", 1,
               "--check-in", CHECK_IN, "--check-out", CHECK_OUT)[0] == 0
    code, out, _ = run("reservation", "check-in", 1, "--on-date", CHECK_IN)
    assert code == 0 and "checked_in" in out
    code, out, _ = run("dashboard", "--on-date", CHECK_IN)
    assert code == 0


# ----------------------------------------------------------------------
# C1: CSRF in tokenless mode; L4: ?token= POSTs also need CSRF
# ----------------------------------------------------------------------

def test_c1_tokenless_post_without_csrf_refused_and_no_mutation(svc):
    with running_server(svc) as port:
        status, _, _ = request(
            port, "POST", "/guests/add",
            body={"full_name": "Cross Origin"},
            headers={"Origin": "http://evil.example"})
        assert status == 403
        # Even without an Origin header, the token is required.
        status, _, _ = request(port, "POST", "/guests/add",
                               body={"full_name": "No Token"})
        assert status == 403
        # The rendered form token works.
        status, _, _ = request(
            port, "POST", "/guests/add",
            body={"full_name": "Legit Guest", "csrf": fetch_csrf(port)})
        assert status == 303
    names = [g["full_name"] for g in svc.list_guests()]
    assert "Legit Guest" in names
    assert "Cross Origin" not in names and "No Token" not in names


def test_c1_cross_origin_post_refused_even_with_csrf(svc):
    with running_server(svc) as port:
        csrf = fetch_csrf(port)
        status, _, _ = request(
            port, "POST", "/guests/add",
            body={"full_name": "Sneaky", "csrf": csrf},
            headers={"Origin": "http://evil.example"})
        assert status == 403
    assert all(g["full_name"] != "Sneaky" for g in svc.list_guests())


def test_l4_query_token_post_must_pass_csrf(svc):
    with running_server(svc, token="s3cret-token") as port:
        status, _, _ = request(
            port, "POST", "/guests/add?token=s3cret-token",
            body={"full_name": "Query Guest"})
        assert status == 403
        csrf = fetch_csrf(port, "/guests?token=s3cret-token")
        status, _, _ = request(
            port, "POST", "/guests/add?token=s3cret-token",
            body={"full_name": "Query Guest", "csrf": csrf})
        assert status == 303
    assert any(g["full_name"] == "Query Guest" for g in svc.list_guests())


def test_c1_bearer_post_still_exempt_from_csrf(svc):
    with running_server(svc, token="s3cret-token") as port:
        status, _, _ = request(
            port, "POST", "/guests/add", body={"full_name": "Api Guest"},
            headers={"Authorization": "Bearer s3cret-token"})
        assert status == 303


# ----------------------------------------------------------------------
# H1: strict loopback host checks
# ----------------------------------------------------------------------

@pytest.mark.parametrize("host,expected", [
    ("localhost", True),
    ("127.0.0.1", True),
    ("127.0.0.2", True),
    ("127.255.0.9", True),
    ("::1", True),
    ("[::1]", True),
    ("127.evil.example", False),
    ("127.0.0.1.evil.example", False),
    ("127.999.0.1", False),
    ("0.0.0.0", False),
    ("192.168.1.10", False),
    ("evil.example", False),
    ("", False),
])
def test_h1_is_local_host_strict(host, expected):
    assert web._is_local_host(host) is expected


def test_h1_host_header_127_evil_rejected(svc):
    with running_server(svc) as port:
        status, _, _ = request(port, "GET", "/",
                               headers={"Host": "127.evil.example"})
        assert status == 400
        status, _, _ = request(port, "GET", "/",
                               headers={"Host": "127.0.0.2"})
        assert status == 200


def test_h1_bind_127_evil_without_token_refused(svc):
    with pytest.raises(ValidationError):
        web.make_server(svc, "127.evil.example", 0)


# ----------------------------------------------------------------------
# H2: CSV validation + insert in one transaction
# ----------------------------------------------------------------------

def test_h2_concurrent_imports_cannot_double_book(svc):
    text = (
        "guest_id,room_id,check_in,check_out,adults,children,status,"
        "channel,total_room_cents,tax_cents,deposit_cents,"
        "cancellation_fee_cents,notes\n"
        f"1,1,{CHECK_IN},{CHECK_OUT},1,0,reserved,direct,20000,2000,0,0,\n"
    )
    barrier = threading.Barrier(2)
    results = []

    def worker():
        barrier.wait(timeout=10)
        results.append(io_csv.import_table(svc, "reservations", text))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(r["inserted"] for r in results) == [0, 1]
    assert len(svc.list_reservations()) == 1


# ----------------------------------------------------------------------
# H3: first-night snapshot, fee cap, cancel/no-show date bounds
# ----------------------------------------------------------------------

def test_h3_fee_uses_booked_snapshot_not_current_rates(svc):
    reservation = book(svc)
    assert reservation["first_night_cents"] == 10000
    # A huge rate rule added after booking must not inflate the fee.
    svc.add_rate_rule(1, "Surge", CHECK_IN, CHECK_IN, "9999.00",
                      priority=99)
    cancelled = svc.cancel_reservation(reservation["id"],
                                       cancel_date="2030-06-09")
    assert cancelled["cancellation_fee_cents"] == 10000


def test_h3_fee_capped_at_booked_total(svc):
    # Imported row whose snapshot exceeds the booked total.
    text = (
        "guest_id,room_id,check_in,check_out,adults,children,status,"
        "channel,total_room_cents,tax_cents,deposit_cents,"
        "cancellation_fee_cents,first_night_cents,notes\n"
        f"1,1,{CHECK_IN},{CHECK_OUT},1,0,reserved,direct,5000,0,0,0,"
        "999999,\n"
    )
    result = io_csv.import_table(svc, "reservations", text)
    assert result["errors"] == []
    cancelled = svc.cancel_reservation(1, cancel_date="2030-06-09")
    assert cancelled["cancellation_fee_cents"] == 5000
    # No-show fee is capped the same way.
    text2 = text.replace("1,1,", "2,2,")
    assert io_csv.import_table(svc, "reservations", text2)["errors"] == []
    no_show = svc.mark_no_show(2, on_date=CHECK_IN)
    assert no_show["cancellation_fee_cents"] == 5000


def test_h3_cancel_date_bounds(svc):
    reservation = book(svc)
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    with pytest.raises(ValidationError):
        svc.cancel_reservation(reservation["id"], cancel_date=yesterday)
    with pytest.raises(ValidationError):
        svc.cancel_reservation(reservation["id"], cancel_date="2030-06-13")
    # Check-out day itself is still allowed.
    cancelled = svc.cancel_reservation(reservation["id"],
                                       cancel_date=CHECK_OUT)
    assert cancelled["status"] == "cancelled"


def test_h3_no_show_before_check_in_rejected(svc):
    reservation = book(svc)
    with pytest.raises(ConflictError):
        svc.mark_no_show(reservation["id"], on_date="2030-06-09")
    with pytest.raises(ConflictError):
        svc.mark_no_show(reservation["id"])  # today is before check-in
    result = svc.mark_no_show(reservation["id"], on_date=CHECK_IN)
    assert result["status"] == "no_show"
    assert result["cancellation_fee_cents"] == 10000


def test_h3_legacy_database_gains_first_night_column(tmp_path):
    path = str(tmp_path / "legacy.db")
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE reservations ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, guest_id INTEGER, "
        "room_id INTEGER, check_in TEXT, check_out TEXT, "
        "adults INTEGER DEFAULT 1, children INTEGER DEFAULT 0, "
        "status TEXT DEFAULT 'reserved', channel TEXT DEFAULT 'direct', "
        "total_room_cents INTEGER DEFAULT 0, tax_cents INTEGER DEFAULT 0, "
        "deposit_cents INTEGER DEFAULT 0, "
        "cancellation_fee_cents INTEGER DEFAULT 0, "
        "notes TEXT DEFAULT '', "
        "created_at TEXT DEFAULT (datetime('now')))")
    conn.execute(
        "INSERT INTO reservations (guest_id, room_id, check_in, check_out) "
        "VALUES (1, 1, '2030-06-10', '2030-06-12')")
    conn.commit()
    conn.close()
    store = Store(path)
    try:
        columns = [row["name"] for row in
                   store.all("PRAGMA table_info(reservations)")]
        assert "first_night_cents" in columns
        row = store.one("SELECT first_night_cents FROM reservations")
        assert row["first_night_cents"] == 0  # legacy default
    finally:
        store.close()


def test_h3_first_night_csv_round_trip_and_legacy_header(svc):
    book(svc)
    exported = io_csv.export_table(svc.store, "reservations")
    assert "first_night_cents" in exported.splitlines()[0]
    assert ",10000," in exported
    # Legacy header without the column still imports, defaulting to 0.
    legacy = (
        "guest_id,room_id,check_in,check_out,adults,children,status,"
        "channel,total_room_cents,tax_cents,deposit_cents,"
        "cancellation_fee_cents,notes\n"
        "2,2,2030-07-01,2030-07-02,1,0,reserved,direct,10000,1000,0,0,\n"
    )
    result = io_csv.import_table(svc, "reservations", legacy)
    assert result["errors"] == []
    assert svc.get_reservation(2)["first_night_cents"] == 0


# ----------------------------------------------------------------------
# M1: zero-rate rooms; CLI sqlite errors are clean
# ----------------------------------------------------------------------

def test_m1_zero_rate_room_books_cleanly(svc):
    free = svc.add_room_type("Free", 1, "0.00")
    room = svc.add_room(free["id"], "FREE1")
    reservation = svc.create_reservation(1, room["id"], CHECK_IN, CHECK_OUT)
    assert reservation["total_room_cents"] == 0
    assert reservation["first_night_cents"] == 0
    folio = svc.folio(reservation["id"])
    assert folio["charges"] == []
    assert folio["balance_cents"] == 0


def test_m1_cli_sqlite_error_exits_1_without_traceback(tmp_path, capsys):
    # A directory as the database path makes sqlite fail to open it.
    code = cli.main(["--db", str(tmp_path), "init"])
    out, err = capsys.readouterr()
    assert code == 1
    assert "Error" in err and "Traceback" not in err + out


# ----------------------------------------------------------------------
# M2: check-in / check-out / housekeeping state guards
# ----------------------------------------------------------------------

def test_m2_check_in_date_must_be_inside_stay(svc):
    reservation = book(svc)
    for bad in ("2030-06-09", CHECK_OUT, "2030-07-01"):
        with pytest.raises(ConflictError):
            svc.check_in(reservation["id"], on_date=bad)
    with pytest.raises(ConflictError):
        svc.check_in(reservation["id"])  # today is outside the stay
    checked = svc.check_in(reservation["id"], on_date="2030-06-11")
    assert checked["status"] == "checked_in"


@pytest.mark.parametrize("status", ["dirty", "cleaning", "out_of_order"])
def test_m2_check_in_rejects_unclean_room(svc, status):
    reservation = book(svc)
    svc.set_room_status(1, status)
    with pytest.raises(ConflictError):
        svc.check_in(reservation["id"], on_date=CHECK_IN)


def test_m2_second_checked_in_same_room_rejected(svc):
    first = book(svc)
    svc.check_in(first["id"], on_date=CHECK_IN)
    # Overlapping reserved row inserted directly (import/API would
    # refuse it); check-in must still refuse a second occupant.
    svc.store.execute(
        "INSERT INTO reservations (guest_id, room_id, check_in, check_out, "
        "status, total_room_cents, first_night_cents) "
        "VALUES (2, 1, ?, ?, 'reserved', 20000, 10000)",
        (CHECK_IN, CHECK_OUT))
    with pytest.raises(ConflictError):
        svc.check_in(2, on_date=CHECK_IN)


def test_m2_check_out_preserves_out_of_order(svc):
    reservation = book(svc)
    svc.check_in(reservation["id"], on_date=CHECK_IN)
    svc.set_room_status(1, "out_of_order")
    svc.check_out(reservation["id"], on_date=CHECK_OUT)
    assert svc.get_room(1)["status"] == "out_of_order"


def test_m2_housekeeping_done_does_not_clean_occupied_room(svc):
    reservation = book(svc)
    svc.check_in(reservation["id"], on_date=CHECK_IN)
    svc.set_room_status(1, "dirty")
    task = svc.add_housekeeping(1, CHECK_IN)
    svc.set_housekeeping_status(task["id"], "done")
    assert svc.get_room(1)["status"] == "dirty"


# ----------------------------------------------------------------------
# M3: CSV import integrity
# ----------------------------------------------------------------------

def test_m3_settings_import_validated_like_update_settings(svc):
    for text in (
        "key,value\narbitrary_key,whatever\n",
        "key,value\ncurrency,US1\n",
        "key,value\ncurrency,\n",
        "key,value\nproperty_name,\n",
        "key,value\ntax_bp,10001\n",
        "key,value\ntax_bp,-5\n",
    ):
        result = io_csv.import_table(svc, "settings", text)
        assert result["inserted"] == 0 and result["errors"], text
    # Lowercase currency is normalized like update_settings does.
    result = io_csv.import_table(svc, "settings", "key,value\ncurrency,eur\n")
    assert result["errors"] == []
    assert svc.get_settings()["currency"] == "EUR"


def test_m3_explicit_id_capped(svc):
    text = ("id,full_name,email,phone,country,notes\n"
            "1000000001,Too Big,,,,\n")
    result = io_csv.import_table(svc, "guests", text)
    assert result["inserted"] == 0 and result["errors"]
    text = ("id,full_name,email,phone,country,notes\n"
            "1000000000,At Cap,,,,\n")
    result = io_csv.import_table(svc, "guests", text)
    assert result["errors"] == [] and result["inserted"] == 1


def test_m3_charges_on_cancelled_reservation(svc):
    reservation = book(svc)
    svc.cancel_reservation(reservation["id"], cancel_date="2030-06-01")
    header = ("reservation_id,kind,description,amount_cents,"
              "charge_date,voided\n")
    live = header + f"{reservation['id']},breakfast,,1500,2030-06-10,0\n"
    result = io_csv.import_table(svc, "charges", live)
    assert result["inserted"] == 0 and result["errors"]
    # Voided historical room charge round-trips.
    voided = header + f"{reservation['id']},room,,20000,2030-06-10,1\n"
    result = io_csv.import_table(svc, "charges", voided)
    assert result["errors"] == [] and result["inserted"] == 1
    # Negative cancellation fee is rejected.
    negative_fee = header + (
        f"{reservation['id']},cancellation_fee,,-500,2030-06-10,0\n")
    result = io_csv.import_table(svc, "charges", negative_fee)
    assert result["inserted"] == 0 and result["errors"]


def test_m3_deposit_over_grand_total_rejected_in_csv(svc):
    text = (
        "guest_id,room_id,check_in,check_out,adults,children,status,"
        "channel,total_room_cents,tax_cents,deposit_cents,"
        "cancellation_fee_cents,notes\n"
        f"1,1,{CHECK_IN},{CHECK_OUT},1,0,reserved,direct,20000,2000,"
        "999999,0,\n"
    )
    result = io_csv.import_table(svc, "reservations", text)
    assert result["inserted"] == 0 and result["errors"]


# ----------------------------------------------------------------------
# M4: void restrictions, fee sign, deposit cap
# ----------------------------------------------------------------------

def test_m4_room_tax_fee_charges_not_voidable(svc):
    reservation = book(svc)
    charges = {c["kind"]: c for c in svc.folio(reservation["id"])["charges"]}
    for kind in ("room", "tax"):
        with pytest.raises(ConflictError):
            svc.void_charge(charges[kind]["id"])
    extra = svc.add_charge(reservation["id"], "parking", "12.00")
    assert svc.void_charge(extra["id"])["voided"] == 1
    cancelled = book(svc, guest_id=2, room_id=2)
    svc.cancel_reservation(cancelled["id"], cancel_date="2030-06-09")
    fee = svc.folio(cancelled["id"])["charges"][0]
    assert fee["kind"] == "cancellation_fee"
    with pytest.raises(ConflictError):
        svc.void_charge(fee["id"])


def test_m4_negative_cancellation_fee_charge_rejected(svc):
    reservation = book(svc)
    svc.cancel_reservation(reservation["id"], cancel_date="2030-06-01")
    with pytest.raises(ValidationError):
        svc.add_charge(reservation["id"], "cancellation_fee", "-10.00")


def test_m4_deposit_capped_at_grand_total(svc):
    with pytest.raises(ValidationError):
        book(svc, deposit="220.01")  # grand total is 220.00
    reservation = book(svc, deposit="220.00")
    assert reservation["deposit_cents"] == 22000


# ----------------------------------------------------------------------
# M5: occupancy never above 100%; revenue counted once per room-night
# ----------------------------------------------------------------------

def test_m5_overlapping_sold_stays_count_room_once(svc):
    # Checked-out stay plus a reserved stay overlapping it in the
    # same room (possible via import: only active stays block).
    svc.store.execute(
        "INSERT INTO reservations (guest_id, room_id, check_in, check_out, "
        "status, total_room_cents, first_night_cents) VALUES "
        "(1, 1, ?, ?, 'checked_out', 20000, 10000), "
        "(2, 1, ?, ?, 'reserved', 20000, 10000)",
        (CHECK_IN, CHECK_OUT, CHECK_IN, CHECK_OUT))
    # Remove the second room so occupancy would exceed 100% if both
    # stays counted (1 room, 2 stays).
    svc.store.execute("DELETE FROM rooms WHERE id = 2")
    report = reports.occupancy_report(svc, CHECK_IN, "2030-06-11")
    for day in report["days"]:
        assert day["rooms_sold"] == 1
        assert day["occupancy_bp"] == 10000
        assert day["room_revenue_cents"] == 10000
    assert report["totals"]["room_nights_sold"] == 2
    by_type = reports.revenue_by_room_type(svc, CHECK_IN, "2030-06-11")
    assert by_type[0]["room_nights"] == 2
    assert by_type[0]["revenue_cents"] == 20000


# ----------------------------------------------------------------------
# L1: absurdly long integer cells
# ----------------------------------------------------------------------

def test_l1_huge_int_cell_is_validation_error_not_crash(svc):
    huge = "9" * 5000
    text = (f"id,full_name,email,phone,country,notes\n{huge},Huge,,,,\n")
    result = io_csv.import_table(svc, "guests", text)
    assert result["inserted"] == 0 and result["errors"]
    text = ("name,capacity,base_rate_cents,description\n"
            f"Tiny,{huge},1000,\n")
    result = io_csv.import_table(svc, "room_types", text)
    assert result["inserted"] == 0 and result["errors"]


# ----------------------------------------------------------------------
# L2: formula guard exact round-trip
# ----------------------------------------------------------------------

@pytest.mark.parametrize("value", [
    "=cmd", "+cmd", "-cmd", "@cmd", " =cmd", "'=cmd", "''=cmd",
    "' =cmd", "'''@cmd", "O'Brien", "'hello", "plain", "'", "''",
    "\t=cmd", "x=cmd", "'" * 5000 + "=cmd", "'" * 5000,
])
def test_l2_guard_unguard_round_trip(value):
    assert io_csv._unguard_cell(io_csv._guard_cell(value)) == value


def test_l2_apostrophe_formula_text_survives_export_import(svc):
    svc.add_guest("Mallory Example", notes="'=SUM(A1:A2)")
    exported = io_csv.export_table(svc.store, "guests")
    assert "''=SUM(A1:A2)" in exported
    fresh_store = Store(":memory:")
    try:
        result = io_csv.import_table(fresh_store, "guests", exported)
        assert result["errors"] == []
        row = fresh_store.one(
            "SELECT notes FROM guests WHERE full_name = 'Mallory Example'")
        assert row["notes"] == "'=SUM(A1:A2)"
    finally:
        fresh_store.close()


# ----------------------------------------------------------------------
# L3: mixed explicit / auto ids
# ----------------------------------------------------------------------

def test_l3_mixed_explicit_and_auto_ids(svc):
    # Existing guests have ids 1 and 2; the next auto id would be 3,
    # which the file also claims explicitly in the second row.
    text = (
        "id,full_name,email,phone,country,notes\n"
        ",Auto One,,,,\n"
        "3,Explicit Three,,,,\n"
        ",Auto Two,,,,\n"
    )
    result = io_csv.import_table(svc, "guests", text)
    assert result["errors"] == []
    assert result["inserted"] == 3
    ids = sorted(g["id"] for g in svc.list_guests())
    assert ids == [1, 2, 3, 4, 5]
    by_name = {g["full_name"]: g["id"] for g in svc.list_guests()}
    assert by_name["Explicit Three"] == 3


# ----------------------------------------------------------------------
# L4: non-ASCII credentials
# ----------------------------------------------------------------------

def test_l4_non_ascii_token_query_cookie_and_bearer(svc):
    token = "tökén-üñïçødé"
    with running_server(svc, token=token) as port:
        quoted = urllib.parse.quote(token)
        status, headers, _ = request(port, "GET", f"/?token={quoted}")
        assert status == 200
        cookie = headers.get("Set-Cookie", "")
        assert "HttpOnly" in cookie
        cookie_pair = cookie.split(";", 1)[0]
        status, _, _ = request(port, "GET", "/",
                               headers={"Cookie": cookie_pair})
        assert status == 200
        status, _, _ = request(
            port, "GET", "/",
            headers={"Authorization": f"Bearer {token}"})
        assert status == 200
        status, _, _ = request(
            port, "GET", "/",
            headers={"Authorization": "Bearer wrong-tökén"})
        assert status == 401


def test_l4_token_beyond_latin1_via_query(svc):
    token = "token-with-key-🔑"
    with running_server(svc, token=token) as port:
        quoted = urllib.parse.quote(token)
        status, headers, _ = request(port, "GET", f"/?token={quoted}")
        assert status == 200
        cookie_pair = headers.get("Set-Cookie", "").split(";", 1)[0]
        status, _, _ = request(port, "GET", "/",
                               headers={"Cookie": cookie_pair})
        assert status == 200


# ----------------------------------------------------------------------
# L5: quote range cap, web row cap, request timeout
# ----------------------------------------------------------------------

def test_l5_quote_range_capped_at_366_nights(svc):
    quote = svc.quote(1, "2030-01-01", "2031-01-02")  # 366 nights
    assert quote["nights"] == 366
    with pytest.raises(ValidationError):
        svc.quote(1, "2030-01-01", "2031-01-03")  # 367 nights
    with pytest.raises(ValidationError):
        svc.create_reservation(1, 1, "2030-01-01", "2031-01-03")


def test_l5_web_table_row_cap_with_note(svc):
    rows = [{"id": i, "full_name": f"Guest {i}"} for i in range(501)]
    html_text = web._table(rows)
    assert "Showing first 500 of 501 records." in html_text
    assert html_text.count("<tr>") == 501  # header + 500 data rows
    assert "Showing first" not in web._table(rows[:3])


def test_l5_web_guests_page_caps_rendered_rows(svc):
    svc.store.execute(
        "INSERT INTO guests (full_name) VALUES "
        + ", ".join(f"('Bulk {i}')" for i in range(600)))
    with running_server(svc) as port:
        status, _, body = request(port, "GET", "/guests")
        assert status == 200
        assert "Showing first 500 of 602 records." in body


def test_l5_request_timeout_configured():
    assert web.REQUEST_TIMEOUT_SECONDS > 0
