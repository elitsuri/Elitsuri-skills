"""Tests for hoteldesk.cli and hoteldesk.web (Builder 4).

CLI flows run through ``main([...])`` against a tmp-path database.
Web tests use a real ThreadingHTTPServer on an ephemeral localhost
port.  Fictional data only.
"""

import http.client
import re
import socket
import sys
import threading
import urllib.parse
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hoteldesk import cli, web  # noqa: E402
from hoteldesk.errors import ValidationError  # noqa: E402
from hoteldesk.services import HotelService  # noqa: E402
from hoteldesk.store import Store  # noqa: E402

CHECK_IN = "2030-06-10"
CHECK_OUT = "2030-06-12"  # two nights at 100.00 = 200.00


# --------------------------------------------------------------------------
# CLI fixtures / helpers
# --------------------------------------------------------------------------

@pytest.fixture()
def db(tmp_path):
    return str(tmp_path / "hoteldesk.db")


@pytest.fixture()
def run(db, capsys):
    def _run(*args, use_db=True):
        argv = (["--db", db] if use_db else []) + [str(a) for a in args]
        code = cli.main(argv)
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return _run


@pytest.fixture()
def seeded(run):
    """One room type (id 1), one room (id 1), one guest (id 1)."""
    assert run("init")[0] == 0
    assert run("room-type", "add", "--name", "Double", "--capacity", 2,
               "--base-rate", "100.00")[0] == 0
    assert run("room", "add", "--room-type-id", 1, "--number", "101",
               "--floor", 1)[0] == 0
    assert run("guest", "add", "--full-name", "Ada Example",
               "--email", "ada@example.com")[0] == 0
    return run


def make_reservation(run, **extra):
    args = ["reservation", "create", "--guest-id", 1, "--room-id", 1,
            "--check-in", CHECK_IN, "--check-out", CHECK_OUT]
    for key, value in extra.items():
        args += [f"--{key.replace('_', '-')}", value]
    return run(*args)


# --------------------------------------------------------------------------
# CLI: setup, settings, inventory
# --------------------------------------------------------------------------

def test_init_creates_db_and_shows_defaults(run, db):
    code, out, _ = run("init")
    assert code == 0
    assert Path(db).exists()
    assert "My Hotel" in out and "USD" in out


def test_init_creates_parent_directories(tmp_path, capsys):
    target = tmp_path / "nested" / "dir" / "hotel.db"
    assert cli.main(["--db", str(target), "init"]) == 0
    capsys.readouterr()
    assert target.exists()


def test_db_flag_after_subcommand(db, capsys):
    assert cli.main(["init", "--db", db]) == 0
    capsys.readouterr()
    assert Path(db).exists()


def test_db_from_environment(tmp_path, monkeypatch, capsys):
    target = tmp_path / "env.db"
    monkeypatch.setenv("HOTELDESK_DB", str(target))
    assert cli.main(["init"]) == 0
    capsys.readouterr()
    assert target.exists()


def test_settings_show_and_set(run):
    run("init")
    code, out, _ = run("settings", "set", "--property-name", "Seaside Inn",
                       "--currency", "EUR", "--tax-bp", 1000)
    assert code == 0 and "Seaside Inn" in out
    code, out, _ = run("settings", "show")
    assert code == 0
    assert "Seaside Inn" in out and "EUR" in out and "1000" in out


def test_settings_set_without_values_errors(run):
    run("init")
    code, _, err = run("settings", "set")
    assert code == 1 and "Error" in err


def test_room_type_add_and_list(run):
    run("init")
    code, out, _ = run("room-type", "add", "--name", "Suite",
                       "--capacity", 4, "--base-rate", "250.50",
                       "--description", "Sea view")
    assert code == 0 and "Suite" in out and "250.50" in out
    code, out, _ = run("room-type", "list")
    assert code == 0 and "Suite" in out


def test_room_type_invalid_money_errors(run):
    run("init")
    code, _, err = run("room-type", "add", "--name", "Bad",
                       "--capacity", 1, "--base-rate", "1,000.00")
    assert code == 1 and err.strip()


def test_room_add_list_status_and_filter(seeded):
    run = seeded
    code, out, _ = run("room", "list")
    assert code == 0 and "101" in out and "clean" in out
    code, out, _ = run("room", "status", 1, "dirty")
    assert code == 0 and "dirty" in out
    code, out, _ = run("room", "list", "--status", "dirty")
    assert "101" in out
    code, out, _ = run("room", "list", "--status", "clean")
    assert "101" not in out


