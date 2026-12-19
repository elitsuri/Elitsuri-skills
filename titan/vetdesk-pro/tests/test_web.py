"""HTTP-level tests for vetdesk.web (real server on an ephemeral port)."""

import datetime
import http.client
import json
import threading

import pytest

from vetdesk import services, web
from vetdesk.store import Store

TOKEN = "test-token-0123456789"
SECURITY_HEADERS = [
    "X-Content-Type-Options",
    "X-Frame-Options",
    "Content-Security-Policy",
    "Referrer-Policy",
    "Cache-Control",
]


@pytest.fixture()
def server(tmp_path):
    db = str(tmp_path / "vetdesk.db")
    today = datetime.date.today().isoformat()
    with Store(db) as store:
        services.seed_demo(store)
        owner_id = store.list_owners()[0]["id"]
        evil = services.add_pet(
            store, owner_id, "<script>alert(1)</script>", "dog")
        # Put the evil-named pet on today's schedule so the dashboard
        # renders its name too (vet 2, late slot, no seed conflict).
        services.book_appointment(
            store, evil["id"], 2, f"{today}T23:00", f"{today}T23:30",
            "Checkup")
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
    if isinstance(body, (dict, list)):
        body = json.dumps(body)
        hdrs.setdefault("Content-Type", "application/json")
    conn.request(method, path, body=body, headers=hdrs)
    resp = conn.getresponse()
    data = resp.read().decode("utf-8", "replace")
    result = (resp.status, resp.getheaders(), data)
    conn.close()
    return result


def header_values(headers, name):
    return [v for k, v in headers if k.lower() == name.lower()]


def post_json(port, path, payload, headers=None, auth=True):
    hdrs = {"X-VetDesk-Request": "1"}
    hdrs.update(headers or {})
    return request(port, "POST", path, body=payload, headers=hdrs, auth=auth)


# --------------------------------------------------------------------------
# Authentication
# --------------------------------------------------------------------------

def test_no_token_401_no_data_leak(port):
    status, _, body = request(port, "GET", "/", auth=False)
    assert status == 401
    assert body.strip() == "Unauthorized"
    assert "Demo" not in body


def test_no_token_api_401(port):
    status, _, body = request(port, "GET", "/api/dashboard", auth=False)
    assert status == 401
    assert "owners" not in body


def test_wrong_token_401(port):
    status, _, _ = request(
        port, "GET", "/", headers={"Authorization": "Bearer wrong"},
        auth=False)
    assert status == 401


def test_bearer_token_200(port):
    status, _, body = request(port, "GET", "/")
    assert status == 200
    assert "VetDesk Pro" in body


def test_query_token_sets_hardened_cookie(port):
    status, headers, _ = request(port, "GET", f"/?token={TOKEN}", auth=False)
    assert status == 200
    cookies = header_values(headers, "Set-Cookie")
    assert len(cookies) == 1
    assert cookies[0].startswith(f"vetdesk_token={TOKEN}")
    assert "HttpOnly" in cookies[0]
    assert "SameSite=Strict" in cookies[0]


def test_cookie_auth_200(port):
    status, _, _ = request(
        port, "GET", "/pets",
        headers={"Cookie": f"vetdesk_token={TOKEN}"}, auth=False)
    assert status == 200


def test_wrong_cookie_401(port):
    status, _, _ = request(
        port, "GET", "/pets",
        headers={"Cookie": "vetdesk_token=nope"}, auth=False)
    assert status == 401


def test_env_token_used_when_arg_none(tmp_path, monkeypatch):
    monkeypatch.setenv("VETDESK_TOKEN", "env-secret-token")
    srv = web.make_server(str(tmp_path / "x.db"), port=0, token=None)
    try:
        assert srv.vetdesk_token == "env-secret-token"
        assert srv.vetdesk_token_generated is False
    finally:
        srv.server_close()


def test_generated_token_when_nothing_configured(tmp_path, monkeypatch):
    monkeypatch.delenv("VETDESK_TOKEN", raising=False)
    srv = web.make_server(str(tmp_path / "x.db"), port=0, token=None)
    try:
        assert srv.vetdesk_token_generated is True
        assert len(srv.vetdesk_token) >= 24
    finally:
        srv.server_close()


# --------------------------------------------------------------------------
# Host check / methods / limits / headers
# --------------------------------------------------------------------------

