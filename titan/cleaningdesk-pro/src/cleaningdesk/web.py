"""Local web dashboard for CleaningDesk Pro.

Standard-library ``http.server`` only.  Security model (per SPEC):

- Token auth: ``Authorization: Bearer <token>`` or the ``cd_token``
  cookie (HttpOnly, SameSite=Strict) set by ``POST /login``.  A
  configured token must be at least 16 characters; failed logins are
  rate-limited per client IP.  Binding a non-loopback interface
  prints a warning to stderr.
- Host header allowlist with strict parsing (localhost names plus
  ``$CLEANINGDESK_ALLOWED_HOSTS``); anything else gets 403.
- CSRF: every POST except ``/login`` must carry the hidden ``csrf``
  field, an HMAC of the token.  Secret comparisons run on UTF-8
  bytes so non-ASCII input can never crash them.
- Security headers on every response, 1 MiB request-body cap,
  chunked request bodies rejected, connections closed whenever a
  response is sent without consuming the request body (no keep-alive
  desync), socket timeouts, and all user data HTML-escaped.
  Database lock contention maps to 503, other database/magnitude
  failures to a clean error page, never an empty reply.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import ipaddress
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import reports, services
from .domain import format_money
from .errors import CleaningDeskError, LockedError, ValidationError
from .store import Store

__all__ = ["make_server", "serve"]

MAX_BODY_BYTES = 1024 * 1024  # 1 MiB
MIN_TOKEN_LENGTH = 16
# Login rate limiting: this many failures from one IP inside the
# window locks further login attempts from that IP for the lockout.
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 300
LOGIN_LOCKOUT_SECONDS = 60
_COOKIE_NAME = "cd_token"
_BASE_ALLOWED_HOSTS = {"localhost", "127.0.0.1", "::1"}

_SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Content-Security-Policy",
     "default-src 'self'; style-src 'unsafe-inline'"),
)

_STYLE = """
body { font-family: system-ui, sans-serif; margin: 2rem auto; max-width: 70rem;
       padding: 0 1rem; color: #1a1a1a; }
nav a { margin-right: 1rem; }
table { border-collapse: collapse; margin: 1rem 0; width: 100%; }
th, td { border: 1px solid #ccc; padding: 0.35rem 0.6rem; text-align: left; }
th { background: #f0f0f0; }
form.inline { display: inline; }
fieldset { margin: 1rem 0; }
label { display: block; margin: 0.4rem 0; }
.error { color: #b00020; }
""".strip()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _csrf_value(token: str) -> str:
    return hmac.new(
        token.encode("utf-8", "surrogateescape"), b"csrf",
        hashlib.sha256).hexdigest()


def _secret_equal(supplied, expected) -> bool:
    """Constant-time secret comparison that never crashes.

    ``hmac.compare_digest`` rejects non-ASCII ``str`` operands with
    TypeError, so both sides are encoded to UTF-8 bytes first (with
    surrogateescape so even a token read from the environment with
    undecodable bytes compares safely).
    """
    if not isinstance(supplied, str) or not isinstance(expected, str):
        return False
    return hmac.compare_digest(
        supplied.encode("utf-8", "surrogateescape"),
        expected.encode("utf-8", "surrogateescape"),
    )


def _esc(value) -> str:
    if value is None:
        return "-"
    return html.escape(str(value), quote=True)


def _fmt_cell(key, value) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if key in ("active", "done") and value in (0, 1):
        return "yes" if value else "no"
    if key is not None and key.endswith("_cents") and isinstance(value, int):
        return format_money(value)
    if isinstance(value, float):
        if key is not None and "rate" in key and 0.0 <= value <= 1.0:
            return f"{value * 100:.1f}%"
        return f"{value:.2f}"
    if isinstance(value, (list, tuple)):
        return ", ".join(str(item) for item in value) if value else "-"
    text = str(value)
    return text if text else "-"


def _table_html(rows, preferred=None) -> str:
    rows = list(rows or [])
    if not rows:
        return "<p>(none)</p>"
    columns = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        for key, value in row.items():
            if isinstance(value, (dict, list)):
                continue
            if key not in columns:
                columns.append(key)
    if preferred:
        columns = [key for key in preferred if key in columns]
    if not columns:
        return "<p>(none)</p>"
    head = "".join(f"<th>{_esc(column)}</th>" for column in columns)
    body_rows = []
    for row in rows:
        cells = "".join(
            f"<td>{_esc(_fmt_cell(column, row.get(column)))}</td>"
            for column in columns
        )
        body_rows.append(f"<tr>{cells}</tr>")
    return (f"<table><thead><tr>{head}</tr></thead>"
            f"<tbody>{''.join(body_rows)}</tbody></table>")


def _record_html(record, depth=0) -> str:
    if not isinstance(record, dict):
        return f"<p>{_esc(_fmt_cell(None, record))}</p>"
    parts = ["<table><tbody>"]
    for key, value in record.items():
        if isinstance(value, dict):
            rendered = _record_html(value, depth + 1)
        elif isinstance(value, list) and value and all(
                isinstance(item, dict) for item in value):
            rendered = _table_html(value)
        else:
            rendered = _esc(_fmt_cell(key, value))
        parts.append(f"<tr><th>{_esc(key)}</th><td>{rendered}</td></tr>")
    parts.append("</tbody></table>")
    return "".join(parts)


_CLIENT_COLS = ["id", "name", "email", "phone", "address", "active"]
_JOB_COLS = [
    "id", "scheduled_date", "start_time", "duration_minutes", "site_id",
    "site_name", "client_name", "cleaner_id", "cleaner_name", "status",
    "price_cents",
]
_CHARGE_COLS = [
    "id", "client_id", "job_id", "description", "net_cents",
    "discount_cents", "total_cents", "paid_cents", "outstanding_cents",
    "status", "issued_date", "due_date",
]
_SUPPLY_COLS = [
    "id", "name", "unit", "stock_qty", "reorder_level",
    "unit_cost_cents", "active",
]
_ISSUE_COLS = ["id", "site_id", "job_id", "severity", "status", "description"]


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        # A client that vanishes mid-response (or stalls past the
        # socket timeout) is not a server fault worth a traceback.
        import sys as _sys
        exc = _sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError,
                            TimeoutError)):
            return
        super().handle_error(request, client_address)

    # Set by make_server.
    store = None          # shared Store instance, or None in path mode
    store_path = None     # database file path, or None in store mode
    token = ""
    token_generated = False
    csrf = ""
    login_failures = None   # ip -> [failure_count, window_start, locked_until]
    login_lock = None

    @contextmanager
    def store_ctx(self):
        """Yield a Store safe to use from a handler thread.

        In path mode each request opens its own connection (the file
        database is in WAL mode), so no connection is shared across
        threads.  A caller-supplied Store (e.g. ``:memory:``) is
        shared under a lock instead.
        """
        if self.store_path is not None:
            store = Store(self.store_path)
            try:
                yield store
            finally:
                store.close()
        else:
            import threading

            lock = getattr(self, "_store_lock", None)
            if lock is None:
                lock = self._store_lock = threading.Lock()
            with lock:
                yield self.store


# Strict Host grammar: a hostname (labels of letters/digits/hyphens)
# or a bracketed IPv6 literal, with an optional numeric port.  No
# whitespace, underscores, userinfo, trailing dots, or unbracketed
# IPv6 - anything outside this shape is rejected outright.
_HOST_RE = re.compile(
    r"^(localhost|127\.0\.0\.1|\[::1\]"
    r"|[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*"
    r"|\[[0-9a-f:]+\])(?::([0-9]+))?$",
    re.IGNORECASE,
)


def _parse_host(value):
    """Parse a Host header / allowlist entry strictly.

    Returns ``(hostname, port_or_None)`` with the hostname lowercased
    and IPv6 brackets removed, or ``None`` when the value does not
    match the strict grammar.
    """
    if not isinstance(value, str):
        return None
    match = _HOST_RE.match(value.strip())
    if not match:
        return None
    hostname = match.group(1).lower()
    if hostname.startswith("["):
        hostname = hostname[1:-1]
    return hostname, match.group(2)


def _allowed_hosts() -> dict:
    """Map allowed hostname -> required port (None = any port)."""
    hosts = {name: None for name in _BASE_ALLOWED_HOSTS}
    extra = os.environ.get("CLEANINGDESK_ALLOWED_HOSTS", "")
    for entry in extra.split(","):
        parsed = _parse_host(entry)
        if parsed is None:
            continue  # malformed allowlist entries are ignored
        hostname, port = parsed
        # An entry without a port allows any port; an entry with a
        # port pins that port (unless a portless entry also exists).
        if hostname not in hosts or port is None:
            hosts[hostname] = port
    return hosts


# ---------------------------------------------------------------------------
# Request handler
# ---------------------------------------------------------------------------

class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "CleaningDeskPro"
    # Socket timeout (seconds) so a stalled client cannot pin a
    # handler thread forever.
    timeout = 30

    # -- plumbing ------------------------------------------------------

    def log_message(self, format, *args):  # noqa: A002 - stdlib name
        pass  # keep test and terminal output clean

    def handle_one_request(self):
        # One handler instance serves a whole keep-alive connection;
        # per-request state must not leak between requests.
        self._body_consumed = False
        self._response_sent = False
        super().handle_one_request()

    def do_GET(self):
        self._handle(head_only=False)

    def do_HEAD(self):
        self._handle(head_only=True)

    def do_POST(self):
        self._handle(head_only=False)

    def do_PUT(self):
        self._method_not_allowed()

    def do_DELETE(self):
        self._method_not_allowed()

    def do_PATCH(self):
        self._method_not_allowed()

    def do_OPTIONS(self):
        self._method_not_allowed()

    def do_TRACE(self):
        self._method_not_allowed()

    def do_CONNECT(self):
        self._method_not_allowed()

    def __getattr__(self, name):
        # Any other HTTP method gets the same clean 405 (with
        # security headers) instead of BaseHTTPRequestHandler's
        # bare 501 page.
        if name.startswith("do_"):
            return self._method_not_allowed
        raise AttributeError(name)

    def _method_not_allowed(self):
        if self._reject_transfer_encoding():
            return
        self._send(405, self._page("Method not allowed",
                                   "<p class='error'>Method not allowed.</p>"),
                   extra_headers=(("Allow", "GET, HEAD, POST"),))

    def send_error(self, code, message=None, explain=None):
        """Error page for malformed requests, with security headers."""
        self.close_connection = True
        try:
            self._send(code, self._page(
                "Error", "<p class='error'>Bad request.</p>",
                authenticated=False),
                extra_headers=(("Connection", "close"),))
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _request_body_unconsumed(self) -> bool:
        """True when a request body is still sitting unread.

        Responding without consuming it would desync keep-alive:
        the leftover body would be parsed as the next request.
        """
        if getattr(self, "_body_consumed", False):
            return False
        headers = getattr(self, "headers", None)
        if headers is None:
            return False
        if headers.get("Transfer-Encoding") is not None:
            return True
        raw_length = headers.get("Content-Length")
        if raw_length is None:
            return False
        return raw_length.strip() not in ("", "0")

    def _send(self, status, body, content_type="text/html; charset=utf-8",
              extra_headers=(), head_only=False):
        if isinstance(body, str):
            body = body.encode("utf-8")
        extra_headers = tuple(extra_headers)
        if self._request_body_unconsumed():
            self.close_connection = True
            if not any(name.lower() == "connection"
                       for name, _ in extra_headers):
                extra_headers += (("Connection", "close"),)
        self._response_sent = True
        self.send_response(status)
        for name, value in _SECURITY_HEADERS:
            self.send_header(name, value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in extra_headers:
            self.send_header(name, value)
        self.end_headers()
        if not head_only and getattr(self, "command", None) != "HEAD" \
                and body:
            self.wfile.write(body)

    def _redirect(self, location, extra_headers=()):
        self._send(303, f"<p>See <a href='{_esc(location)}'>"
                        f"{_esc(location)}</a>.</p>",
                   extra_headers=(("Location", location),) + tuple(extra_headers))

    def _page(self, title, content, authenticated=True):
        nav = ""
        if authenticated:
            csrf = self.server.csrf
            nav = (
                "<nav>"
                "<a href='/'>Dashboard</a>"
                "<a href='/schedule'>Schedule</a>"
                "<a href='/clients'>Clients</a>"
                "<a href='/jobs'>Jobs</a>"
                "<a href='/charges'>Charges</a>"
                "<a href='/supplies'>Supplies</a>"
                "<a href='/issues'>Issues</a>"
                "<form class='inline' method='post' action='/logout'>"
                f"<input type='hidden' name='csrf' value='{_esc(csrf)}'>"
                "<button type='submit'>Log out</button></form>"
                "</nav>"
            )
        return (
            "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
            f"<title>{_esc(title)} - CleaningDesk Pro</title>"
            f"<style>{_STYLE}</style></head><body>"
            f"<h1>{_esc(title)}</h1>{nav}{content}</body></html>"
        )

    def _error_page(self, status, message, authenticated=True):
        self._send(status, self._page(
            "Error", f"<p class='error'>{_esc(message)}</p>",
            authenticated=authenticated))

    def _csrf_field(self):
        return (f"<input type='hidden' name='csrf' "
                f"value='{_esc(self.server.csrf)}'>")

    # -- auth ----------------------------------------------------------

    def _host_allowed(self) -> bool:
        parsed = _parse_host(self.headers.get("Host"))
        if parsed is None:
            return False
        hostname, port = parsed
        allowed = _allowed_hosts()
        if hostname not in allowed:
            return False
        required_port = allowed[hostname]
        return required_port is None or required_port == port

    def _authenticated(self) -> bool:
        token = self.server.token
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return _secret_equal(auth[len("Bearer "):], token)
        cookie_header = self.headers.get("Cookie", "")
        for part in cookie_header.split(";"):
            name, _, value = part.strip().partition("=")
            if name == _COOKIE_NAME and value:
                return _secret_equal(unquote(value), token)
        return False

    def _reject_transfer_encoding(self) -> bool:
        """Reject chunked (or any Transfer-Encoding) request bodies.

        The stdlib handler does not decode chunked bodies; reading
        them as Content-Length would desync the connection.  Returns
        True when the request was rejected (400, connection closed).
        """
        if self.headers.get("Transfer-Encoding") is None:
            return False
        self.close_connection = True
        self._send(400, self._page(
            "Error",
            "<p class='error'>Transfer-Encoding is not supported.</p>",
            authenticated=False),
            extra_headers=(("Connection", "close"),))
        return True

    def _read_form(self):
        """Read and parse a form body; returns dict or None if rejected."""
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            length = 0
        else:
            try:
                length = int(raw_length)
            except ValueError:
                self._error_page(400, "Invalid Content-Length.",
                                 authenticated=False)
                return None
        if length < 0:
            self._error_page(400, "Invalid Content-Length.",
                             authenticated=False)
            return None
        if length > MAX_BODY_BYTES:
            # Do not read the oversized body; close the connection.
            self.close_connection = True
            self._send(413, self._page(
                "Error", "<p class='error'>Request body too large.</p>",
                authenticated=False),
                extra_headers=(("Connection", "close"),))
            return None
        raw = self.rfile.read(length) if length else b""
        self._body_consumed = True
        parsed = parse_qs(raw.decode("utf-8", errors="replace"),
                          keep_blank_values=True)
        return {key: values[0] if values else ""
                for key, values in parsed.items()}

    # -- routing -------------------------------------------------------

    def _handle(self, head_only):
        try:
            self._handle_inner(head_only)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except LockedError:
            self._guard_error(503,
                              "Database is locked; try again shortly.")
        except CleaningDeskError as exc:
            self._guard_error(400, str(exc))
        except (sqlite3.Error, OverflowError, ValueError):
            # Malformed URLs, absurd magnitudes, database failures:
            # a clean error page, never an empty reply or traceback.
            self._guard_error(400, "Bad request.")

    def _guard_error(self, status, message):
        if getattr(self, "_response_sent", False):
            self.close_connection = True
            return
        self._error_page(status, message, authenticated=False)

    def _handle_inner(self, head_only):
        self._body_consumed = False
        if self._reject_transfer_encoding():
            return
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) > 1:
            self.close_connection = True
            self._send(400, self._page(
                "Error",
                "<p class='error'>Duplicate Content-Length.</p>",
                authenticated=False),
                extra_headers=(("Connection", "close"),),
                head_only=head_only)
            return
        if not self._host_allowed():
            self._send(403, self._page(
                "Forbidden", "<p class='error'>Host not allowed.</p>",
                authenticated=False), head_only=head_only)
            return
        parsed = urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = {key: values[0] for key, values in
                 parse_qs(parsed.query, keep_blank_values=True).items()}

        if path == "/login":
            if self.command == "GET" or head_only:
                self._send(200, self._login_page(), head_only=head_only)
            elif self.command == "POST":
                self._do_login()
            else:
                self._method_not_allowed()
            return

        if not self._authenticated():
            if path == "/" and self.command in ("GET", "HEAD"):
                self._send(200, self._login_page(), head_only=head_only)
            else:
                self._send(401, self._page(
                    "Login required",
                    "<p class='error'>Login required. "
                    "<a href='/login'>Log in</a>.</p>",
                    authenticated=False), head_only=head_only)
            return

        if self.command == "POST":
            self._do_post(path)
        elif self.command in ("GET", "HEAD"):
            self._do_get(path, query, head_only)
        else:
            self._method_not_allowed()

    def _login_page(self, error=""):
        error_html = (f"<p class='error'>{_esc(error)}</p>" if error else "")
        content = (
            error_html
            + "<form method='post' action='/login'>"
              "<label>Access token "
              "<input type='password' name='token' autocomplete='off'>"
              "</label>"
              "<button type='submit'>Log in</button></form>"
        )
        return self._page("Log in", content, authenticated=False)

    def _login_state(self):
        """(failures dict, lock), initialised lazily on the server."""
        if getattr(self.server, "login_failures", None) is None:
            self.server.login_failures = {}
            self.server.login_lock = threading.Lock()
        return self.server.login_failures, self.server.login_lock

    def _do_login(self):
        form = self._read_form()
        if form is None:
            return
        client_ip = self.client_address[0] if self.client_address else "?"
        failures, lock = self._login_state()
        now = time.monotonic()
        with lock:
            # Prune stale entries so the dict cannot grow unbounded.
            for ip in [ip for ip, state in failures.items()
                       if now - state[1] > LOGIN_WINDOW_SECONDS
                       and state[2] <= now]:
                del failures[ip]
            state = failures.get(client_ip)
            locked_for = 0
            if state is not None and state[2] > now:
                locked_for = int(state[2] - now) + 1
        if locked_for:
            self._send(429, self._login_page(
                "Too many failed login attempts. Try again later."),
                extra_headers=(("Retry-After", str(locked_for)),))
            return
        supplied = form.get("token", "")
        if not supplied or not _secret_equal(supplied, self.server.token):
            with lock:
                state = failures.get(client_ip)
                if state is None or now - state[1] > LOGIN_WINDOW_SECONDS:
                    state = [0, now, 0.0]
                    failures[client_ip] = state
                state[0] += 1
                if state[0] >= LOGIN_MAX_FAILURES:
                    state[2] = now + LOGIN_LOCKOUT_SECONDS
            self._send(401, self._login_page("Invalid token."))
            return
        with lock:
            failures.pop(client_ip, None)
        cookie = (f"{_COOKIE_NAME}={quote(self.server.token, safe='')}; "
                  "Path=/; HttpOnly; SameSite=Strict")
        self._redirect("/", extra_headers=(("Set-Cookie", cookie),))

    def _do_get(self, path, query, head_only):
        try:
            with self.server.store_ctx() as store:
                if path == "/":
                    content = _record_html(reports.dashboard(store))
                    title = "Dashboard"
                elif path == "/schedule":
                    today = datetime.now(timezone.utc).date()
                    rows = reports.schedule(
                        store, today.isoformat(),
                        (today + timedelta(days=13)).isoformat())
                    content = ("<p>Next 14 days.</p>"
                               + _table_html(rows, _JOB_COLS))
                    title = "Schedule"
                elif path == "/clients":
                    rows = services.list_clients(
                        store, search=query.get("search", ""))
                    content = _table_html(rows, _CLIENT_COLS) + self._client_form()
                    title = "Clients"
                elif path == "/jobs":
                    rows = services.list_jobs(
                        store, status=query.get("status") or None)
                    content = (self._jobs_table(rows[:200])
                               + self._job_form())
                    title = "Jobs"
                elif path == "/charges":
                    rows = services.list_charges(
                        store, status=query.get("status") or None)
                    content = (_table_html(rows[:200], _CHARGE_COLS)
                               + self._payment_form())
                    title = "Charges"
                elif path == "/supplies":
                    rows = services.list_supplies(store)
                    content = _table_html(rows, _SUPPLY_COLS)
                    title = "Supplies"
                elif path == "/issues":
                    rows = services.list_issues(
                        store, status=query.get("status") or None)
                    content = self._issues_table(rows)
                    title = "Issues"
                else:
                    self._error_page(404, "Page not found.")
                    return
        except LockedError:
            self._error_page(503, "Database is locked; try again shortly.")
            return
        except CleaningDeskError as exc:
            self._error_page(400, str(exc))
            return
        except (sqlite3.Error, OverflowError, ValueError):
            self._error_page(500, "Internal database error.")
            return
        self._send(200, self._page(title, content), head_only=head_only)

    def _do_post(self, path):
        form = self._read_form()
        if form is None:
            return
        supplied_csrf = form.get("csrf", "")
        if not supplied_csrf or not _secret_equal(
                supplied_csrf, self.server.csrf):
            self._error_page(403, "Invalid or missing CSRF token.")
            return
        try:
            with self.server.store_ctx() as store:
                location = self._dispatch_post(store, path, form)
        except LockedError:
            self._error_page(503, "Database is locked; try again shortly.")
            return
        except CleaningDeskError as exc:
            self._error_page(400, str(exc))
            return
        except (ValueError, KeyError, OverflowError) as exc:
            self._error_page(400, f"Invalid form data: {exc}")
            return
        except sqlite3.Error:
            self._error_page(500, "Internal database error.")
            return
        if location is None:
            self._error_page(404, "Page not found.")
            return
        if path == "/logout":
            expired = (f"{_COOKIE_NAME}=; Path=/; HttpOnly; "
                       "SameSite=Strict; Max-Age=0")
            self._redirect("/login",
                           extra_headers=(("Set-Cookie", expired),))
            return
        self._redirect(location)

    def _dispatch_post(self, store, path, form):
        """Run a form action; return the redirect target or None (404)."""
        if path == "/logout":
            return "/login"
        if path == "/clients":
            services.add_client(
                store, form.get("name", ""), email=form.get("email", ""),
                phone=form.get("phone", ""), address=form.get("address", ""),
                notes=form.get("notes", ""))
            return "/clients"
        if path == "/jobs":
            cleaner_raw = form.get("cleaner_id", "").strip()
            checklist = [line.strip() for line in
                         form.get("checklist", "").splitlines() if line.strip()]
            services.add_job(
                store,
                _form_int(form, "site_id"),
                form.get("scheduled_date", ""),
                form.get("start_time", ""),
                _form_int(form, "duration_minutes"),
                form.get("price", ""),
                cleaner_id=(_parse_int_str(cleaner_raw, "cleaner_id")
                            if cleaner_raw else None),
                notes=form.get("notes", ""),
                checklist=checklist or None)
            return "/jobs"
        if path == "/payments":
            paid_date = form.get("paid_date", "").strip() or None
            services.record_payment(
                store, _form_int(form, "charge_id"), form.get("amount", ""),
                method=form.get("method", "transfer") or "transfer",
                paid_date=paid_date, reference=form.get("reference", ""))
            return "/charges"
        parts = [part for part in path.split("/") if part]
        if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "complete":
            services.complete_job(
                store, _path_int(parts[1]),
                force=form.get("force") in ("1", "on", "true"))
            return "/jobs"
        if len(parts) == 3 and parts[0] == "charges" and parts[2] == "pay":
            paid_date = form.get("paid_date", "").strip() or None
            services.record_payment(
                store, _path_int(parts[1]), form.get("amount", ""),
                method=form.get("method", "transfer") or "transfer",
                paid_date=paid_date, reference=form.get("reference", ""))
            return "/charges"
        if len(parts) == 3 and parts[0] == "issues" and parts[2] == "resolve":
            services.resolve_issue(store, _path_int(parts[1]))
            return "/issues"
        return None

    # -- page fragments --------------------------------------------------

    def _client_form(self):
        return (
            "<fieldset><legend>Add client</legend>"
            "<form method='post' action='/clients'>"
            + self._csrf_field()
            + "<label>Name <input name='name' required></label>"
              "<label>Email <input name='email'></label>"
              "<label>Phone <input name='phone'></label>"
              "<label>Address <input name='address'></label>"
              "<label>Notes <input name='notes'></label>"
              "<button type='submit'>Add client</button>"
              "</form></fieldset>"
        )

    def _job_form(self):
        return (
            "<fieldset><legend>Add job</legend>"
            "<form method='post' action='/jobs'>"
            + self._csrf_field()
            + "<label>Site id <input name='site_id' type='number' required></label>"
              "<label>Date <input name='scheduled_date' type='date' required></label>"
              "<label>Start time <input name='start_time' type='time' required></label>"
              "<label>Duration minutes "
              "<input name='duration_minutes' type='number' required></label>"
              "<label>Price <input name='price' required></label>"
              "<label>Cleaner id (optional) "
              "<input name='cleaner_id' type='number'></label>"
              "<label>Notes <input name='notes'></label>"
              "<label>Checklist (one label per line) "
              "<textarea name='checklist'></textarea></label>"
              "<button type='submit'>Add job</button>"
              "</form></fieldset>"
        )

    def _payment_form(self):
        methods = "".join(
            f"<option value='{_esc(method)}'>{_esc(method)}</option>"
            for method in ("transfer", "cash", "card", "check", "other"))
        return (
            "<fieldset><legend>Record payment</legend>"
            "<form method='post' action='/payments'>"
            + self._csrf_field()
            + "<label>Charge id <input name='charge_id' type='number' required></label>"
              "<label>Amount <input name='amount' required></label>"
              f"<label>Method <select name='method'>{methods}</select></label>"
              "<label>Paid date <input name='paid_date' type='date'></label>"
              "<label>Reference <input name='reference'></label>"
              "<button type='submit'>Record payment</button>"
              "</form></fieldset>"
        )

    def _jobs_table(self, rows):
        if not rows:
            return "<p>(none)</p>"
        columns = [column for column in _JOB_COLS
                   if any(column in row for row in rows)]
        head = "".join(f"<th>{_esc(column)}</th>" for column in columns)
        head += "<th>action</th>"
        body_rows = []
        for row in rows:
            cells = "".join(
                f"<td>{_esc(_fmt_cell(column, row.get(column)))}</td>"
                for column in columns)
            action = ""
            if row.get("status") in ("scheduled", "in_progress"):
                action = (
                    f"<form class='inline' method='post' "
                    f"action='/jobs/{_esc(row.get('id'))}/complete'>"
                    + self._csrf_field()
                    + "<label><input type='checkbox' name='force' value='1'>"
                      " force</label>"
                      "<button type='submit'>Complete</button></form>"
                )
            body_rows.append(f"<tr>{cells}<td>{action}</td></tr>")
        return (f"<table><thead><tr>{head}</tr></thead>"
                f"<tbody>{''.join(body_rows)}</tbody></table>")

    def _issues_table(self, rows):
        if not rows:
            return "<p>(none)</p>"
        columns = [column for column in _ISSUE_COLS
                   if any(column in row for row in rows)]
        head = "".join(f"<th>{_esc(column)}</th>" for column in columns)
        head += "<th>action</th>"
        body_rows = []
        for row in rows:
            cells = "".join(
                f"<td>{_esc(_fmt_cell(column, row.get(column)))}</td>"
                for column in columns)
            action = ""
            if row.get("status") == "open":
                action = (
                    f"<form class='inline' method='post' "
                    f"action='/issues/{_esc(row.get('id'))}/resolve'>"
                    + self._csrf_field()
                    + "<button type='submit'>Resolve</button></form>"
                )
            body_rows.append(f"<tr>{cells}<td>{action}</td></tr>")
        return (f"<table><thead><tr>{head}</tr></thead>"
                f"<tbody>{''.join(body_rows)}</tbody></table>")


_ASCII_INT_RE = re.compile(r"^-?[0-9]+$")


def _parse_int_str(raw, field) -> int:
    """Strict ASCII integer: no Unicode digits, signs only as '-'."""
    text = str(raw).strip()
    if not _ASCII_INT_RE.match(text) or len(text.lstrip("-")) > 19:
        raise ValidationError(f"{field} must be an integer")
    value = int(text)
    if abs(value) > 2 ** 63 - 1:
        raise ValidationError(f"{field} is out of range")
    return value


def _form_int(form, field) -> int:
    return _parse_int_str(form.get(field) or "", field)


def _path_int(raw) -> int:
    return _parse_int_str(raw, "id")


# ---------------------------------------------------------------------------
# Server construction
# ---------------------------------------------------------------------------

def make_server(store_or_path, host="127.0.0.1", port=8765, token=None):
    """Create (but do not start) the dashboard HTTP server.

    ``store_or_path`` is a :class:`~cleaningdesk.store.Store` or a
    database file path.  The token comes from the argument, else
    ``$CLEANINGDESK_TOKEN``, else a freshly generated one (exposed as
    ``server.token`` with ``server.token_generated`` True; only
    :func:`serve` prints it).  A configured token shorter than
    ``MIN_TOKEN_LENGTH`` characters is rejected.  Binding a
    non-loopback host prints a warning to stderr.
    """
    resolved_token = token or os.environ.get("CLEANINGDESK_TOKEN") or None
    token_generated = resolved_token is None
    if token_generated:
        resolved_token = secrets.token_urlsafe(32)
    elif len(resolved_token) < MIN_TOKEN_LENGTH:
        raise ValidationError(
            f"access token must be at least {MIN_TOKEN_LENGTH}"
            " characters long; choose a longer token or leave it"
            " unset to have one generated"
        )
    if not _is_loopback_host(host):
        print(
            f"warning: binding {host!r} exposes the dashboard beyond"
            " this machine; anyone who can reach it and obtain the"
            " token has full access. Prefer 127.0.0.1 behind your own"
            " authenticated TLS reverse proxy.",
            file=sys.stderr, flush=True,
        )

    server = _Server((host, port), _Handler)
    if isinstance(store_or_path, (str, Path)):
        path = str(store_or_path)
        if path == ":memory:":
            server.store = Store(path)
            server.store_path = None
        else:
            # Create the schema up front so a bad path fails here,
            # not on the first request.
            Store(path).close()
            server.store = None
            server.store_path = path
    else:
        server.store = store_or_path
        server.store_path = None
    server.token = resolved_token
    server.token_generated = token_generated
    server.csrf = _csrf_value(resolved_token)
    server.login_failures = {}
    server.login_lock = threading.Lock()
    return server


def _is_loopback_host(host) -> bool:
    if not isinstance(host, str) or not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def serve(store_or_path, host="127.0.0.1", port=8765, token=None) -> int:
    """Start the dashboard and serve until interrupted."""
    server = make_server(store_or_path, host=host, port=port, token=token)
    actual_port = server.server_address[1]
    print(f"CleaningDesk Pro web dashboard: http://{host}:{actual_port}/",
          flush=True)
    if server.token_generated:
        print(f"Access token: {server.token}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