def test_rate_add_list_delete_and_quote_effect(seeded):
    run = seeded
    code, out, _ = run("rate", "add", "--room-type-id", 1,
                       "--name", "High season", "--start-date", "2030-06-01",
                       "--end-date", "2030-06-30", "--nightly-rate", "150.00",
                       "--priority", 5)
    assert code == 0 and "150.00" in out
    code, out, _ = run("quote", "--room-type-id", 1,
                       "--check-in", CHECK_IN, "--check-out", CHECK_OUT)
    assert code == 0 and "300.00" in out  # 2 nights at seasonal rate
    code, out, _ = run("rate", "list", "--room-type-id", 1)
    assert "High season" in out
    code, out, _ = run("rate", "delete", 1)
    assert code == 0 and "deleted" in out
    code, out, _ = run("quote", "--room-type-id", 1,
                       "--check-in", CHECK_IN, "--check-out", CHECK_OUT)
    assert "200.00" in out


def test_guest_add_list_search(seeded):
    run = seeded
    run("guest", "add", "--name", "Bob Sample", "--country", "Exampleland")
    code, out, _ = run("guest", "list")
    assert code == 0 and "Ada Example" in out and "Bob Sample" in out
    code, out, _ = run("guest", "list", "--search", "bob")
    assert "Bob Sample" in out and "Ada Example" not in out


def test_guest_invalid_email_errors(run):
    run("init")
    code, _, err = run("guest", "add", "--full-name", "Bad Email",
                       "--email", "not-an-email")
    assert code == 1 and err.strip()


def test_quote_with_tax(seeded):
    run = seeded
    run("settings", "set", "--tax-bp", 1000)  # 10%
    code, out, _ = run("quote", "--room-type-id", 1,
                       "--check-in", CHECK_IN, "--check-out", CHECK_OUT)
    assert code == 0
    assert "nights: 2" in out
    assert "room_total_cents: 200.00" in out
    assert "tax_cents: 20.00" in out
    assert "grand_total_cents: 220.00" in out


def test_availability_and_capacity_filter(seeded):
    run = seeded
    code, out, _ = run("availability", "--check-in", CHECK_IN,
                       "--check-out", CHECK_OUT, "--guests", 2)
    assert code == 0 and "101" in out
    code, out, _ = run("availability", "--check-in", CHECK_IN,
                       "--check-out", CHECK_OUT, "--guests", 3)
    assert "101" not in out
    assert make_reservation(run)[0] == 0
    code, out, _ = run("availability", "--check-in", CHECK_IN,
                       "--check-out", CHECK_OUT)
    assert "101" not in out


# --------------------------------------------------------------------------
# CLI: reservations and folio
# --------------------------------------------------------------------------

def test_reservation_create_show_list(seeded):
    run = seeded
    code, out, _ = make_reservation(run)
    assert code == 0 and "reserved" in out and "200.00" in out
    code, out, _ = run("reservation", "show", 1)
    assert code == 0 and CHECK_IN in out
    code, out, _ = run("reservation", "list", "--status", "reserved")
    assert CHECK_IN in out
    code, out, _ = run("reservation", "list", "--status", "cancelled")
    assert CHECK_IN not in out
    code, out, _ = run("reservation", "list", "--from-date", "2030-06-01",
                       "--to-date", "2030-06-30")
    assert CHECK_IN in out


def test_reservation_overlap_conflicts(seeded):
    run = seeded
    assert make_reservation(run)[0] == 0
    code, _, err = make_reservation(run)
    assert code == 1 and err.strip()


def test_reservation_over_capacity_errors(seeded):
    code, _, err = make_reservation(seeded, adults=2, children=1)
    assert code == 1 and err.strip()


def test_reservation_deposit_appears_on_folio(seeded):
    run = seeded
    assert make_reservation(run, deposit="50.00")[0] == 0
    code, out, _ = run("folio", 1)
    assert code == 0
    assert "payments_total_cents: 50.00" in out
    assert "balance_cents: 150.00" in out


def test_cancel_early_no_fee(seeded):
    run = seeded
    make_reservation(run)
    code, out, _ = run("reservation", "cancel", 1,
                       "--cancel-date", "2030-05-01")
    assert code == 0 and "cancelled" in out
    code, out, _ = run("folio", 1)
    assert "balance_cents: 0.00" in out


