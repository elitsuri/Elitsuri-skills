"""Real-HTTP tests for the DentalDesk Pro web interface.

Each test runs ``make_server`` on an ephemeral loopback port and talks to
it with urllib (plus ``http.client`` for malformed-header cases).
"""

import http.client
import inspect
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta

import pytest

from dentaldesk.services import DentalService
from dentaldesk.store import Store
from dentaldesk.web import make_server

TOKEN = "test-token-not-a-real-secret"
FUTURE = (date.today() + timedelta(days=7)).isoformat()
TODAY = date.today().isoformat()

SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "content-security-policy": "default-src 'self'; style-src 'unsafe-inline'",
    "cache-control": "no-store",
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers  # http.client.HTTPMessage
        self.body = body

    def header(self, name):
        return self.headers.get(name)

    def header_values(self, name):
        return self.headers.get_all(name) or []


class Client:
    """Minimal cookie/bearer-aware HTTP client for one running server."""

    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"
        self.cookie = None

    def request(self, method, path, form=None, headers=None, raw=None,
                use_cookie=True):
        data = raw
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
                return Response(resp.status, resp.headers,
                                resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            return Response(exc.code, exc.headers,
                            exc.read().decode("utf-8", "replace"))

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def post(self, path, form=None, **kwargs):
        return self.request("POST", path, form=form or {}, **kwargs)

    def login(self, token=TOKEN):
        # Login is CSRF-protected: fetch the form (pre-login cookie +
        # token) first, then submit both.
        page = self.get("/login", use_cookie=False)
        match = re.search(r'name="csrf_token" value="([^"]+)"', page.body)
        prelogin = page.header("Set-Cookie")
        headers = {}
        if prelogin:
            headers["Cookie"] = prelogin.split(";", 1)[0]
        form = {"token": token}
        if match:
            form["csrf_token"] = match.group(1)
        resp = self.post("/login", form, headers=headers,
                         use_cookie=False)
        for set_cookie in resp.header_values("Set-Cookie"):
            if set_cookie.startswith("dentaldesk_session=") and \
                    "Max-Age=0" not in set_cookie:
                self.cookie = set_cookie.split(";", 1)[0]
        return resp

    def csrf(self, path="/patients"):
        resp = self.get(path)
        assert resp.status == 200, resp.body
        match = re.search(r'name="csrf_token" value="([^"]+)"', resp.body)
        assert match, "no CSRF token embedded in form"
        return match.group(1)

    def bearer(self):
        return {"Authorization": f"Bearer {TOKEN}"}


def _invoke(func, candidates):
    """Call a service method with whichever candidate names it accepts."""
    params = inspect.signature(func).parameters
    return func(**{k: v for k, v in candidates.items() if k in params})


def _seed(db_path):
    """Create one dentist and one patient; return (patient_id, dentist_id)."""
    store = Store(str(db_path))
    try:
        service = DentalService(store)
        dentist_id = _invoke(service.add_dentist, {
            "name": "Dr. Ada Molar", "full_name": "Dr. Ada Molar",
            "specialty": "General dentistry", "specialization": "General",
            "phone": "050-1000001", "email": "ada@example.com",
        })
        patient_id = _invoke(service.add_patient, {
            "name": "Pat Example", "full_name": "Pat Example",
            "phone": "050-2000001", "email": "pat@example.com",
            "dob": "1990-05-04", "birth_date": "1990-05-04",
            "date_of_birth": "1990-05-04", "notes": "",
        })
        if not isinstance(dentist_id, int):
            dentist_id = service.list_dentists()[0]["id"]
        if not isinstance(patient_id, int):
            patient_id = service.list_patients()[0]["id"]
        return patient_id, dentist_id
    finally:
        close = getattr(store, "close", None)
        if callable(close):
            close()


@pytest.fixture()
def start(tmp_path, monkeypatch):
    """Factory: start(token=TOKEN|None, seed=True) -> (Client, ids)."""
    servers = []
    counter = {"n": 0}

    def _start(token=TOKEN, seed=True, host="127.0.0.1"):
        counter["n"] += 1
        db_path = tmp_path / f"dental-{counter['n']}.db"
        ids = _seed(db_path) if seed else (None, None)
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
        return Client(server.server_address[1]), ids

    yield _start
    for server, thread in servers:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture()
def client(start):
    c, _ids = start()
    return c


@pytest.fixture()
def authed(start):
    c, ids = start()
    assert c.login().status == 303
    return c, ids


def _book(client, patient_id, dentist_id, **overrides):
    form = {
        "csrf_token": client.csrf("/appointments"),
        "patient_id": str(patient_id),
        "dentist_id": str(dentist_id),
        "date": FUTURE,
        "start_time": "10:00",
        "duration_minutes": "30",
        "treatment": "Checkup and clean",
    }
    form.update(overrides)
    return client.post("/appointments", form)


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------

def test_unauthenticated_dashboard_redirects_to_login(client):
    resp = client.get("/")
    assert resp.status == 303
    assert resp.header("Location") == "/login"


@pytest.mark.parametrize("path", ["/patients", "/appointments",
                                  "/arrears", "/recalls"])
def test_unauthenticated_pages_redirect_to_login(client, path):
    resp = client.get(path)
    assert resp.status == 303
    assert resp.header("Location") == "/login"


def test_login_page_shows_form_without_leaking_token(client):
    resp = client.get("/login")
    assert resp.status == 200
    assert 'name="token"' in resp.body
    assert TOKEN not in resp.body


def test_wrong_token_login_is_401(client):
    resp = client.login("wrong-token")
    assert resp.status == 401
    assert "Invalid" in resp.body


def test_correct_login_sets_hardened_cookie(client):
    resp = client.login()
    assert resp.status == 303
    assert resp.header("Location") == "/"
    set_cookie = resp.header("Set-Cookie")
    assert "HttpOnly" in set_cookie
    assert "SameSite=Strict" in set_cookie
    assert "Path=/" in set_cookie
    cookie_value = set_cookie.split(";", 1)[0].split("=", 1)[1]
    assert cookie_value != TOKEN
    assert TOKEN not in set_cookie


def test_cookie_auth_reaches_dashboard(client):
    client.login()
    resp = client.get("/")
    assert resp.status == 200
    assert "Dashboard" in resp.body
    assert TOKEN not in resp.body


def test_bearer_auth_reaches_dashboard(client):
    resp = client.get("/", headers=client.bearer(), use_cookie=False)
    assert resp.status == 200
    assert "Dashboard" in resp.body


def test_wrong_bearer_is_rejected(client):
    resp = client.get("/", headers={"Authorization": "Bearer nope"},
                      use_cookie=False)
    assert resp.status in (303, 401)


def test_forged_cookie_is_rejected(client):
    resp = client.get("/", headers={"Cookie": "dentaldesk_session=forged"},
                      use_cookie=False)
    assert resp.status in (303, 401)


def test_unauthenticated_post_is_401(client):
    resp = client.post("/patients", {"name": "Sneaky"}, use_cookie=False)
    assert resp.status == 401


def test_login_throttling_after_ten_failures(client):
    for _ in range(10):
        assert client.login("wrong-token").status == 401
    assert client.login("wrong-token").status == 429
    # Even the correct token is throttled inside the window.
    assert client.login().status == 429


def test_no_token_loopback_allows_access(start):
    c, _ids = start(token=None)
    resp = c.get("/")
    assert resp.status == 200
    assert "Dashboard" in resp.body


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "::"])
def test_no_token_non_loopback_bind_raises(tmp_path, monkeypatch, host):
    monkeypatch.delenv("DENTALDESK_TOKEN", raising=False)
    with pytest.raises(ValueError):
        make_server(str(tmp_path / "x.db"), host=host, port=0)


