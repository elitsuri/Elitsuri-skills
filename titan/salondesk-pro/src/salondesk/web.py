"""Token-protected web interface for SalonDesk Pro (stdlib only).

Authentication: ``Authorization: Bearer <token>`` header, or a session
cookie obtained by POSTing the token to ``/login`` (never in a URL, so
it stays out of browser history and logs). The cookie value is an HMAC
of the token, never the token itself, and expires after 12 hours.
POST forms carry a CSRF token derived by HMAC from the access token.
The access token is never rendered into any page body. A supplied
token must be at least 16 characters; repeated failed sign-ins from
one address are locked out briefly. Requests with ambiguous framing
(Transfer-Encoding, duplicate/invalid/oversized Content-Length) are
rejected and the connection closed, so a body can never be mistaken
for the next request.
"""
from __future__ import annotations

import datetime
import hashlib
import hmac
import html
import os
import re
import secrets
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .errors import SalonError, ValidationError
from .services import SalonService
from . import reports
from .cli import fmt_cents

MAX_BODY_BYTES = 64 * 1024
MIN_TOKEN_LENGTH = 16
SESSION_MAX_AGE_SECONDS = 12 * 60 * 60
MAX_AUTH_FAILURES = 20
AUTH_FAILURE_WINDOW_SECONDS = 60
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_COOKIE_NAME = "salondesk_session"

_SECURITY_HEADERS = [
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Content-Security-Policy",
     "default-src 'self'; style-src 'unsafe-inline'; form-action 'self'; "
     "base-uri 'none'; frame-ancestors 'none'"),
    ("Referrer-Policy", "no-referrer"),
    ("Cache-Control", "no-store"),
]

_STYLE = """
body{font-family:system-ui,Arial,sans-serif;margin:2rem;color:#222;background:#fafafa}
nav a{margin-right:1rem} table{border-collapse:collapse;margin:1rem 0;background:#fff}
th,td{border:1px solid #ccc;padding:.35rem .6rem;text-align:left}
form{margin:.5rem 0} input,select{margin:.15rem;padding:.3rem}
button{padding:.35rem .8rem;cursor:pointer} .card{background:#fff;border:1px solid #ddd;
border-radius:8px;padding:1rem;margin:1rem 0} .err{color:#b00020}
"""


def _derive(token: str, purpose: bytes) -> str:
    return hmac.new(token.encode("utf-8"), purpose, hashlib.sha256).hexdigest()


def _digest_eq(supplied, expected: str) -> bool:
    """Constant-time compare that never raises on non-ASCII input."""
    if not isinstance(supplied, str):
        return False
    return hmac.compare_digest(
        supplied.encode("utf-8", "replace"),
        expected.encode("utf-8", "replace"),
    )


def _esc(value) -> str:
    if value is None:
        return "-"
    return html.escape(str(value), quote=True)


def _fmt_cell(key, value) -> str:
    if isinstance(key, str) and key.endswith("_cents") and value is not None:
        try:
            return _esc(f"{int(value)} cents ({fmt_cents(value)})")
        except Exception:
            return _esc(value)
    return _esc(value)


def _render_value(value) -> str:
    """Render arbitrary report data (dict/list/scalar) as escaped HTML."""
    if value is None:
        return "<p>None.</p>"
    if isinstance(value, dict):
        if not value:
            return "<p>(empty)</p>"
        rows = []
        for key, val in value.items():
            if isinstance(val, (dict, list)):
                cell = _render_value(val)
            else:
                cell = _fmt_cell(key, val)
            rows.append(f"<tr><th>{_esc(key)}</th><td>{cell}</td></tr>")
        return "<table>" + "".join(rows) + "</table>"
    if isinstance(value, (list, tuple)):
        if not value:
            return "<p>(none)</p>"
        if all(isinstance(item, dict) for item in value):
            keys: list = []
            for item in value:
                for key in item:
                    if key not in keys:
                        keys.append(key)
            head = "".join(f"<th>{_esc(k)}</th>" for k in keys)
            body = []
            for item in value:
                cells = "".join(
                    f"<td>{_render_value(item.get(k)) if isinstance(item.get(k), (dict, list)) else _fmt_cell(k, item.get(k))}</td>"
                    for k in keys)
                body.append(f"<tr>{cells}</tr>")
            return f"<table><tr>{head}</tr>" + "".join(body) + "</table>"
        items = "".join(f"<li>{_render_value(v) if isinstance(v, (dict, list)) else _esc(v)}</li>"
                        for v in value)
        return f"<ul>{items}</ul>"
    return f"<p>{_esc(value)}</p>"