def test_wrong_host_403(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest("GET", "/", skip_host=True)
    conn.putheader("Host", "evil.example.com")
    conn.putheader("Authorization", f"Bearer {TOKEN}")
    conn.endheaders()
    resp = conn.getresponse()
    resp.read()
    conn.close()
    assert resp.status == 403


def test_localhost_host_allowed(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest("GET", "/", skip_host=True)
    conn.putheader("Host", f"localhost:{port}")
    conn.putheader("Authorization", f"Bearer {TOKEN}")
    conn.endheaders()
    resp = conn.getresponse()
    resp.read()
    conn.close()
    assert resp.status == 200


@pytest.mark.parametrize("method", ["PUT", "DELETE", "PATCH", "OPTIONS"])
def test_unsupported_methods_405(port, method):
    status, headers, _ = request(port, method, "/")
    assert status == 405
    assert header_values(headers, "Allow") == ["GET, POST"]


def test_oversized_body_413(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest("POST", "/api/payments")
    conn.putheader("Authorization", f"Bearer {TOKEN}")
    conn.putheader("X-VetDesk-Request", "1")
    conn.putheader("Content-Type", "application/json")
    conn.putheader("Content-Length", str(web.MAX_BODY_BYTES + 1))
    conn.endheaders()
    resp = conn.getresponse()
    resp.read()
    conn.close()
    assert resp.status == 413


def test_negative_content_length_400_no_crash(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest("POST", "/api/payments")
    conn.putheader("Authorization", f"Bearer {TOKEN}")
    conn.putheader("X-VetDesk-Request", "1")
    conn.putheader("Content-Length", "-5")
    conn.endheaders()
    resp = conn.getresponse()
    resp.read()
    conn.close()
    assert resp.status == 400
    # Server is still alive afterwards.
    status, _, _ = request(port, "GET", "/")
    assert status == 200


@pytest.mark.parametrize("path,auth", [("/", True), ("/", False),
                                       ("/api/dashboard", True)])
def test_security_headers_exactly_once(port, path, auth):
    _, headers, _ = request(port, "GET", path, auth=auth)
    for name in SECURITY_HEADERS:
        assert len(header_values(headers, name)) == 1, name
    assert header_values(headers, "X-Content-Type-Options") == ["nosniff"]
    assert header_values(headers, "X-Frame-Options") == ["DENY"]
    assert header_values(headers, "Cache-Control") == ["no-store"]
    csp = header_values(headers, "Content-Security-Policy")[0]
    assert "default-src 'self'" in csp


# --------------------------------------------------------------------------
# HTML pages and escaping
# --------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["/", "/pets", "/schedule",
                                  "/vaccinations/due", "/arrears",
                                  "/supplies"])
def test_html_pages_200(port, path):
    status, headers, body = request(port, "GET", path)
    assert status == 200
    assert "text/html" in header_values(headers, "Content-Type")[0]
    assert "VetDesk Pro" in body


def test_dashboard_shows_counts_and_arrears(port):
    _, _, body = request(port, "GET", "/")
    assert "105.00" in body  # seeded arrears total, formatted from cents


def test_pet_name_escaped_on_dashboard(port):
    _, _, body = request(port, "GET", "/")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "<script>" not in body


def test_pet_name_escaped_on_pets_and_detail(port):
    _, _, body = request(port, "GET", "/pets")
    assert "&lt;script&gt;" in body
    assert "<script>" not in body
    _, _, pets_body = request(port, "GET", "/api/pets")
    evil_id = next(p["id"] for p in json.loads(pets_body)["pets"]
                   if "script" in p["name"])
    status, _, detail = request(port, "GET", f"/pet?id={evil_id}")
    assert status == 200
    assert "&lt;script&gt;" in detail
    assert "<script>" not in detail


def test_supplies_page_lists_stock(port):
    _, _, body = request(port, "GET", "/supplies")
    assert "Demo Syringe" in body


def test_unknown_route_404(port):
    status, _, _ = request(port, "GET", "/no-such-page")
    assert status == 404


def test_pet_missing_id_400(port):
    status, _, _ = request(port, "GET", "/pet")
    assert status == 400


def test_pet_bad_id_400(port):
    status, _, _ = request(port, "GET", "/api/pet?id=abc")
    assert status == 400


def test_pet_not_found_404(port):
    status, _, _ = request(port, "GET", "/api/pet?id=999999")
    assert status == 404


# --------------------------------------------------------------------------
# JSON API reads
# --------------------------------------------------------------------------

def test_api_dashboard_shape(port):
    status, headers, body = request(port, "GET", "/api/dashboard")
    assert status == 200
    assert "application/json" in header_values(headers, "Content-Type")[0]
    data = json.loads(body)
    assert data["owners"] == 3
    assert data["pets"] == 5  # 4 seeded + evil-named pet
    assert data["total_arrears_cents"] == 10500


def test_api_pets_shape(port):
    _, _, body = request(port, "GET", "/api/pets")
    pets = json.loads(body)["pets"]
    assert len(pets) == 5
    assert all("name" in p and "species" in p for p in pets)


def test_api_pet_detail_shape(port):
    _, _, body = request(port, "GET", "/api/pet?id=1")
    data = json.loads(body)
    assert data["pet"]["id"] == 1
    assert data["owner"]["name"]
    assert data["balance_cents"] == 10500
    assert isinstance(data["vaccinations"], list)
    assert isinstance(data["charges"], list)
    assert isinstance(data["payments"], list)


def test_api_schedule_shape(port):
    today = datetime.date.today().isoformat()
    _, _, body = request(port, "GET", f"/api/schedule?date={today}")
    data = json.loads(body)
    assert data["date"] == today
    assert len(data["appointments"]) >= 2
    assert all("pet_name" in a for a in data["appointments"])


def test_api_vaccinations_due_shape(port):
    _, _, body = request(port, "GET", "/api/vaccinations/due")
    rows = json.loads(body)["vaccinations"]
    assert rows and any(r["overdue"] for r in rows)


def test_api_arrears_shape(port):
    _, _, body = request(port, "GET", "/api/arrears")
    rows = json.loads(body)["arrears"]
    assert rows[0]["balance_cents"] == 10500
    assert rows[0]["pet_name"]


# --------------------------------------------------------------------------
# JSON API writes + CSRF
# --------------------------------------------------------------------------

BOOKING = {"pet_id": 1, "vet_id": 1,
           "starts_at": "2030-01-01T09:00", "ends_at": "2030-01-01T09:30",
           "reason": "Checkup"}


def test_post_appointment_201_then_overlap_409(port):
    status, _, body = post_json(port, "/api/appointments", BOOKING)
    assert status == 201
    assert json.loads(body)["appointment"]["status"] == "scheduled"
    overlap = dict(BOOKING, starts_at="2030-01-01T09:15",
                   ends_at="2030-01-01T09:45")
    status, _, _ = post_json(port, "/api/appointments", overlap)
    assert status == 409


def test_post_back_to_back_appointment_201(port):
    assert post_json(port, "/api/appointments", BOOKING)[0] == 201
    nxt = dict(BOOKING, starts_at="2030-01-01T09:30",
               ends_at="2030-01-01T10:00")
    assert post_json(port, "/api/appointments", nxt)[0] == 201


def test_post_without_csrf_header_or_cookie_403(port):
    # Bearer token alone is not enough for a state change.
    status, _, _ = request(port, "POST", "/api/appointments", body=BOOKING)
    assert status == 403


def test_post_query_token_alone_403(port):
    status, _, _ = request(
        port, "POST", f"/api/appointments?token={TOKEN}",
        body=BOOKING, auth=False)
    assert status == 403


def test_post_body_token_never_sole_auth(port):
    payload = dict(BOOKING, token=TOKEN)
    status, _, _ = request(
        port, "POST", "/api/appointments", body=payload,
        headers={"X-VetDesk-Request": "1"}, auth=False)
    assert status == 401


def test_post_with_cookie_auth_no_header_403(port):
    # Cookie auth alone is never sufficient for a POST (CSRF): the
    # X-VetDesk-Request header is always required.
    status, _, _ = request(
        port, "POST", "/api/appointments", body=BOOKING,
        headers={"Cookie": f"vetdesk_token={TOKEN}"}, auth=False)
    assert status == 403


def test_post_appointment_validation_400(port):
    status, _, _ = post_json(port, "/api/appointments",
                             {"pet_id": 1, "vet_id": 1})
    assert status == 400


def test_post_appointment_unknown_pet_404(port):
    status, _, _ = post_json(port, "/api/appointments",
                             dict(BOOKING, pet_id=999999))
    assert status == 404


def test_post_bad_json_400(port):
    status, _, _ = request(
        port, "POST", "/api/appointments", body="{not json",
        headers={"X-VetDesk-Request": "1",
                 "Content-Type": "application/json"})
    assert status == 400


def test_post_status_transition_and_illegal_jump(port):
    _, _, body = post_json(port, "/api/appointments", BOOKING)
    appt_id = json.loads(body)["appointment"]["id"]
    status, _, body = post_json(port, "/api/appointments/status",
                                {"id": appt_id, "status": "checked_in"})
    assert status == 200
    assert json.loads(body)["appointment"]["status"] == "checked_in"
    # checked_in -> completed skips in_progress: conflict.
    status, _, _ = post_json(port, "/api/appointments/status",
                             {"id": appt_id, "status": "completed"})
    assert status == 409


def test_post_payment_201_updates_balance(port):
    status, _, body = post_json(
        port, "/api/payments",
        {"pet_id": 1, "amount_cents": 10500, "method": "card",
         "paid_date": datetime.date.today().isoformat(), "note": "Settled"})
    assert status == 201
    assert json.loads(body)["payment"]["amount_cents"] == 10500
    _, _, body = request(port, "GET", "/api/pet?id=1")
    assert json.loads(body)["balance_cents"] == 0


def test_post_payment_float_amount_400(port):
    status, _, _ = post_json(
        port, "/api/payments",
        {"pet_id": 1, "amount_cents": 10.5, "method": "card"})
    assert status == 400


def test_post_unknown_route_404(port):
    status, _, _ = post_json(port, "/api/unknown", {})
    assert status == 404