def test_token_allows_non_loopback_bind(tmp_path, monkeypatch):
    monkeypatch.setenv("DENTALDESK_TOKEN", TOKEN)
    server = make_server(str(tmp_path / "x.db"), host="0.0.0.0", port=0)
    try:
        assert server.server_address[1] > 0
    finally:
        server.server_close()


def test_login_page_redirects_when_already_authenticated(client):
    client.login()
    resp = client.get("/login")
    assert resp.status == 303
    assert resp.header("Location") == "/"


def test_login_without_configured_token_redirects_home(start):
    c, _ids = start(token=None)
    resp = c.get("/login")
    assert resp.status == 303
    assert resp.header("Location") == "/"


def test_logout_clears_cookie(authed):
    c, _ids = authed
    resp = c.post("/logout", {"csrf_token": c.csrf()})
    assert resp.status == 303
    assert resp.header("Location") == "/login"
    assert "Max-Age=0" in resp.header("Set-Cookie")


# ---------------------------------------------------------------------------
# CSRF, Host header, security headers, body limits
# ---------------------------------------------------------------------------

def test_post_without_csrf_is_403(authed):
    c, _ids = authed
    resp = c.post("/patients", {"name": "No Csrf"})
    assert resp.status == 403


def test_post_with_wrong_csrf_is_403(authed):
    c, _ids = authed
    resp = c.post("/patients", {"name": "Bad Csrf", "csrf_token": "nope"})
    assert resp.status == 403