def test_cancel_late_charges_fee(seeded):
    run = seeded
    make_reservation(run)
    code, out, _ = run("reservation", "cancel", 1,
                       "--cancel-date", "2030-06-09")  # 1 day before
    assert code == 0
    code, out, _ = run("folio", 1)
    assert "cancellation_fee" in out
    assert "balance_cents: 100.00" in out  # first night


def test_no_show_charges_first_night(seeded):
    run = seeded
    make_reservation(run)
    code, out, _ = run("reservation", "no-show", 1, "--date", CHECK_IN)
    assert code == 0 and "no_show" in out
    code, out, _ = run("folio", 1)
    assert "balance_cents: 100.00" in out


def test_check_in_out_flow_dirties_room_and_creates_task(seeded):
    run = seeded
    make_reservation(run)
    code, out, _ = run("reservation", "check-in", 1, "--date", CHECK_IN)
    assert code == 0 and "checked_in" in out
    code, out, _ = run("reservation", "check-out", 1, "--date", CHECK_OUT)
    assert code == 0 and "checked_out" in out
    code, out, _ = run("room", "list")
    assert "dirty" in out
    code, out, _ = run("housekeeping", "list")
    assert CHECK_OUT in out


def test_charge_add_and_void(seeded):
    run = seeded
    make_reservation(run)
    code, out, _ = run("charge", "add", "--reservation-id", 1,
                       "--kind", "breakfast", "--amount", "15.00",
                       "--description", "Continental")
    assert code == 0 and "15.00" in out
    code, out, _ = run("folio", 1)
    assert "balance_cents: 215.00" in out
    # charge ids: 1 = room charge, 2 = breakfast
    code, _, _ = run("charge", "void", 2)
    assert code == 0
    code, out, _ = run("folio", 1)
    assert "balance_cents: 200.00" in out


def test_payment_add_and_void(seeded):
    run = seeded
    make_reservation(run)
    code, out, _ = run("payment", "add", "--reservation-id", 1,
                       "--amount", "200.00", "--method", "card",
                       "--reference", "txn-1")
    assert code == 0 and "200.00" in out
    code, out, _ = run("folio", 1)
    assert "balance_cents: 0.00" in out
    assert run("payment", "void", 1)[0] == 0
    code, out, _ = run("folio", 1)
    assert "balance_cents: 200.00" in out


def test_folio_unknown_reservation_errors(seeded):
    code, _, err = seeded("folio", 999)
    assert code == 1 and err.strip()


def test_housekeeping_add_list_status_cleans_room(seeded):
    run = seeded
    run("room", "status", 1, "dirty")
    code, out, _ = run("housekeeping", "add", "--room-id", 1,
                       "--task-date", "2030-06-12", "--assignee", "Sam")
    assert code == 0 and "pending" in out
    code, out, _ = run("housekeeping", "list", "--status", "pending")
    assert "Sam" in out
    code, out, _ = run("housekeeping", "status", 1, "done")
    assert code == 0 and "done" in out
    code, out, _ = run("room", "list")
    assert "clean" in out and "dirty" not in out


def test_maintenance_add_list_status(seeded):
    run = seeded
    code, out, _ = run("maintenance", "add", "--room-id", 1,
                       "--title", "Leaky tap", "--priority", "high")
    assert code == 0 and "Leaky tap" in out
    code, out, _ = run("maintenance", "list", "--status", "open")
    assert "Leaky tap" in out
    code, out, _ = run("maintenance", "status", 1, "resolved",
                       "--date", "2030-06-15")
    assert code == 0 and "resolved" in out and "2030-06-15" in out


# --------------------------------------------------------------------------
# CLI: reports, CSV, demo, errors, serve guard
# --------------------------------------------------------------------------

def test_dashboard_command(seeded):
    run = seeded
    make_reservation(run)
    code, out, _ = run("dashboard", "--date", CHECK_IN)
    assert code == 0
    assert "total_rooms: 1" in out
    assert "arrivals: 1" in out


def test_occupancy_command(seeded):
    run = seeded
    make_reservation(run)
    code, out, _ = run("occupancy", "--start", CHECK_IN, "--end", CHECK_OUT)
    assert code == 0
    assert CHECK_IN in out and "room_nights_sold" in out


