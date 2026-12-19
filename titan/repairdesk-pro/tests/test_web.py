"""Web UI / API tests for RepairDesk Pro.

These start the real server (``web.make_server``) on an ephemeral
loopback port against a temporary database seeded through the real
services layer, and drive it over HTTP with ``http.client``.
"""

from __future__ import annotations

import http.client
import json
import re
import threading
import urllib.parse

import pytest

from repairdesk import services, web
from repairdesk.store import Store

TOKEN = "test-token-not-a-real-secret"
XSS_NAME = '<script>alert("xss")</script>'


@pytest.fixture()
def db_path(tmp_path):
    path = str(tmp_path / "repairdesk.db")
    with Store(path) as store:
        customer = services.add_customer(store, XSS_NAME)
        device = services.add_device(store, customer["id"], "phone")
        services.add_part(store, "DEMO-SCR-1", "Screen", 4990, stock_qty=3)
        ticket = services.open_ticket(store, device["id"], "Cracked screen")
    return path, ticket["id"]


@pytest.fixture()
def server(db_path):
    path, ticket_id = db_path
    srv = web.make_server(path, host="127.0.0.1", port=0, token=TOKEN)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv, srv.server_address[1], ticket_id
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


def login(port):
    body = urllib.parse.urlencode({"token": TOKEN})
    status, headers, _ = request(
        port,
        "POST",
        "/login",
        body,
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert status == 303
    cookie = headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    return cookie.split(";", 1)[0]


def csrf_from(port, cookie, ticket_id):
    status, _, data = request(
        port, "GET", f"/tickets/{ticket_id}", headers={"Cookie": cookie}
    )
    assert status == 200
    match = re.search(rb'name="csrf" value="([^"]+)"', data)
    assert match
    return match.group(1).decode()


# -- bind / token policy ------------------------------------------------


def test_non_loopback_without_token_refused(db_path, monkeypatch):
    monkeypatch.delenv("REPAIRDESK_TOKEN", raising=False)
    with pytest.raises(ValueError):
        web.make_server(db_path[0], host="0.0.0.0", port=0, token=None)
    with pytest.raises(ValueError):
        web.resolve_token("192.168.1.10", None)


def test_loopback_generates_ephemeral_token(db_path, monkeypatch, capsys):
    monkeypatch.delenv("REPAIRDESK_TOKEN", raising=False)
    srv = web.make_server(db_path[0], host="127.0.0.1", port=0, token=None)
    try:
        assert srv.token and len(srv.token) >= 32
        out = capsys.readouterr().out
        assert out.count(srv.token) == 1  # printed exactly once
    finally:
        srv.server_close()


def test_env_token_used(db_path, monkeypatch):
    monkeypatch.setenv("REPAIRDESK_TOKEN", "env-token-long-enough")
    srv = web.make_server(db_path[0], host="0.0.0.0", port=0, token=None)
    try:
        assert srv.token == "env-token-long-enough"
    finally:
        srv.server_close()


# -- authentication ------------------------------------------------------


def test_unauthenticated_page_redirects_to_login(server):
    _, port, _ = server
    status, headers, _ = request(port, "GET", "/")
    assert status == 303
    assert headers["location"] == "/login"


def test_unauthenticated_api_is_401(server):
    _, port, _ = server
    status, headers, data = request(port, "GET", "/api/tickets")
    assert status == 401
    assert json.loads(data)["error"] == "unauthorized"
    # A session cookie alone must not authenticate the API.
    cookie = login(port)
    status, _, _ = request(
        port, "GET", "/api/tickets", headers={"Cookie": cookie}
    )
    assert status == 401


def test_login_flow_and_bad_token(server):
    _, port, _ = server
    body = urllib.parse.urlencode({"token": "wrong"})
    status, _, _ = request(
        port,
        "POST",
        "/login",
        body,
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert status == 401
    cookie = login(port)
    status, _, data = request(port, "GET", "/", headers={"Cookie": cookie})
    assert status == 200
    assert b"Dashboard" in data


def test_failed_auth_throttling(server):
    _, port, _ = server
    body = urllib.parse.urlencode({"token": "wrong"})
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    for _ in range(web.AUTH_FAILURE_LIMIT):
        status, _, _ = request(port, "POST", "/login", body, headers)
        assert status == 401
    status, _, _ = request(port, "POST", "/login", body, headers)
    assert status == 429
    # Even the correct token is refused while throttled.
    good = urllib.parse.urlencode({"token": TOKEN})
    status, _, _ = request(port, "POST", "/login", good, headers)
    assert status == 429


# -- pages, CSRF, XSS -----------------------------------------------------


def test_pages_render_and_escape_user_data(server):
    _, port, ticket_id = server
    cookie = login(port)
    for path in ("/", "/tickets", f"/tickets/{ticket_id}",
                 "/customers", "/parts", "/arrears", "/overdue"):
        status, _, _ = request(port, "GET", path, headers={"Cookie": cookie})
        assert status == 200, path
    status, _, data = request(
        port, "GET", "/customers", headers={"Cookie": cookie}
    )
    assert b"<script>alert" not in data
    assert b"&lt;script&gt;" in data


def test_status_form_requires_csrf(server):
    _, port, ticket_id = server
    cookie = login(port)
    headers = {
        "Cookie": cookie,
        "Content-Type": "application/x-www-form-urlencoded",
    }
    body = urllib.parse.urlencode({"status": "diagnosing"})
    status, _, _ = request(
        port, "POST", f"/tickets/{ticket_id}/status", body, headers
    )
    assert status == 403

    csrf = csrf_from(port, cookie, ticket_id)
    body = urllib.parse.urlencode({"status": "diagnosing", "csrf": csrf})
    status, resp_headers, _ = request(
        port, "POST", f"/tickets/{ticket_id}/status", body, headers
    )
    assert status == 303
    assert resp_headers["location"] == f"/tickets/{ticket_id}"


def test_security_headers_present(server):
    _, port, _ = server
    _, headers, _ = request(port, "GET", "/login")
    assert headers["content-security-policy"].startswith("default-src 'self'")
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "no-referrer"


def test_bad_host_rejected(server):
    _, port, _ = server
    status, _, _ = request(
        port, "GET", "/login", headers={"Host": "evil.example.com"}
    )
    assert status == 400


# -- JSON API ---------------------------------------------------------------


def test_bearer_api_reads_and_status_change(server):
    _, port, ticket_id = server
    auth = {"Authorization": f"Bearer {TOKEN}"}
    status, _, data = request(port, "GET", "/api/dashboard", headers=auth)
    assert status == 200
    assert isinstance(json.loads(data), dict)

    status, _, data = request(port, "GET", "/api/tickets", headers=auth)
    assert status == 200
    assert [t["id"] for t in json.loads(data)] == [ticket_id]

    status, _, data = request(
        port, "GET", f"/api/tickets/{ticket_id}", headers=auth
    )
    assert status == 200
    assert json.loads(data)["ticket"]["status"] == "received"

    status, _, data = request(
        port,
        "POST",
        f"/api/tickets/{ticket_id}/status",
        json.dumps({"status": "diagnosing"}),
        {**auth, "Content-Type": "application/json"},
    )
    assert status == 200
    assert json.loads(data)["ticket"]["status"] == "diagnosing"

    # Illegal transition is a clean 400, not a crash.
    status, _, data = request(
        port,
        "POST",
        f"/api/tickets/{ticket_id}/status",
        json.dumps({"status": "delivered"}),
        {**auth, "Content-Type": "application/json"},
    )
    assert status == 400
    assert "error" in json.loads(data)


def test_api_rejects_wrong_bearer(server):
    _, port, _ = server
    status, _, _ = request(
        port, "GET", "/api/tickets",
        headers={"Authorization": "Bearer nope"},
    )
    assert status == 401


# -- body limits --------------------------------------------------------------


def test_oversized_body_413(server):
    _, port, ticket_id = server
    big = json.dumps({"status": "diagnosing", "pad": "x" * (70 * 1024)})
    status, _, _ = request(
        port,
        "POST",
        f"/api/tickets/{ticket_id}/status",
        big,
        {"Authorization": f"Bearer {TOKEN}",
         "Content-Type": "application/json"},
    )
    assert status == 413


def test_invalid_content_length_no_crash(server):
    _, port, ticket_id = server
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest("POST", f"/api/tickets/{ticket_id}/status")
    conn.putheader("Authorization", f"Bearer {TOKEN}")
    conn.putheader("Content-Length", "not-a-number")
    conn.endheaders()
    resp = conn.getresponse()
    resp.read()
    conn.close()
    assert resp.status == 400
    # Server is still alive afterwards.
    status, _, _ = request(
        port, "GET", "/api/tickets",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert status == 200