def test_bearer_post_without_csrf_is_403(client):
    resp = client.post("/patients", {"name": "Bearer No Csrf"},
                       headers=client.bearer(), use_cookie=False)
    assert resp.status == 403


def test_post_with_csrf_succeeds(authed):
    c, _ids = authed
    resp = c.post("/patients", {"name": "Csrf Ok", "csrf_token": c.csrf()})
    assert resp.status == 303


def test_evil_host_header_is_400(client):
    resp = client.get("/", headers={**client.bearer(), "Host": "evil.example"},
                      use_cookie=False)
    assert resp.status == 400


def test_localhost_host_header_is_allowed(client):
    port = client.base.rsplit(":", 1)[1]
    resp = client.get("/", headers={**client.bearer(),
                                    "Host": f"localhost:{port}"},
                      use_cookie=False)
    assert resp.status == 200


@pytest.mark.parametrize("name,value", sorted(SECURITY_HEADERS.items()))
def test_security_headers_on_dashboard(authed, name, value):
    c, _ids = authed
    resp = c.get("/")
    assert resp.header_values(name) == [value]


@pytest.mark.parametrize("path", ["/login", "/no-such-page"])
def test_security_headers_on_login_and_404(client, path):
    if path == "/no-such-page":
        client.login()
    resp = client.get(path)
    for name, value in SECURITY_HEADERS.items():
        assert resp.header_values(name) == [value]


def test_security_headers_on_redirect(client):
    resp = client.get("/")
    assert resp.status == 303
    for name, value in SECURITY_HEADERS.items():
        assert resp.header_values(name) == [value]


def test_unknown_page_is_404_without_stack_trace(authed):
    c, _ids = authed
    resp = c.get("/definitely-not-here")
    assert resp.status == 404
    assert "Traceback" not in resp.body


def test_unsupported_method_is_405_with_headers(authed):
    c, _ids = authed
    resp = c.request("PUT", "/patients", raw=b"")
    assert resp.status == 405
    for name, value in SECURITY_HEADERS.items():
        assert resp.header_values(name) == [value]


def test_oversized_body_is_413(authed):
    c, _ids = authed
    resp = c.post("/patients", {"name": "x" * 70_000,
                                "csrf_token": c.csrf()})
    assert resp.status == 413


def _raw_request(client, headers, body=b""):
    port = int(client.base.rsplit(":", 1)[1])
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest("POST", "/patients", skip_host=True,
                    skip_accept_encoding=True)
    for name, value in headers.items():
        conn.putheader(name, value)
    conn.endheaders(body)
    resp = conn.getresponse()
    payload = resp.read().decode("utf-8", "replace")
    conn.close()
    return resp.status, payload