def test_arrears_command(seeded):
    run = seeded
    make_reservation(run)
    run("reservation", "check-in", 1, "--date", CHECK_IN)
    run("reservation", "check-out", 1, "--date", CHECK_OUT)
    code, out, _ = run("arrears")
    assert code == 0 and "Ada Example" in out and "200.00" in out


def test_export_stdout_and_file(seeded, tmp_path):
    run = seeded
    code, out, _ = run("export", "guests")
    assert code == 0 and "full_name" in out and "Ada Example" in out
    target = tmp_path / "guests.csv"
    code, out, _ = run("export", "guests", "--out", target)
    assert code == 0 and "Ada Example" in target.read_text(encoding="utf-8")


def test_import_roundtrip(seeded, tmp_path, capsys):
    run = seeded
    target = tmp_path / "guests.csv"
    assert run("export", "guests", "--out", target)[0] == 0
    fresh = str(tmp_path / "fresh.db")
    assert cli.main(["--db", fresh, "init"]) == 0
    capsys.readouterr()
    assert cli.main(["--db", fresh, "import", "guests", str(target)]) == 0
    out = capsys.readouterr().out
    assert "inserted: 1" in out
    assert cli.main(["--db", fresh, "guest", "list"]) == 0
    assert "Ada Example" in capsys.readouterr().out


def test_import_missing_file_errors(run, tmp_path):
    run("init")
    code, _, err = run("import", "guests", tmp_path / "nope.csv")
    assert code == 1 and err.strip()


def test_export_unknown_table_errors(seeded):
    code, _, err = seeded("export", "no_such_table")
    assert code == 1 and err.strip()


def test_demo_seeds_once(run):
    run("init")
    code, out, _ = run("demo")
    assert code == 0 and "room_types: 3" in out and "rooms: 8" in out
    code, out, _ = run("room", "list")
    assert code == 0 and out.count("\n") >= 8
    code, _, err = run("demo")
    assert code == 1 and err.strip()


def test_unknown_command_exits_2(db):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--db", db, "frobnicate"])
    assert exc.value.code == 2


def test_invalid_choice_exits_2(seeded):
    with pytest.raises(SystemExit) as exc:
        cli.main(["room", "status", "1", "spotless"])
    assert exc.value.code == 2


def test_serve_non_localhost_without_token_refused(run, monkeypatch):
    monkeypatch.delenv("HOTELDESK_TOKEN", raising=False)
    run("init")
    code, _, err = run("serve", "--host", "0.0.0.0", "--port", "0")
    assert code == 1 and "token" in err.lower()


# --------------------------------------------------------------------------
# Web fixtures / helpers
# --------------------------------------------------------------------------

@pytest.fixture()
def service(tmp_path):
    store = Store(str(tmp_path / "web.db"))
    svc = HotelService(store)
    svc.add_room_type("Double", 2, "100.00")
    svc.add_room(1, "101", floor=1)
    svc.add_guest("Ada Example", email="ada@example.com")
    yield svc
    store.close()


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


def extract_csrf(page_html):
    match = re.search(r'name="csrf" value="([0-9a-f]+)"', page_html)
    assert match, "no CSRF field rendered"
    return match.group(1)


def fetch_csrf(port, path="/guests"):
    """CSRF token from a rendered form (required on every POST)."""
    status, _, page = request(port, "GET", path)
    assert status == 200
    return extract_csrf(page)


# --------------------------------------------------------------------------
# Web: pages and headers
# --------------------------------------------------------------------------

@pytest.mark.parametrize("path,needle", [
    ("/", "Dashboard"),
    ("/rooms", "101"),
    ("/reservations", "New reservation"),
    ("/guests", "Ada Example"),
    ("/housekeeping", "Housekeeping"),
    ("/reports", "Occupancy"),
])
def test_web_pages_render(service, path, needle):
    with running_server(service) as port:
        status, _, body = request(port, "GET", path)
    assert status == 200 and needle in body


def test_web_security_headers(service):
    with running_server(service) as port:
        _, headers, _ = request(port, "GET", "/")
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "DENY"


def test_web_unknown_path_404(service):
    with running_server(service) as port:
        status, _, body = request(port, "GET", "/nope")
    assert status == 404 and "Traceback" not in body