def _page(title: str, body: str) -> bytes:
    doc = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} - SalonDesk Pro</title><style>{_STYLE}</style></head>
<body><header><h1>SalonDesk Pro</h1>
<nav><a href="/">Dashboard</a><a href="/clients">Clients</a>
<a href="/appointments">Appointments</a><a href="/charges">Charges</a>
<a href="/products">Products</a><a href="/reports">Reports</a></nav>
</header><main><h2>{_esc(title)}</h2>{body}</main></body></html>"""
    return doc.encode("utf-8")


def _login_page(error: str = "") -> bytes:
    err = f'<p class="err">{_esc(error)}</p>' if error else ""
    body = f"""{err}<p>Enter the access token printed when the server started.</p>
<form method="post" action="/login">
<label>Access token <input type="password" name="token" autocomplete="off" required></label>
<button type="submit">Log in</button></form>"""
    return _page("Login", body)


class _Handler(BaseHTTPRequestHandler):
    server_version = "SalonDeskPro/1.0"
    protocol_version = "HTTP/1.1"

    # -- plumbing -----------------------------------------------------
    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        pass

    @property
    def _token(self) -> str:
        return self.server.access_token  # type: ignore[attr-defined]

    @property
    def _store(self):
        return self.server.store  # type: ignore[attr-defined]

    def _csrf(self) -> str:
        return _derive(self._token, b"csrf")

    def _send(self, status: int, body: bytes, content_type="text/html; charset=utf-8",
              extra_headers=()) -> None:
        self.send_response(status)
        for name, value in _SECURITY_HEADERS:
            self.send_header(name, value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if self.close_connection:
            self.send_header("Connection", "close")
        for name, value in extra_headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _redirect(self, location: str, extra_headers=()) -> None:
        self._send(303, b"", extra_headers=[("Location", location), *extra_headers])

    def _host_allowed(self) -> bool:
        bound = getattr(self.server, "bound_host", "127.0.0.1")
        if bound not in _LOOPBACK_HOSTS:
            return True  # operator explicitly bound a non-loopback host
        host = self.headers.get("Host", "")
        host = host.strip()
        if host.startswith("["):
            name = host[1:].split("]", 1)[0]
        else:
            name = host.rsplit(":", 1)[0] if ":" in host else host
        return name.lower() in _LOOPBACK_HOSTS

    def _auth_result(self):
        """True if authenticated, False if wrong credentials were
        presented, None if no credentials were presented."""
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            supplied = auth[len("Bearer "):].strip()
            if supplied:
                return _digest_eq(supplied, self._token)
        cookie_header = self.headers.get("Cookie", "")
        if cookie_header:
            jar = SimpleCookie()
            try:
                jar.load(cookie_header)
            except Exception:
                return None
            morsel = jar.get(_COOKIE_NAME)
            if morsel is not None:
                return _digest_eq(morsel.value, _derive(self._token, b"session"))
        return None

    def _authenticated(self) -> bool:
        return self._auth_result() is True

    # -- sign-in throttling ------------------------------------------
    def _failure_log(self):
        server = self.server
        if not hasattr(server, "auth_failures"):
            server.auth_failures = {}  # type: ignore[attr-defined]
            server.auth_lock = threading.Lock()  # type: ignore[attr-defined]
        return server.auth_failures, server.auth_lock  # type: ignore[attr-defined]

    def _pruned_failures(self, log, ip, now):
        recent = [t for t in log.get(ip, [])
                  if now - t < AUTH_FAILURE_WINDOW_SECONDS]
        if recent:
            log[ip] = recent
        else:
            log.pop(ip, None)
        return recent

    def _locked_out(self) -> bool:
        log, lock = self._failure_log()
        with lock:
            return len(self._pruned_failures(
                log, self.client_address[0], time.monotonic())
            ) >= MAX_AUTH_FAILURES

    def _record_auth_failure(self) -> None:
        log, lock = self._failure_log()
        ip = self.client_address[0]
        now = time.monotonic()
        with lock:
            recent = self._pruned_failures(log, ip, now)
            recent.append(now)
            log[ip] = recent

    def _clear_auth_failures(self) -> None:
        log, lock = self._failure_log()
        with lock:
            log.pop(self.client_address[0], None)

    def _read_body(self):
        """Return body bytes, or None after sending an error response.

        Any framing problem (duplicate, non-numeric or oversized
        Content-Length) closes the connection: the unread bytes must
        never be interpreted as the next request.
        """
        lengths = self.headers.get_all("Content-Length") or []
        if not lengths:
            return b""
        if len(lengths) > 1 and len({v.strip() for v in lengths}) > 1:
            self.close_connection = True
            self._send(400, _page("Bad request",
                                  "<p>Conflicting Content-Length.</p>"))
            return None
        raw_length = lengths[0].strip()
        if not re.fullmatch(r"[0-9]+", raw_length):
            self.close_connection = True
            self._send(400, _page("Bad request", "<p>Invalid Content-Length.</p>"))
            return None
        length = int(raw_length)
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            self._send(413, _page("Too large",
                                  "<p>Request body exceeds the 64 KB limit.</p>"))
            return None
        return self.rfile.read(length) if length else b""

    # -- routing ------------------------------------------------------
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _method_not_allowed(self):
        self.close_connection = True
        self._send(405, _page("Method not allowed",
                              "<p>Method not allowed.</p>"))

    do_HEAD = _method_not_allowed
    do_PUT = _method_not_allowed
    do_DELETE = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_OPTIONS = _method_not_allowed

    def _dispatch(self, method: str) -> None:
        try:
            if self.headers.get("Transfer-Encoding") is not None:
                # Chunked/encoded bodies are not supported; reject and
                # close so the body cannot smuggle a second request.
                self.close_connection = True
                self._send(400, _page(
                    "Bad request",
                    "<p>Transfer-Encoding is not supported.</p>"))
                return
            if not self._host_allowed():
                self.close_connection = True
                self._send(403, _page("Forbidden", "<p>Host not allowed.</p>"))
                return
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"

            if path == "/login" and method == "GET":
                if self._read_body() is None:
                    return
                # The token is accepted by POST only, never from a URL.
                self._send(200, _login_page())
                return
            if path == "/login" and method == "POST":
                self._handle_login()
                return
            if method == "GET":
                # Read and discard any body so it cannot be mistaken
                # for the next request on a keep-alive connection.
                if self._read_body() is None:
                    return
            auth = self._auth_result()
            if auth is not True:
                if method == "POST" and self._read_body() is None:
                    return  # framing error already answered; stop here
                if auth is False:
                    if self._locked_out():
                        self.close_connection = True
                        self._send(429, _login_page(
                            "Too many failed sign-in attempts. "
                            "Wait a minute and try again."))
                        return
                    self._record_auth_failure()
                self._send(401, _login_page())
                return
            if method == "GET":
                self._handle_get(path)
            else:
                self._handle_post(path)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            # Never render raw exception text (paths, SQL, internals).
            try:
                self.close_connection = True
                self._send(500, _page(
                    "Error", '<p class="err">Internal error.</p>'))
            except Exception:
                pass

    def _handle_login(self) -> None:
        body = self._read_body()
        if body is None:
            return
        if self._locked_out():
            self.close_connection = True
            self._send(429, _login_page(
                "Too many failed sign-in attempts. "
                "Wait a minute and try again."))
            return
        form = {k: v[0] for k, v in
                parse_qs(body.decode("utf-8", "replace")).items()}
        supplied = form.get("token", "")
        if supplied and _digest_eq(supplied, self._token):
            self._clear_auth_failures()
            cookie = (f"{_COOKIE_NAME}={_derive(self._token, b'session')}; "
                      f"Path=/; HttpOnly; SameSite=Strict; "
                      f"Max-Age={SESSION_MAX_AGE_SECONDS}")
            # The built-in server is plain HTTP; behind a TLS reverse
            # proxy the cookie must also be Secure.
            if self.headers.get("X-Forwarded-Proto", "").lower() == "https":
                cookie += "; Secure"
            self._redirect("/", extra_headers=[("Set-Cookie", cookie)])
        elif supplied:
            self._record_auth_failure()
            self._send(401, _login_page("Invalid token."))
        else:
            self._send(401, _login_page())

    def _safe_report(self, fn, *args, **kwargs) -> str:
        try:
            return _render_value(fn(*args, **kwargs))
        except SalonError as exc:
            return f'<p class="err">{_esc(exc)}</p>'
        except Exception:
            return '<p class="err">Internal error.</p>'

    def _handle_get(self, path: str) -> None:
        svc = SalonService(self._store)
        store = self._store
        if path == "/":
            today = datetime.date.today().isoformat()
            body = (
                '<section class="card"><h3>Overview</h3>'
                + self._safe_report(reports.dashboard, store)
                + '</section><section class="card"><h3>Today\'s schedule</h3>'
                + self._safe_report(reports.schedule, store, today, today)
                + '</section><section class="card"><h3>Arrears</h3>'
                + self._safe_report(reports.arrears, store)
                + '</section><section class="card"><h3>Low stock</h3>'
                + self._safe_report(reports.low_stock, store)
                + "</section>")
            self._send(200, _page("Dashboard", body))
        elif path == "/clients":
            csrf = self._csrf()
            form = f"""<section class="card"><h3>Add client</h3>