def test_invalid_content_length_is_400(client):
    status, _body = _raw_request(client, {
        "Host": "127.0.0.1",
        "Authorization": f"Bearer {TOKEN}",
        "Content-Type": "application/x-www-form-urlencoded",
        "Content-Length": "not-a-number",
    })
    assert status == 400


def test_huge_content_length_is_413_without_body(client):
    status, _body = _raw_request(client, {
        "Host": "127.0.0.1",
        "Authorization": f"Bearer {TOKEN}",
        "Content-Type": "application/x-www-form-urlencoded",
        "Content-Length": "999999999",
    })
    assert status == 413


def test_wrong_content_type_is_400(authed):
    c, _ids = authed
    resp = c.request("POST", "/patients", raw=b"{}",
                     headers={"Content-Type": "application/json"})
    assert resp.status == 400


# ---------------------------------------------------------------------------
# Pages and workflows
# ---------------------------------------------------------------------------

def test_dashboard_shows_counts_arrears_recalls_and_supplies(authed):
    c, _ids = authed
    resp = c.get("/")
    assert resp.status == 200
    for label in ("Patients", "Dentists", "Appointments today",
                  "Arrears total", "Recalls due", "Low supplies",
                  "Today's appointments"):
        assert label in resp.body


def test_patients_page_lists_patient_and_add_form(authed):
    c, _ids = authed
    resp = c.get("/patients")
    assert resp.status == 200
    assert "Pat Example" in resp.body
    assert 'action="/patients"' in resp.body
    assert 'name="csrf_token"' in resp.body


def test_appointments_page_has_patient_and_dentist_selects(authed):
    c, _ids = authed
    resp = c.get("/appointments")
    assert resp.status == 200
    assert "Pat Example" in resp.body
    assert "Dr. Ada Molar" in resp.body
    assert 'name="patient_id"' in resp.body
    assert 'name="dentist_id"' in resp.body


@pytest.mark.parametrize("path,heading", [("/arrears", "Arrears"),
                                          ("/recalls", "Recalls")])
def test_arrears_and_recalls_pages_render(authed, path, heading):
    c, _ids = authed
    resp = c.get(path)
    assert resp.status == 200
    assert heading in resp.body


def test_trailing_slash_patients_page(authed):
    c, _ids = authed
    assert c.get("/patients/").status == 200


def test_add_patient_flow_redirects_and_lists(authed):
    c, _ids = authed
    resp = c.post("/patients", {
        "csrf_token": c.csrf(), "name": "New Patient",
        "phone": "050-3000001", "email": "new@example.com",
        "dob": "1985-01-15", "notes": "First visit",
    })
    assert resp.status == 303
    assert resp.header("Location") == "/patients?ok=1"
    assert "New" not in resp.header("Location")
    listing = c.get("/patients?ok=1")
    assert "New Patient" in listing.body
    assert "Saved successfully" in listing.body


def test_add_patient_missing_name_is_400(authed):
    c, _ids = authed
    resp = c.post("/patients", {"csrf_token": c.csrf(), "name": "  "})
    assert resp.status == 400
    assert "Traceback" not in resp.body


def test_add_patient_bad_email_is_400(authed):
    c, _ids = authed
    resp = c.post("/patients", {"csrf_token": c.csrf(), "name": "Bad Email",
                                "email": "not-an-email"})
    assert resp.status == 400


def test_patient_name_xss_is_escaped(authed):
    c, _ids = authed
    payload = "<script>alert(1)</script>"
    resp = c.post("/patients", {"csrf_token": c.csrf(), "name": payload})
    assert resp.status == 303
    listing = c.get("/patients")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in listing.body
    assert "<script>alert" not in listing.body
    dashboard = c.get("/")
    assert "<script>alert" not in dashboard.body


def test_ok_query_parameter_is_not_reflected(authed):
    c, _ids = authed
    resp = c.get("/patients?ok=%3Cscript%3Ealert(1)%3C/script%3E")
    assert resp.status == 200
    assert "<script>alert" not in resp.body
    assert "Saved successfully" not in resp.body


