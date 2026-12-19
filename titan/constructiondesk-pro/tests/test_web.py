"""Real-HTTP tests for the ConstructionDesk Pro web interface.

Each test runs ``make_server`` on an ephemeral loopback port and talks
to it with urllib (plus ``http.client`` for malformed-header cases).
Data is created through the web forms themselves wherever possible.
"""

import http.client
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta

import pytest

from constructiondesk.web import make_server

TOKEN = "test-token-1234567890"
TODAY = date.today()
YESTERDAY = (TODAY - timedelta(days=1)).isoformat()
TEN_DAYS_AGO = (TODAY - timedelta(days=10)).isoformat()
FUTURE = (TODAY + timedelta(days=30)).isoformat()

SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "content-security-policy":
        "default-src 'self'; style-src 'unsafe-inline'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "cache-control": "no-store",
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    def header(self, name):
        return self.headers.get(name)

    def header_values(self, name):
        return self.headers.get_all(name) or []


class Client:
    """Minimal cookie/bearer-aware HTTP client for one running server."""

    def __init__(self, port):
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.cookie = None
        self.server = None
        self.stop = None
        self.setup_result = None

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
            if set_cookie.startswith("constructiondesk_session=") and \
                    "Max-Age=0" not in set_cookie:
                self.cookie = set_cookie.split(";", 1)[0]
        return resp

    def csrf(self, path="/projects"):
        resp = self.get(path)
        assert resp.status == 200, resp.body
        match = re.search(r'name="csrf_token" value="([^"]+)"', resp.body)
        assert match, "no CSRF token embedded in form"
        return match.group(1)

    def bearer(self, token=TOKEN):
        return {"Authorization": f"Bearer {token}"}

    def raw_request(self, method, path, headers=None, body=None,
                    skip_host=False):
        """http.client request for header-level cases."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=10)
        try:
            if headers and any(k.lower() == "host" for k in headers):
                skip_host = True  # caller supplies the Host header
            conn.putrequest(method, path, skip_host=skip_host,
                            skip_accept_encoding=True)
            for name, value in (headers or {}).items():
                if isinstance(value, (list, tuple)):
                    for item in value:
                        conn.putheader(name, item)
                else:
                    conn.putheader(name, value)
            if body is not None:
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body)
            resp = conn.getresponse()
            return Response(resp.status, resp.msg,
                            resp.read().decode("utf-8", "replace"))
        finally:
            conn.close()


@pytest.fixture()
def start(tmp_path, monkeypatch):
    """Factory: start(token=TOKEN, ...) -> logged-out Client.

    ``token=None`` clears the env var too, so the server generates a
    token (available as ``client.server.token``).  ``env_token`` sets
    CONSTRUCTIONDESK_TOKEN and passes no explicit token.
    """
    servers = []
    counter = {"n": 0}

    def _start(token=TOKEN, env_token=None, allowed_hosts=None,
               db_name=None, setup=None, host="127.0.0.1"):
        counter["n"] += 1
        db_path = tmp_path / (db_name or f"construction-{counter['n']}.db")
        setup_result = setup(str(db_path)) if setup else None
        if env_token is not None:
            monkeypatch.setenv("CONSTRUCTIONDESK_TOKEN", env_token)
            token = None
        elif token is None:
            monkeypatch.delenv("CONSTRUCTIONDESK_TOKEN", raising=False)
        if allowed_hosts is None:
            monkeypatch.delenv("CONSTRUCTIONDESK_ALLOWED_HOSTS",
                               raising=False)
        else:
            monkeypatch.setenv("CONSTRUCTIONDESK_ALLOWED_HOSTS",
                               allowed_hosts)
        server = make_server(str(db_path), host=host, port=0, token=token)
        thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.02),
            daemon=True)
        thread.start()
        entry = [server, thread, True]
        servers.append(entry)
        client = Client(server.server_address[1])
        client.server = server
        client.setup_result = setup_result

        def _stop():
            if entry[2]:
                entry[2] = False
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

        client.stop = _stop
        return client

    yield _start
    for server, thread, running in servers:
        if running:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


@pytest.fixture()
def client(start):
    return start()


@pytest.fixture()
def authed(start):
    c = start()
    assert c.login().status == 303
    return c


# -- helpers that build data through the web UI ------------------------------

def _select_ids(body, name):
    match = re.search(
        rf'<select[^>]*name="{name}"[^>]*>(.*?)</select>', body, re.S)
    assert match, f"no select named {name}"
    return [int(v) for v in
            re.findall(r'<option value="(\d+)"', match.group(1))]


def add_client(c, name="Acme Builders LLC", **overrides):
    form = {"csrf_token": c.csrf("/clients"), "name": name,
            "contact": "Pat Example", "email": "pat@example.com",
            "phone": "050-1000001", "address": "1 Example Street"}
    form.update(overrides)
    resp = c.post("/clients", form)
    assert resp.status == 303, resp.body
    assert "error=" not in (resp.header("Location") or ""), \
        resp.header("Location")
    ids = _select_ids(c.get("/projects").body, "client_id")
    return ids[-1]


def add_project(c, client_id, name="Riverside Tower", **overrides):
    form = {"csrf_token": c.csrf("/projects"),
            "client_id": str(client_id), "name": name,
            "site_address": "2 River Road",
            "contract_value": "100000.00",
            "start_date": TEN_DAYS_AGO, "end_date": FUTURE,
            "manager": "Sam Manager"}
    form.update(overrides)
    resp = c.post("/projects", form)
    assert resp.status == 303, resp.body
    location = resp.header("Location") or ""
    match = re.search(r"/project\?id=(\d+)", location)
    assert match, location
    return int(match.group(1))


def make_project(c, **project_overrides):
    client_id = add_client(c)
    return add_project(c, client_id, **project_overrides)


def project_page(c, project_id):
    resp = c.get(f"/project?id={project_id}")
    assert resp.status == 200, resp.body
    return resp.body


def post_ok(c, path, form, csrf_path="/projects"):
    form = dict(form)
    form.setdefault("csrf_token", c.csrf(csrf_path))
    resp = c.post(path, form)
    assert resp.status == 303, resp.body
    location = resp.header("Location") or ""
    assert "error=" not in location, location
    return resp


# ---------------------------------------------------------------------------
# Authentication and token handling
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["/", "/projects", "/project?id=1",
                                  "/clients", "/subcontractors"])
def test_unauthenticated_get_redirects_to_login(client, path):
    resp = client.get(path)
    assert resp.status == 303
    assert resp.header("Location") == "/login"


@pytest.mark.parametrize("path", ["/clients", "/projects", "/tasks",
                                  "/expenses", "/logout"])
def test_unauthenticated_post_is_401(client, path):
    resp = client.post(path, {"name": "x"})
    assert resp.status == 401


def test_login_page_has_password_field_and_no_token(client):
    resp = client.get("/login")
    assert resp.status == 200
    assert 'type="password"' in resp.body
    assert TOKEN not in resp.body
    cookie = resp.header("Set-Cookie") or ""
    assert "constructiondesk_prelogin=" in cookie
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie


def test_wrong_token_login_rejected_without_session(client):
    resp = client.login(token="wrong-token-value")
    assert resp.status == 401
    assert "Invalid access token" in resp.body
    assert client.cookie is None
    assert client.get("/").status == 303


def test_correct_login_sets_httponly_samesite_cookie(client):
    resp = client.login()
    assert resp.status == 303
    assert resp.header("Location") == "/"
    cookies = resp.header_values("Set-Cookie")
    session = [c for c in cookies
               if c.startswith("constructiondesk_session=")]
    assert session and "HttpOnly" in session[0]
    assert "SameSite=Strict" in session[0]
    assert TOKEN not in (resp.header("Location") or "")
    assert client.get("/").status == 200


def test_login_page_redirects_when_authenticated(authed):
    resp = authed.get("/login")
    assert resp.status == 303
    assert resp.header("Location") == "/"


def test_tampered_session_cookie_rejected(authed):
    resp = authed.get("/", headers={
        "Cookie": "constructiondesk_session=forged-value"},
        use_cookie=False)
    assert resp.status == 303
    assert resp.header("Location") == "/login"


def test_bearer_auth_allows_get(client):
    resp = client.get("/", headers=client.bearer())
    assert resp.status == 200
    assert "Dashboard" in resp.body


def test_wrong_bearer_rejected(client):
    assert client.get("/", headers=client.bearer("nope")).status == 303
    assert client.post("/clients", {"name": "x"},
                       headers=client.bearer("nope")).status == 401


def test_bearer_post_requires_csrf_then_succeeds(client):
    resp = client.post("/clients", {"name": "Bearer Co"},
                       headers=client.bearer())
    assert resp.status == 403
    page = client.get("/clients", headers=client.bearer())
    csrf = re.search(r'name="csrf_token" value="([^"]+)"',
                     page.body).group(1)
    resp = client.post("/clients",
                       {"name": "Bearer Co", "csrf_token": csrf},
                       headers=client.bearer())
    assert resp.status == 303
    page = client.get("/clients", headers=client.bearer())
    assert "Bearer Co" in page.body


def test_env_token_used_when_no_explicit_token(start):
    c = start(env_token="env-token-1234567890")
    assert c.login(token="env-token-1234567890").status == 303
    assert c.get("/").status == 200


def test_explicit_token_overrides_env(start, monkeypatch):
    monkeypatch.setenv("CONSTRUCTIONDESK_TOKEN", "env-token-1234567890")
    c = start(token=TOKEN)
    assert c.login(token="env-token-1234567890").status == 401
    assert c.login(token=TOKEN).status == 303


def test_generated_token_printed_and_usable(start, capsys):
    c = start(token=None)
    generated = c.server.token
    assert c.server.generated_token is True
    assert len(generated) >= 16
    out = capsys.readouterr().out
    assert generated in out  # printed once for the operator
    assert c.login(token=generated).status == 303
    assert c.get("/").status == 200


def test_empty_explicit_token_rejected(start):
    with pytest.raises(ValueError):
        start(token="")


def test_short_token_non_loopback_rejected(start):
    with pytest.raises(ValueError):
        start(token="short", host="0.0.0.0")


def test_invalid_port_rejected(tmp_path):
    with pytest.raises(ValueError):
        make_server(str(tmp_path / "x.db"), port=70000, token=TOKEN)


def test_logout_revokes_session(authed):
    old_cookie = authed.cookie
    resp = authed.post("/logout", {"csrf_token": authed.csrf()})
    assert resp.status == 303
    assert resp.header("Location") == "/login"
    resp = authed.get("/", headers={"Cookie": old_cookie},
                      use_cookie=False)
    assert resp.status == 303
    assert resp.header("Location") == "/login"


def test_logout_without_csrf_rejected_and_session_survives(authed):
    assert authed.post("/logout", {}).status == 403
    assert authed.get("/").status == 200


def test_login_throttling_after_repeated_failures(client):
    for _ in range(10):
        assert client.login(token="wrong-token").status == 401
    resp = client.login(token=TOKEN)
    assert resp.status == 429


def test_token_never_in_pages_or_redirects(authed):
    make_project(authed)
    for path in ("/", "/projects", "/clients", "/subcontractors",
                 "/project?id=1"):
        resp = authed.get(path)
        assert TOKEN not in resp.body, path
        assert TOKEN not in (resp.header("Location") or "")


# ---------------------------------------------------------------------------
# CSRF, Host validation, headers, body limits, methods
# ---------------------------------------------------------------------------

def test_post_without_csrf_rejected(authed):
    resp = authed.post("/clients", {"name": "No Csrf Co"})
    assert resp.status == 403
    assert "No Csrf Co" not in authed.get("/clients").body


def test_post_with_wrong_csrf_rejected(authed):
    resp = authed.post("/clients", {"name": "Bad Csrf Co",
                                    "csrf_token": "forged"})
    assert resp.status == 403


def test_csrf_from_other_session_rejected(authed):
    other = Client(authed.port)
    assert other.login().status == 303
    resp = authed.post("/clients", {"name": "Cross Session Co",
                                    "csrf_token": other.csrf()})
    assert resp.status == 403


def test_login_post_without_prelogin_csrf_rejected(client):
    resp = client.post("/login", {"token": TOKEN}, use_cookie=False)
    assert resp.status == 403


@pytest.mark.parametrize("path", ["/", "/projects", "/clients"])
def test_forms_embed_csrf_token(authed, path):
    assert 'name="csrf_token"' in authed.get(path).body


def test_unknown_host_rejected(authed):
    resp = authed.raw_request("GET", "/", headers={
        "Host": "evil.example.com", "Cookie": authed.cookie})
    assert resp.status == 400


def test_localhost_and_ip_literal_hosts_allowed(authed):
    for host in ("localhost", "127.0.0.1", "[::1]", "192.168.1.20"):
        resp = authed.raw_request("GET", "/", headers={
            "Host": f"{host}:{authed.port}", "Cookie": authed.cookie})
        assert resp.status == 200, host


def test_allowed_hosts_env(start):
    c = start(allowed_hosts="desk.example.com")
    assert c.login().status == 303
    resp = c.raw_request("GET", "/", headers={
        "Host": "desk.example.com", "Cookie": c.cookie})
    assert resp.status == 200
    resp = c.raw_request("GET", "/", headers={
        "Host": "other.example.com", "Cookie": c.cookie})
    assert resp.status == 400


def test_missing_host_rejected(authed):
    resp = authed.raw_request("GET", "/", skip_host=True,
                              headers={"Cookie": authed.cookie})
    assert resp.status == 400


def test_duplicate_host_rejected(authed):
    resp = authed.raw_request("GET", "/", headers={
        "Host": ["127.0.0.1", "127.0.0.1"], "Cookie": authed.cookie})
    assert resp.status == 400


@pytest.mark.parametrize("path,status", [("/", 200),
                                         ("/projects", 200),
                                         ("/nope", 404)])
def test_security_headers_present(authed, path, status):
    resp = authed.get(path)
    assert resp.status == status
    for name, value in SECURITY_HEADERS.items():
        assert resp.header(name) == value, name


def test_security_headers_on_login_page(client):
    resp = client.get("/login")
    assert resp.status == 200
    for name, value in SECURITY_HEADERS.items():
        assert resp.header(name) == value, name


def test_security_headers_on_redirect(client):
    resp = client.get("/")
    assert resp.status == 303
    for name, value in SECURITY_HEADERS.items():
        assert resp.header(name) == value, name


def test_content_length_matches_body(authed):
    resp = authed.get("/projects")
    assert int(resp.header("Content-Length")) == \
        len(resp.body.encode("utf-8"))


def test_head_has_headers_but_no_body(authed):
    resp = authed.request("HEAD", "/")
    assert resp.status == 200
    assert resp.body == ""
    assert int(resp.header("Content-Length")) > 0


def test_oversized_body_rejected_413(authed):
    resp = authed.request(
        "POST", "/clients", raw=b"x" * (64 * 1024 + 1),
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert resp.status == 413


def test_wrong_content_type_rejected(authed):
    resp = authed.request("POST", "/clients", raw=b"{}",
                          headers={"Content-Type": "application/json"})
    assert resp.status == 400


def test_missing_content_length_rejected(authed):
    resp = authed.raw_request("POST", "/clients", headers={
        "Host": "127.0.0.1", "Cookie": authed.cookie,
        "Content-Type": "application/x-www-form-urlencoded"})
    assert resp.status == 400


def test_duplicate_content_length_rejected(authed):
    body = b"name=x"
    conn = http.client.HTTPConnection("127.0.0.1", authed.port,
                                      timeout=10)
    try:
        conn.putrequest("POST", "/clients", skip_accept_encoding=True)
        conn.putheader("Cookie", authed.cookie)
        conn.putheader("Content-Type",
                       "application/x-www-form-urlencoded")
        conn.putheader("Content-Length", str(len(body)))
        conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 400
    finally:
        conn.close()


def test_unknown_get_404(authed):
    assert authed.get("/does-not-exist").status == 404


def test_unknown_post_404(authed):
    resp = authed.post("/does-not-exist",
                       {"csrf_token": authed.csrf()})
    assert resp.status == 404


@pytest.mark.parametrize("method", ["PUT", "DELETE", "PATCH",
                                    "OPTIONS", "TRACE"])
def test_unsupported_methods_405(authed, method):
    assert authed.request(method, "/").status == 405


def test_get_logout_405(authed):
    assert authed.get("/logout").status == 405


def test_post_to_get_only_page_405(authed):
    assert authed.post("/", {"csrf_token": authed.csrf()}).status == 405
    assert authed.post("/project?id=1",
                       {"csrf_token": authed.csrf()}).status == 405


def test_trailing_slash_normalised(authed):
    assert authed.get("/projects/").status == 200
    assert authed.get("/clients/").status == 200


# ---------------------------------------------------------------------------
# XSS and flash handling
# ---------------------------------------------------------------------------

def test_client_name_xss_escaped(authed):
    add_client(authed, name="<script>alert(1)</script>")
    body = authed.get("/clients").body
    assert "<script>alert(1)</script>" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "<script>alert(1)</script>" not in \
        authed.get("/projects").body


def test_project_name_xss_escaped(authed):
    pid = make_project(authed, name='"><img src=x onerror=alert(1)>')
    for path in ("/projects", f"/project?id={pid}"):
        body = authed.get(path).body
        assert "<img src=x" not in body
        assert "&lt;img" in body


def test_flash_message_escaped(authed):
    payload = urllib.parse.quote("<script>alert(2)</script>")
    body = authed.get(f"/?msg={payload}").body
    assert "<script>alert(2)</script>" not in body
    assert "&lt;script&gt;alert(2)&lt;/script&gt;" in body
    body = authed.get(f"/?error={payload}").body
    assert "<script>alert(2)</script>" not in body
    assert 'class="banner err"' in body


def test_success_flash_shown_after_redirect(authed):
    resp = post_ok(authed, "/clients", {"name": "Flash Co"})
    location = resp.header("Location")
    assert location.startswith("/clients?msg=")
    assert "Client added." in authed.get(location).body


def test_open_redirect_next_rejected(authed):
    for evil in ("https://evil.example.com/", "//evil.example.com/",
                 "/\\evil.example.com", "javascript:alert(1)"):
        resp = authed.post("/clients", {
            "csrf_token": authed.csrf(), "name": "Next Co",
            "next": evil})
        assert resp.status == 303
        location = resp.header("Location") or ""
        assert location.startswith("/clients"), (evil, location)
        assert "evil" not in location


# ---------------------------------------------------------------------------
# Core flows through the forms
# ---------------------------------------------------------------------------

def test_add_client_flow(authed):
    cid = add_client(authed, name="Harbor Properties")
    assert cid >= 1
    body = authed.get("/clients").body
    assert "Harbor Properties" in body
    assert "pat@example.com" in body


def test_add_project_flow_and_detail_page(authed):
    pid = make_project(authed)
    body = authed.get("/projects").body
    assert "Riverside Tower" in body
    assert f"/project?id={pid}" in body
    assert "$100,000.00" in body or "$100000.00" in body
    detail = project_page(authed, pid)
    for section in ("Budget vs actual", "Tasks", "Expenses",
                    "Change orders", "Invoices", "Payments",
                    "Safety checks", "Daily logs", "Materials",
                    "Subcontracts"):
        assert section in detail, section
    assert "Acme Builders LLC" in detail


def test_project_status_flow(authed):
    pid = make_project(authed)
    assert "planned" in project_page(authed, pid)
    post_ok(authed, "/project/status",
            {"project_id": str(pid), "status": "active"})
    assert "active" in project_page(authed, pid)


def test_illegal_project_status_transition_shows_error(authed):
    pid = make_project(authed)
    post_ok(authed, "/project/status",
            {"project_id": str(pid), "status": "active"})
    resp = authed.post("/project/status", {
        "csrf_token": authed.csrf(), "project_id": str(pid),
        "status": "planned"})
    assert resp.status == 303
    assert "error=" in (resp.header("Location") or "")
    assert "active" in project_page(authed, pid)


def test_add_task_and_progress_flow(authed):
    pid = make_project(authed)
    post_ok(authed, "/tasks", {
        "project_id": str(pid), "title": "Pour foundations",
        "assignee": "Crew A", "due_date": FUTURE})
    detail = project_page(authed, pid)
    assert "Pour foundations" in detail
    task_id = _select_ids(detail, "task_id")[-1]
    post_ok(authed, "/task/progress", {
        "project_id": str(pid), "task_id": str(task_id),
        "progress_percent": "50"})
    detail = project_page(authed, pid)
    assert "50" in detail and "in_progress" in detail
    post_ok(authed, "/task/progress", {
        "project_id": str(pid), "task_id": str(task_id),
        "progress_percent": "100"})
    assert "done" in project_page(authed, pid)


def test_add_subcontractor_flow(authed):
    post_ok(authed, "/subcontractors", {
        "name": "Spark Electric", "trade": "Electrical",
        "contact": "Jo Volt", "email": "jo@example.com",
        "phone": "050-2000002"}, csrf_path="/subcontractors")
    body = authed.get("/subcontractors").body
    assert "Spark Electric" in body and "Electrical" in body


def test_add_expense_flow_and_budget_vs_actual(authed):
    pid = make_project(authed)
    post_ok(authed, "/expenses", {
        "project_id": str(pid), "category": "Concrete",
        "amount": "1250.50", "expense_date": TODAY.isoformat(),
        "vendor": "MixCo", "notes": "First pour"})
    detail = project_page(authed, pid)
    assert "Concrete" in detail and "MixCo" in detail
    assert "$1,250.50" in detail or "$1250.50" in detail
    # Budget-vs-actual section reflects the spend.
    assert "Budget vs actual" in detail


def test_change_order_flow(authed):
    pid = make_project(authed)
    post_ok(authed, "/change-orders", {
        "project_id": str(pid), "title": "Extra floor",
        "amount": "5000.00", "description": "Client request"})
    detail = project_page(authed, pid)
    assert "Extra floor" in detail and "draft" in detail
    co_id = _select_ids(detail, "change_order_id")[-1]
    for status in ("submitted", "approved"):
        post_ok(authed, "/change-order/status", {
            "project_id": str(pid), "change_order_id": str(co_id),
            "status": status})
    detail = project_page(authed, pid)
    assert "approved" in detail
    # Approved change order lifts the revised contract to 105,000.
    assert "$105,000.00" in detail or "$105000.00" in detail


def test_negative_change_order_credit(authed):
    pid = make_project(authed)
    post_ok(authed, "/change-orders", {
        "project_id": str(pid), "title": "Scope reduction",
        "amount": "-2000.00"})
    assert "Scope reduction" in project_page(authed, pid)


def test_invoice_and_payment_flow(authed):
    pid = make_project(authed)
    post_ok(authed, "/invoices", {
        "project_id": str(pid), "amount": "10000.00",
        "issue_date": TEN_DAYS_AGO, "due_date": FUTURE,
        "description": "Progress billing 1"})
    detail = project_page(authed, pid)
    assert "INV-" in detail and "unpaid" in detail
    invoice_id = _select_ids(detail, "invoice_id")[-1]
    post_ok(authed, "/payments", {
        "project_id": str(pid), "invoice_id": str(invoice_id),
        "amount": "4000.00", "payment_date": TODAY.isoformat(),
        "method": "bank_transfer"})
    detail = project_page(authed, pid)
    assert "partially_paid" in detail
    assert "$6,000.00" in detail or "$6000.00" in detail  # outstanding


def test_overpayment_shows_error_not_500(authed):
    pid = make_project(authed)
    post_ok(authed, "/invoices", {
        "project_id": str(pid), "amount": "100.00",
        "issue_date": TEN_DAYS_AGO, "due_date": FUTURE})
    invoice_id = _select_ids(project_page(authed, pid),
                             "invoice_id")[-1]
    resp = authed.post("/payments", {
        "csrf_token": authed.csrf(), "project_id": str(pid),
        "invoice_id": str(invoice_id), "amount": "99999.00",
        "payment_date": TODAY.isoformat(), "method": "card"})
    assert resp.status == 303
    assert "error=" in (resp.header("Location") or "")


def test_safety_check_fail_and_resolve_flow(authed):
    pid = make_project(authed)
    post_ok(authed, "/safety-checks", {
        "project_id": str(pid), "check_date": TODAY.isoformat(),
        "inspector": "Dana Safety", "item": "Scaffold guardrails",
        "result": "fail", "corrective_due": FUTURE,
        "notes": "Missing rail on level 3"})
    detail = project_page(authed, pid)
    assert "Scaffold guardrails" in detail and "fail" in detail
    dashboard = authed.get("/").body
    assert "Scaffold guardrails" in dashboard  # open safety fails
    check_id = _select_ids(detail, "safety_check_id")[-1]
    post_ok(authed, "/safety-check/resolve", {
        "project_id": str(pid), "safety_check_id": str(check_id),
        "resolved_date": TODAY.isoformat()})
    detail = project_page(authed, pid)
    assert "Yes" in detail  # resolved flag
    dashboard = authed.get("/").body
    assert "No open safety failures." in dashboard


def test_safety_pass_check_not_open_fail(authed):
    pid = make_project(authed)
    post_ok(authed, "/safety-checks", {
        "project_id": str(pid), "check_date": TODAY.isoformat(),
        "inspector": "Dana Safety", "item": "Crane inspection",
        "result": "pass"})
    assert "No open safety failures." in authed.get("/").body


def test_daily_log_flow(authed):
    pid = make_project(authed)
    post_ok(authed, "/daily-logs", {
        "project_id": str(pid), "log_date": TODAY.isoformat(),
        "crew_count": "12", "weather": "Sunny",
        "work_done": "Framing level 2", "delays": "None"})
    detail = project_page(authed, pid)
    assert "Framing level 2" in detail and "Sunny" in detail


def test_dashboard_kpis_overdue_and_arrears(authed):
    pid = make_project(authed)
    post_ok(authed, "/tasks", {
        "project_id": str(pid), "title": "Late steel delivery",
        "due_date": YESTERDAY})
    post_ok(authed, "/invoices", {
        "project_id": str(pid), "amount": "7500.00",
        "issue_date": TEN_DAYS_AGO, "due_date": YESTERDAY,
        "description": "Overdue billing"})
    body = authed.get("/").body
    for label in ("Projects", "Active projects", "Clients",
                  "Overdue tasks", "Open safety fails",
                  "Outstanding balance", "Material shortages"):
        assert label in body, label
    assert "Late steel delivery" in body       # overdue tasks table
    assert "INV-" in body                      # arrears table
    assert "Acme Builders LLC" in body         # arrears client name
    assert "$7,500.00" in body or "$7500.00" in body


def test_dashboard_empty_state(authed):
    body = authed.get("/").body
    assert "No tasks are overdue." in body
    assert "No invoices are in arrears." in body
    assert "No material shortages." in body


def test_material_shortage_on_dashboard(start):
    def setup(db_path):
        from constructiondesk.services import ConstructionService
        from constructiondesk.store import Store
        store = Store(db_path)
        try:
            service = ConstructionService(store)
            client = service.add_client("Seed Client")
            project = service.add_project(client["id"], "Seed Project",
                                          contract_cents=1000000)
            service.add_material(project["id"], "Rebar 12mm", "tonne",
                                 "10", 50000, supplier="SteelCo")
            return project["id"]
        finally:
            store.close()

    c = start(setup=setup)
    assert c.login().status == 303
    body = c.get("/").body
    assert "Rebar 12mm" in body
    detail = project_page(c, c.setup_result)
    assert "Rebar 12mm" in detail  # materials section


def test_budget_line_and_subcontract_on_project_page(start):
    def setup(db_path):
        from constructiondesk.services import ConstructionService
        from constructiondesk.store import Store
        store = Store(db_path)
        try:
            service = ConstructionService(store)
            client = service.add_client("Seed Client")
            project = service.add_project(client["id"], "Seed Project",
                                          contract_cents=1000000)
            service.add_budget_line(project["id"], "Foundations",
                                    2500000)
            sub = service.add_subcontractor("DigCo", trade="Earthworks")
            service.add_subcontract(project["id"], sub["id"],
                                    "Earthworks", 900000)
            return project["id"]
        finally:
            store.close()

    c = start(setup=setup)
    assert c.login().status == 303
    detail = project_page(c, c.setup_result)
    assert "Foundations" in detail
    assert "Earthworks" in detail


def test_data_persists_across_restart(start):
    c = start(db_name="persist.db")
    assert c.login().status == 303
    add_client(c, name="Persistent Co")
    c.stop()
    c2 = start(db_name="persist.db")
    assert c2.login().status == 303
    assert "Persistent Co" in c2.get("/clients").body


# ---------------------------------------------------------------------------
# Validation errors are shown, never 500
# ---------------------------------------------------------------------------

def _assert_error_redirect(resp):
    assert resp.status == 303, resp.body
    location = resp.header("Location") or ""
    assert "error=" in location, location
    return location


def test_missing_client_name_error(authed):
    resp = authed.post("/clients", {"csrf_token": authed.csrf(),
                                    "name": ""})
    location = _assert_error_redirect(resp)
    assert 'class="banner err"' in authed.get(location).body


def test_missing_project_fields_error(authed):
    resp = authed.post("/projects", {"csrf_token": authed.csrf(),
                                     "name": "No Client Project"})
    _assert_error_redirect(resp)


def test_invalid_client_email_error(authed):
    resp = authed.post("/clients", {
        "csrf_token": authed.csrf(), "name": "Bad Email Co",
        "email": "not-an-email"})
    _assert_error_redirect(resp)


@pytest.mark.parametrize("amount", ["abc", "12.345", "-5.00", "0",
                                    "1,000.00", "$100"])
def test_invalid_expense_amount_error(authed, amount):
    pid = make_project(authed)
    resp = authed.post("/expenses", {
        "csrf_token": authed.csrf(), "project_id": str(pid),
        "category": "Concrete", "amount": amount,
        "expense_date": TODAY.isoformat()})
    _assert_error_redirect(resp)


@pytest.mark.parametrize("progress", ["101", "-1", "abc", "50.5"])
def test_invalid_task_progress_error(authed, progress):
    pid = make_project(authed)
    post_ok(authed, "/tasks", {"project_id": str(pid),
                               "title": "Progress task"})
    task_id = _select_ids(project_page(authed, pid), "task_id")[-1]
    resp = authed.post("/task/progress", {
        "csrf_token": authed.csrf(), "project_id": str(pid),
        "task_id": str(task_id), "progress_percent": progress})
    _assert_error_redirect(resp)


def test_invalid_date_error(authed):
    pid = make_project(authed)
    resp = authed.post("/invoices", {
        "csrf_token": authed.csrf(), "project_id": str(pid),
        "amount": "100.00", "issue_date": "2026-13-40",
        "due_date": FUTURE})
    _assert_error_redirect(resp)


def test_invoice_due_before_issue_error(authed):
    pid = make_project(authed)
    resp = authed.post("/invoices", {
        "csrf_token": authed.csrf(), "project_id": str(pid),
        "amount": "100.00", "issue_date": FUTURE,
        "due_date": TODAY.isoformat()})
    _assert_error_redirect(resp)


def test_invoice_exceeding_contract_error(authed):
    pid = make_project(authed)
    resp = authed.post("/invoices", {
        "csrf_token": authed.csrf(), "project_id": str(pid),
        "amount": "200000.00", "issue_date": TODAY.isoformat(),
        "due_date": FUTURE})
    _assert_error_redirect(resp)


def test_task_for_missing_project_error(authed):
    resp = authed.post("/tasks", {
        "csrf_token": authed.csrf(), "project_id": "99999",
        "title": "Ghost task"})
    _assert_error_redirect(resp)


def test_invalid_safety_result_error(authed):
    pid = make_project(authed)
    resp = authed.post("/safety-checks", {
        "csrf_token": authed.csrf(), "project_id": str(pid),
        "check_date": TODAY.isoformat(), "inspector": "Dana",
        "item": "Rails", "result": "maybe"})
    _assert_error_redirect(resp)


def test_invalid_project_status_error(authed):
    pid = make_project(authed)
    resp = authed.post("/project/status", {
        "csrf_token": authed.csrf(), "project_id": str(pid),
        "status": "exploded"})
    _assert_error_redirect(resp)


def test_negative_crew_count_error(authed):
    pid = make_project(authed)
    resp = authed.post("/daily-logs", {
        "csrf_token": authed.csrf(), "project_id": str(pid),
        "log_date": TODAY.isoformat(), "crew_count": "-3"})
    _assert_error_redirect(resp)


def test_zero_change_order_amount_error(authed):
    pid = make_project(authed)
    resp = authed.post("/change-orders", {
        "csrf_token": authed.csrf(), "project_id": str(pid),
        "title": "Free change", "amount": "0"})
    _assert_error_redirect(resp)


@pytest.mark.parametrize("path,status", [
    ("/project", 400),
    ("/project?id=abc", 400),
    ("/project?id=-1", 400),
    ("/project?id=99999", 404),
])
def test_project_page_bad_id(authed, path, status):
    assert authed.get(path).status == status


def test_redirect_after_post_for_all_forms(authed):
    pid = make_project(authed)
    posts = [
        ("/tasks", {"project_id": str(pid), "title": "T1"}),
        ("/expenses", {"project_id": str(pid), "category": "Fuel",
                       "amount": "10.00",
                       "expense_date": TODAY.isoformat()}),
        ("/daily-logs", {"project_id": str(pid),
                         "log_date": TODAY.isoformat(),
                         "crew_count": "3"}),
        ("/subcontractors", {"name": "Redirect Sub"}),
    ]
    for path, form in posts:
        resp = post_ok(authed, path, form)
        assert resp.header("Location").startswith(
            (f"/project?id={pid}", "/subcontractors"))