def test_web_head_and_method_not_allowed(service):
    with running_server(service) as port:
        status, _, body = request(port, "HEAD", "/")
        assert status == 200 and body == ""
        status, _, _ = request(port, "PUT", "/")
        assert status == 405


def test_web_reports_with_range(service):
    with running_server(service) as port:
        status, _, body = request(
            port, "GET", "/reports?start=2030-06-10&end=2030-06-12")
    assert status == 200 and "2030-06-10" in body


def test_web_escapes_guest_names(service):
    service.add_guest("<script>alert(1)</script>")
    with running_server(service) as port:
        status, _, body = request(port, "GET", "/guests")
    assert status == 200
    assert "<script>alert(1)</script>" not in body
    assert "&lt;script&gt;" in body


def test_web_bad_host_header_rejected(service):
    with running_server(service) as port:
        status, _, _ = request(port, "GET", "/",
                               headers={"Host": "evil.example.com"})
    assert status == 400


def test_web_body_too_large_413(service):
    with running_server(service) as port:
        with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
            sock.sendall(
                b"POST /guests/add HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                b"Content-Type: application/x-www-form-urlencoded\r\n"
                b"Content-Length: 2000000\r\nConnection: close\r\n\r\n"
                b"full_name=x")
            response = sock.recv(4096).decode("utf-8", "replace")
    assert " 413 " in response.splitlines()[0]


# --------------------------------------------------------------------------
# Web: auth and CSRF
# --------------------------------------------------------------------------

def test_web_token_required(service):
    with running_server(service, token="s3cret-token") as port:
        assert request(port, "GET", "/")[0] == 401
        status, _, _ = request(
            port, "GET", "/",
            headers={"Authorization": "Bearer wrong"})
        assert status == 401


def test_web_bearer_auth(service):
    with running_server(service, token="s3cret-token") as port:
        status, _, body = request(
            port, "GET", "/",
            headers={"Authorization": "Bearer s3cret-token"})
    assert status == 200 and "Dashboard" in body


def test_web_query_token_sets_httponly_cookie(service):
    with running_server(service, token="s3cret-token") as port:
        status, headers, _ = request(port, "GET", "/?token=s3cret-token")
        assert status == 200
        cookie = headers.get("Set-Cookie", "")
        assert "hoteldesk_token=s3cret-token" in cookie
        assert "HttpOnly" in cookie
        status, _, _ = request(
            port, "GET", "/",
            headers={"Cookie": "hoteldesk_token=s3cret-token"})
        assert status == 200


def test_web_csrf_required_for_cookie_post(service):
    with running_server(service, token="s3cret-token") as port:
        cookie = {"Cookie": "hoteldesk_token=s3cret-token"}
        status, _, _ = request(
            port, "POST", "/guests/add",
            body={"full_name": "No Csrf"}, headers=cookie)
        assert status == 403
        _, _, page = request(port, "GET", "/guests", headers=cookie)
        status, headers, _ = request(
            port, "POST", "/guests/add",
            body={"full_name": "With Csrf", "csrf": extract_csrf(page)},
            headers=cookie)
        assert status == 303 and headers["Location"] == "/guests"
    names = [g["full_name"] for g in service.list_guests()]
    assert "With Csrf" in names and "No Csrf" not in names


def test_web_bearer_post_exempt_from_csrf(service):
    with running_server(service, token="s3cret-token") as port:
        status, _, _ = request(
            port, "POST", "/guests/add", body={"full_name": "Api Guest"},
            headers={"Authorization": "Bearer s3cret-token"})
    assert status == 303
    assert any(g["full_name"] == "Api Guest" for g in service.list_guests())


def test_web_non_localhost_without_token_refused(service):
    with pytest.raises(ValidationError):
        web.make_server(service, "0.0.0.0", 0)
    server = web.make_server(service, "0.0.0.0", 0, token="tok")
    server.server_close()


# --------------------------------------------------------------------------
# Web: form actions
# --------------------------------------------------------------------------

def test_web_post_guest_and_room(service):
    with running_server(service) as port:
        csrf = fetch_csrf(port)
        status, headers, _ = request(
            port, "POST", "/guests/add",
            body={"full_name": "Bob Sample", "email": "bob@example.com",
                  "csrf": csrf})
        assert status == 303 and headers["Location"] == "/guests"
        status, _, _ = request(
            port, "POST", "/rooms/add",
            body={"room_type_id": "1", "number": "102", "floor": "1",
                  "status": "clean", "csrf": csrf})
        assert status == 303
    assert any(g["full_name"] == "Bob Sample" for g in service.list_guests())
    assert any(r["number"] == "102" for r in service.list_rooms())