def test_booking_flow_redirects_and_lists(authed):
    c, (patient_id, dentist_id) = authed
    resp = _book(c, patient_id, dentist_id)
    assert resp.status == 303
    assert resp.header("Location") == "/appointments?ok=1"
    listing = c.get("/appointments")
    assert "Checkup and clean" in listing.body
    assert "Pat Example" in listing.body
    assert FUTURE in listing.body


def test_booking_conflict_is_400(authed):
    c, (patient_id, dentist_id) = authed
    assert _book(c, patient_id, dentist_id).status == 303
    resp = _book(c, patient_id, dentist_id, start_time="10:15")
    assert resp.status == 400
    assert "Traceback" not in resp.body


def test_booking_back_to_back_is_allowed(authed):
    c, (patient_id, dentist_id) = authed
    assert _book(c, patient_id, dentist_id).status == 303
    assert _book(c, patient_id, dentist_id,
                 start_time="10:30").status == 303


def test_booking_unknown_patient_is_400(authed):
    c, (_patient_id, dentist_id) = authed
    resp = _book(c, 999_999, dentist_id)
    assert resp.status == 400


def test_booking_invalid_date_is_400(authed):
    c, (patient_id, dentist_id) = authed
    resp = _book(c, patient_id, dentist_id, date="07/01/2030")
    assert resp.status == 400


def test_booking_invalid_duration_is_400(authed):
    c, (patient_id, dentist_id) = authed
    resp = _book(c, patient_id, dentist_id, duration_minutes="0")
    assert resp.status == 400
    resp = _book(c, patient_id, dentist_id, duration_minutes="abc")
    assert resp.status == 400


def test_booking_has_no_fee_field_and_creates_no_charge(authed):
    c, (patient_id, dentist_id) = authed
    page = c.get("/appointments")
    assert 'name="fee"' not in page.body
    # A stray fee field is ignored; booking creates no charge.
    resp = _book(c, patient_id, dentist_id, fee="150.00")
    assert resp.status == 303
    arrears = c.get("/arrears")
    assert "150.00" not in arrears.body


def test_payment_flow_records_credit(authed):
    c, (patient_id, dentist_id) = authed
    assert _book(c, patient_id, dentist_id).status == 303
    resp = c.post("/payments", {
        "csrf_token": c.csrf("/arrears"), "patient_id": str(patient_id),
        "amount": "60.00", "date": TODAY, "method": "card",
    })
    assert resp.status == 303
    assert resp.header("Location") == "/arrears?ok=1"
    # No charge exists (web booking creates none), so the payment is
    # patient credit: arrears stay at zero and the patient balance
    # shows the negative (credit) amount.
    arrears = c.get("/arrears")
    assert "0.00" in arrears.body
    patients = c.get("/patients")
    assert "-$60.00" in patients.body


def test_payment_invalid_amount_is_400(authed):
    c, (patient_id, _dentist_id) = authed
    resp = c.post("/payments", {
        "csrf_token": c.csrf("/arrears"), "patient_id": str(patient_id),
        "amount": "free", "date": TODAY, "method": "card",
    })
    assert resp.status == 400


def test_payment_zero_amount_is_400(authed):
    c, (patient_id, _dentist_id) = authed
    resp = c.post("/payments", {
        "csrf_token": c.csrf("/arrears"), "patient_id": str(patient_id),
        "amount": "0.00", "date": TODAY, "method": "card",
    })
    assert resp.status == 400


def test_payment_missing_patient_is_400(authed):
    c, _ids = authed
    resp = c.post("/payments", {
        "csrf_token": c.csrf("/arrears"), "patient_id": "",
        "amount": "10.00", "date": TODAY, "method": "card",
    })
    assert resp.status == 400


def test_payment_unknown_patient_is_400(authed):
    c, _ids = authed
    resp = c.post("/payments", {
        "csrf_token": c.csrf("/arrears"), "patient_id": "999999",
        "amount": "10.00", "date": TODAY, "method": "card",
    })
    assert resp.status == 400