<form method="post" action="/clients">
<input type="hidden" name="csrf_token" value="{csrf}">
<label>Name <input name="name" required></label>
<label>Phone <input name="phone"></label>
<label>Email <input name="email" type="email"></label>
<label>Notes <input name="notes"></label>
<label>Birthday <input name="birthday" type="date"></label>
<button type="submit">Add client</button></form></section>"""
            self._send(200, _page("Clients", form + _render_value(svc.list_clients())))
        elif path == "/appointments":
            csrf = self._csrf()
            form = f"""<section class="card"><h3>Book appointment</h3>
<form method="post" action="/appointments/book">
<input type="hidden" name="csrf_token" value="{csrf}">
<label>Client ID <input name="client_id" type="number" required></label>
<label>Stylist ID <input name="stylist_id" type="number" required></label>
<label>Service ID <input name="service_id" type="number" required></label>
<label>Station ID <input name="station_id" type="number" required></label>
<label>Start <input name="start" placeholder="2026-01-05T10:00" required></label>
<label>Notes <input name="notes"></label>
<button type="submit">Book</button></form></section>"""
            rows = svc.list_appointments()
            actions = ""
            if isinstance(rows, list):
                items = []
                for row in rows:
                    if not isinstance(row, dict) or row.get("id") is None:
                        continue
                    aid = int(row["id"])
                    items.append(
                        f"<li>Appointment {aid} "
                        f'<form method="post" action="/appointments/{aid}/complete" style="display:inline">'
                        f'<input type="hidden" name="csrf_token" value="{csrf}">'
                        f'<button type="submit">Complete</button></form> '
                        f'<form method="post" action="/appointments/{aid}/cancel" style="display:inline">'
                        f'<input type="hidden" name="csrf_token" value="{csrf}">'
                        f'<button type="submit">Cancel</button></form></li>')
                if items:
                    actions = "<ul>" + "".join(items) + "</ul>"
            self._send(200, _page("Appointments", form + _render_value(rows) + actions))
        elif path == "/charges":
            csrf = self._csrf()
            rows = svc.list_charges()
            actions = ""
            if isinstance(rows, list):
                items = []
                for row in rows:
                    if not isinstance(row, dict) or row.get("id") is None:
                        continue
                    cid = int(row["id"])
                    items.append(
                        f"<li>Charge {cid} "
                        f'<form method="post" action="/charges/{cid}/pay" style="display:inline">'
                        f'<input type="hidden" name="csrf_token" value="{csrf}">'
                        f'<label>Amount (cents) <input name="amount_cents" type="number" min="1" required></label>'
                        f'<label>Method <input name="method" value="cash"></label>'
                        f'<button type="submit">Record payment</button></form></li>')
                if items:
                    actions = "<ul>" + "".join(items) + "</ul>"
            self._send(200, _page("Charges", _render_value(rows) + actions))
        elif path == "/products":
            body = (_render_value(svc.list_products())
                    + '<section class="card"><h3>Low stock</h3>'
                    + self._safe_report(reports.low_stock, store) + "</section>")
            self._send(200, _page("Products", body))
        elif path == "/reports":
            body = (
                '<section class="card"><h3>Stylist commissions</h3>'
                + self._safe_report(reports.stylist_commissions, store)
                + '</section><section class="card"><h3>Revenue by month</h3>'
                + self._safe_report(reports.revenue_by_month, store)
                + '</section><section class="card"><h3>No-shows</h3>'
                + self._safe_report(reports.no_show_report, store)
                + '</section><section class="card"><h3>Profit summary</h3>'
                + self._safe_report(reports.profit_summary, store)
                + "</section>")
            self._send(200, _page("Reports", body))
        else:
            self._send(404, _page("Not found", "<p>Page not found.</p>"))

    def _handle_post(self, path: str) -> None:
        body = self._read_body()
        if body is None:
            return
        form = {k: v[0] for k, v in parse_qs(body.decode("utf-8", "replace")).items()}
        supplied_csrf = form.get("csrf_token", "")
        if not supplied_csrf or not _digest_eq(supplied_csrf, self._csrf()):
            self._send(403, _page("Forbidden", "<p>Missing or invalid CSRF token.</p>"))
            return
        svc = SalonService(self._store)
        try:
            if path == "/clients":
                svc.add_client(
                    form.get("name", "").strip(),
                    phone=form.get("phone", ""),
                    email=form.get("email", ""),
                    notes=form.get("notes", ""),
                    birthday=form.get("birthday") or None)
                self._redirect("/clients")
            elif path == "/appointments/book":
                svc.book_appointment(
                    int(form["client_id"]), int(form["stylist_id"]),
                    int(form["service_id"]), int(form["station_id"]),
                    form["start"], notes=form.get("notes", ""))
                self._redirect("/appointments")
            elif re.fullmatch(r"/appointments/\d+/complete", path):
                aid = int(path.split("/")[2])
                package = form.get("package_id") or None
                svc.complete_appointment(
                    aid, package_id=int(package) if package else None)
                self._redirect("/appointments")
            elif re.fullmatch(r"/appointments/\d+/cancel", path):
                svc.cancel_appointment(int(path.split("/")[2]))
                self._redirect("/appointments")
            elif re.fullmatch(r"/charges/\d+/pay", path):
                svc.record_payment(
                    int(path.split("/")[2]), int(form["amount_cents"]),
                    method=form.get("method") or "cash")
                self._redirect("/charges")
            else:
                self._send(404, _page("Not found", "<p>Page not found.</p>"))
        except SalonError as exc:
            self._send(400, _page("Error", f'<p class="err">{_esc(exc)}</p>'))
        except (KeyError, ValueError):
            self._send(400, _page(
                "Error", '<p class="err">Invalid form data.</p>'))


def make_server(store, host: str = "127.0.0.1", port: int = 8765,
                token: str | None = None) -> ThreadingHTTPServer:
    """Create (but do not start) the web server.

    The token comes from the argument, else the SALONDESK_TOKEN
    environment variable, else a freshly generated secret. It is
    available as ``server.access_token`` for the caller to display.
    A supplied/environment token shorter than 16 characters is refused.
    """
    supplied = token if token is not None else os.environ.get("SALONDESK_TOKEN")
    if supplied is not None:
        if not isinstance(supplied, str) or len(supplied) < MIN_TOKEN_LENGTH:
            raise ValidationError(
                f"Access token must be at least {MIN_TOKEN_LENGTH} "
                "characters; set a longer SALONDESK_TOKEN or leave it "
                "unset to generate one.")
        resolved = supplied
    else:
        resolved = secrets.token_urlsafe(32)
    server = ThreadingHTTPServer((host, port), _Handler)
    server.daemon_threads = True
    server.store = store  # type: ignore[attr-defined]
    server.access_token = resolved  # type: ignore[attr-defined]
    server.bound_host = host  # type: ignore[attr-defined]
    return server


def serve(store, host: str = "127.0.0.1", port: int = 8765,
          token: str | None = None) -> None:
    """Run the web interface until interrupted."""
    server = make_server(store, host=host, port=port, token=token)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