def test_web_post_room_status(service):
    with running_server(service) as port:
        status, _, _ = request(
            port, "POST", "/rooms/status",
            body={"room_id": "1", "status": "dirty",
                  "csrf": fetch_csrf(port, "/rooms")})
    assert status == 303
    assert service.get_room(1)["status"] == "dirty"


def test_web_post_reservation_lifecycle(service):
    with running_server(service) as port:
        csrf = fetch_csrf(port, "/reservations")
        status, _, _ = request(
            port, "POST", "/reservations/create",
            body={"guest_id": "1", "room_id": "1", "check_in": CHECK_IN,
                  "check_out": CHECK_OUT, "adults": "2", "children": "0",
                  "channel": "direct", "deposit": "0", "csrf": csrf})
        assert status == 303
        assert service.get_reservation(1)["status"] == "reserved"
        status, _, _ = request(
            port, "POST", "/reservations/check-in",
            body={"id": "1", "date": CHECK_IN, "csrf": csrf})
        assert status == 303
        assert service.get_reservation(1)["status"] == "checked_in"
        status, _, _ = request(
            port, "POST", "/reservations/check-out",
            body={"id": "1", "date": CHECK_OUT, "csrf": csrf})
        assert status == 303
    assert service.get_reservation(1)["status"] == "checked_out"
    assert service.get_room(1)["status"] == "dirty"


def test_web_post_reservation_cancel(service):
    service.create_reservation(1, 1, CHECK_IN, CHECK_OUT)
    with running_server(service) as port:
        status, _, _ = request(
            port, "POST", "/reservations/cancel",
            body={"id": "1", "cancel_date": "2030-05-01",
                  "csrf": fetch_csrf(port, "/reservations")})
    assert status == 303
    assert service.get_reservation(1)["status"] == "cancelled"


def test_web_post_charge_and_payment(service):
    service.create_reservation(1, 1, CHECK_IN, CHECK_OUT)
    with running_server(service) as port:
        csrf = fetch_csrf(port, "/reservations")
        status, _, _ = request(
            port, "POST", "/charges/add",
            body={"reservation_id": "1", "kind": "minibar",
                  "amount": "12.00", "description": "Snacks",
                  "csrf": csrf})
        assert status == 303
        status, _, _ = request(
            port, "POST", "/payments/add",
            body={"reservation_id": "1", "amount": "212.00",
                  "method": "card", "csrf": csrf})
        assert status == 303
    assert service.folio(1)["balance_cents"] == 0


def test_web_post_housekeeping_and_maintenance(service):
    task = service.add_housekeeping(1, "2030-06-12")
    with running_server(service) as port:
        csrf = fetch_csrf(port, "/housekeeping")
        status, _, _ = request(
            port, "POST", "/housekeeping/status",
            body={"id": str(task["id"]), "status": "done", "csrf": csrf})
        assert status == 303
        status, _, _ = request(
            port, "POST", "/maintenance/add",
            body={"room_id": "1", "title": "Broken lamp",
                  "priority": "urgent", "csrf": csrf})
        assert status == 303
        status, _, _ = request(
            port, "POST", "/maintenance/status",
            body={"id": "1", "status": "resolved", "csrf": csrf})
        assert status == 303
    assert service.list_housekeeping()[0]["status"] == "done"
    ticket = service.list_maintenance()[0]
    assert ticket["title"] == "Broken lamp" and ticket["status"] == "resolved"


def test_web_post_invalid_input_400_no_traceback(service):
    with running_server(service) as port:
        csrf = fetch_csrf(port, "/rooms")
        status, _, body = request(
            port, "POST", "/rooms/status",
            body={"room_id": "not-a-number", "status": "dirty",
                  "csrf": csrf})
        assert status == 400 and "Traceback" not in body
        status, _, body = request(
            port, "POST", "/reservations/create",
            body={"guest_id": "999", "room_id": "1",
                  "check_in": CHECK_IN, "check_out": CHECK_OUT,
                  "csrf": csrf})
        assert status == 400 and "Traceback" not in body
        status, _, _ = request(port, "POST", "/no-such-action",
                               body={"csrf": csrf})
        assert status == 404
