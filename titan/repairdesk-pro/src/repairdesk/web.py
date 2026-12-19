"""Local web UI and JSON API for RepairDesk Pro.

Standard library only. The server is designed for a single shop on a
trusted machine: it binds to loopback by default, requires a token for
any non-loopback bind, and never puts the token in URLs or logs.

Authentication model:
- Browser pages use a login form that exchanges the access token for a
  server-side session; the session cookie is HttpOnly + SameSite=Strict.
- State-changing browser forms carry a per-session CSRF token.
- The JSON API (``/api/*``) uses ``Authorization: Bearer <token>`` only;
  a session cookie alone is not accepted there, which keeps the API
  immune to CSRF by construction.

Sibling modules (``store``, ``services``, ``reports``) are imported
lazily per request so this module stays importable on its own and each
request opens a fresh ``Store`` (SQLite connections are not shared
across threads).
"""

from __future__ import annotations

import html
import ipaddress
import json
import os
import secrets
import threading
import time
from contextlib import contextmanager
from datetime import date
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

MAX_BODY_BYTES = 64 * 1024
SESSION_TTL_SECONDS = 8 * 60 * 60
AUTH_FAILURE_LIMIT = 10
AUTH_FAILURE_WINDOW_SECONDS = 5 * 60
TOKEN_ENV_VAR = "REPAIRDESK_TOKEN"
MIN_TOKEN_LENGTH = 12
MAX_SESSIONS = 1000
MAX_AUTH_FAILURE_IPS = 10000
HANDLER_TIMEOUT_SECONDS = 30
SESSION_COOKIE = "rd_session"

STATUSES = (
    "received",
    "diagnosing",
    "awaiting_approval",
    "in_repair",
    "quality_check",
    "ready",
    "delivered",
    "cancelled",
)

_LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}
_WILDCARD_HOSTS = {"0.0.0.0", "::", ""}


def _is_loopback(host: str) -> bool:
    if host in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _digest_eq(supplied: str, expected: str) -> bool:
    """Constant-time compare on UTF-8 bytes.

    ``secrets.compare_digest`` on ``str`` rejects non-ASCII, which would
    turn a non-ASCII token (or login attempt) into a 500 instead of a
    clean accept/reject.
    """
    return secrets.compare_digest(
        supplied.encode("utf-8", "surrogatepass"),
        expected.encode("utf-8", "surrogatepass"),
    )


def _is_busy(exc: BaseException) -> bool:
    return type(exc).__name__ == "DatabaseBusyError" or (
        type(exc).__name__ == "OperationalError"
        and ("locked" in str(exc).lower() or "busy" in str(exc).lower())
    )


def resolve_token(host: str, token: str | None) -> tuple[str, bool]:
    """Return ``(token, generated)`` or raise for unsafe binds.

    A non-loopback bind without an explicit token (argument or
    ``REPAIRDESK_TOKEN``) is refused. On loopback with no token, an
    ephemeral token is generated so the UI is never unauthenticated.
    """
    token = token or os.environ.get(TOKEN_ENV_VAR) or None
    if token:
        if len(token) < MIN_TOKEN_LENGTH:
            raise ValueError(
                f"access token is too short: use at least "
                f"{MIN_TOKEN_LENGTH} characters"
            )
        return token, False
    if not _is_loopback(host):
        raise ValueError(
            "refusing to bind non-loopback host "
            f"{host!r} without a token; pass --token or set {TOKEN_ENV_VAR}"
        )
    return secrets.token_urlsafe(32), True


class RepairDeskServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler_class, *, store_path, token):
        super().__init__(address, handler_class)
        self.store_path = store_path
        self.token = token
        self.bound_host = address[0]
        self._lock = threading.Lock()
        self._sessions: dict[str, dict] = {}
        self._auth_failures: dict[str, list[float]] = {}

    # -- sessions -----------------------------------------------------
    def create_session(self) -> tuple[str, str]:
        """Create a session, invalidating all prior sessions.

        There is a single shared access token, so a new login replaces
        any earlier browser session rather than accumulating them.
        """
        session_id = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions.clear()
            self._sessions[session_id] = {
                "csrf": csrf,
                "expires": time.monotonic() + SESSION_TTL_SECONDS,
            }
            while len(self._sessions) > MAX_SESSIONS:
                self._sessions.pop(next(iter(self._sessions)))
        return session_id, csrf

    def get_session(self, session_id: str | None) -> dict | None:
        if not session_id:
            return None
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return None
            if session["expires"] <= time.monotonic():
                del self._sessions[session_id]
                return None
            return dict(session)

    def destroy_session(self, session_id: str | None) -> None:
        if session_id:
            with self._lock:
                self._sessions.pop(session_id, None)

    def _prune_sessions_locked(self) -> None:
        now = time.monotonic()
        expired = [sid for sid, s in self._sessions.items() if s["expires"] <= now]
        for sid in expired:
            del self._sessions[sid]

    # -- failed-auth throttling ---------------------------------------
    def _prune_auth_failures_locked(self) -> None:
        now = time.monotonic()
        stale = [
            ip for ip, times in self._auth_failures.items()
            if not times
            or now - max(times) >= AUTH_FAILURE_WINDOW_SECONDS
        ]
        for ip in stale:
            del self._auth_failures[ip]
        while len(self._auth_failures) > MAX_AUTH_FAILURE_IPS:
            self._auth_failures.pop(next(iter(self._auth_failures)))

    def auth_throttled(self, ip: str) -> bool:
        now = time.monotonic()
        with self._lock:
            recent = [
                t
                for t in self._auth_failures.get(ip, [])
                if now - t < AUTH_FAILURE_WINDOW_SECONDS
            ]
            if recent:
                self._auth_failures[ip] = recent
            else:
                self._auth_failures.pop(ip, None)
            return len(recent) >= AUTH_FAILURE_LIMIT

    def record_auth_failure(self, ip: str) -> None:
        with self._lock:
            self._prune_auth_failures_locked()
            times = self._auth_failures.setdefault(ip, [])
            # Cap per-IP history; the limit is far below this.
            if len(times) < AUTH_FAILURE_LIMIT * 10:
                times.append(time.monotonic())
            self._prune_auth_failures_locked()

    def clear_auth_failures(self, ip: str) -> None:
        with self._lock:
            self._auth_failures.pop(ip, None)


def make_server(
    store_path,
    host: str = "127.0.0.1",
    port: int = 8765,
    token: str | None = None,
) -> RepairDeskServer:
    """Build (but do not start) the HTTP server. Used by tests."""
    resolved, generated = resolve_token(host, token)
    server = RepairDeskServer(
        (host, port), _Handler, store_path=store_path, token=resolved
    )
    if generated:
        # Printed exactly once, to stdout only; never in URLs or logs.
        print(f"RepairDesk Pro access token: {resolved}", flush=True)
    return server


def serve(
    store_path,
    host: str = "127.0.0.1",
    port: int = 8765,
    token: str | None = None,
) -> None:
    """Run the web UI until interrupted (Ctrl+C)."""
    server = make_server(store_path, host=host, port=port, token=token)
    actual_port = server.server_address[1]
    print(
        f"RepairDesk Pro web UI on http://{host}:{actual_port}/ "
        "(Ctrl+C to stop)",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


# ----------------------------------------------------------------------
# Data access (tolerant of dict / dataclass / sqlite3.Row shapes)
# ----------------------------------------------------------------------

def _siblings():
    from . import reports, services, store

    return store, services, reports


@contextmanager
def _open_store(store_path):
    store_mod, _, _ = _siblings()
    store = store_mod.Store(store_path)
    try:
        yield store
    finally:
        close = getattr(store, "close", None)
        if callable(close):
            close()


def _get(row, key, default=None):
    if row is None:
        return default
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key]  # sqlite3.Row
    except Exception:
        pass
    return getattr(row, key, default)


def _row_dict(row) -> dict:
    if isinstance(row, dict):
        return dict(row)
    keys = getattr(row, "keys", None)
    if callable(keys):  # sqlite3.Row
        return {k: row[k] for k in row.keys()}
    if hasattr(row, "__dict__"):
        return {k: v for k, v in vars(row).items() if not k.startswith("_")}
    return {"value": row}


def _jsonable(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return _jsonable(_row_dict(value))


def _list_entities(store, store_mod, name):
    """Call ``store.<name>()`` or ``store_module.<name>(store)``."""
    fn = getattr(store, name, None)
    if callable(fn):
        return list(fn())
    fn = getattr(store_mod, name, None)
    if callable(fn):
        return list(fn(store))
    raise AttributeError(f"neither Store nor store module provides {name}")


def _report(reports_mod, store, name, *args):
    """Call a report, tolerating an optional ``as_of`` parameter."""
    import inspect

    fn = getattr(reports_mod, name)
    params = [
        p
        for p in inspect.signature(fn).parameters.values()
        if p.kind
        in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL)
    ]
    if args and len(params) < 1 + len(args) and not any(
        p.kind == p.VAR_POSITIONAL for p in params
    ):
        return fn(store)
    return fn(store, *args)


def _change_status(services_mod, store, ticket_id, status):
    """Call services.change_status, tolerating an optional date arg."""
    import inspect

    fn = services_mod.change_status
    params = [
        p
        for p in inspect.signature(fn).parameters.values()
        if p.kind
        in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL)
    ]
    required = [p for p in params if p.default is p.empty]
    if len(required) >= 4:
        return fn(store, ticket_id, status, date.today().isoformat())
    return fn(store, ticket_id, status)


def _money(cents) -> str:
    try:
        cents = int(cents)
    except (TypeError, ValueError):
        return "" if cents is None else str(cents)
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"


# ----------------------------------------------------------------------
# HTML rendering (everything user-derived is escaped)
# ----------------------------------------------------------------------

def _esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _page(title: str, body: str, csrf: str | None = None) -> bytes:
    logout = ""
    if csrf:
        logout = (
            '<form method="post" action="/logout" class="logout">'
            f'<input type="hidden" name="csrf" value="{_esc(csrf)}">'
            "<button type=\"submit\">Log out</button></form>"
        )
    doc = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} - RepairDesk Pro</title>
<style>
body{{font-family:system-ui,sans-serif;margin:2rem auto;max-width:60rem;padding:0 1rem}}
nav a{{margin-right:1rem}} table{{border-collapse:collapse;width:100%}}
th,td{{border:1px solid #ccc;padding:.35rem .5rem;text-align:left}}
.logout{{display:inline}} .error{{color:#b00020}}
</style></head><body>
<header><strong>RepairDesk Pro</strong>
<nav><a href="/">Dashboard</a><a href="/tickets">Tickets</a>
<a href="/customers">Customers</a><a href="/parts">Parts</a>
<a href="/arrears">Arrears</a><a href="/overdue">Overdue</a>{logout}</nav>
</header><main><h1>{_esc(title)}</h1>{body}</main></body></html>"""
    return doc.encode("utf-8")


def _table(rows, link_id_prefix: str | None = None) -> str:
    rows = [_row_dict(r) for r in rows]
    if not rows:
        return "<p>Nothing to show.</p>"
    columns: list[str] = []
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    head = "".join(f"<th>{_esc(c)}</th>" for c in columns)
    body_rows = []
    for row in rows:
        cells = []
        for col in columns:
            value = row.get(col)
            if col.endswith("_cents") and isinstance(value, int):
                text = _money(value)
            elif isinstance(value, (dict, list)):
                text = json.dumps(_jsonable(value), ensure_ascii=False)
            else:
                text = "" if value is None else str(value)
            if link_id_prefix and col == "id" and value is not None:
                cells.append(
                    f'<td><a href="{_esc(link_id_prefix)}/{_esc(value)}">'
                    f"{_esc(text)}</a></td>"
                )
            else:
                cells.append(f"<td>{_esc(text)}</td>")
        body_rows.append("<tr>" + "".join(cells) + "</tr>")
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body_rows)}</tbody></table>"


def _definition_list(mapping: dict) -> str:
    items = []
    for key, value in mapping.items():
        if isinstance(value, dict):
            rendered = _definition_list(value)
        elif isinstance(value, list):
            rendered = _table(value)
        elif key.endswith("_cents") and isinstance(value, int):
            rendered = _esc(_money(value))
        else:
            rendered = _esc("" if value is None else value)
        items.append(f"<dt>{_esc(key)}</dt><dd>{rendered}</dd>")
    return "<dl>" + "".join(items) + "</dl>"


# ----------------------------------------------------------------------
# Request handler
# ----------------------------------------------------------------------

class _Handler(BaseHTTPRequestHandler):
    server_version = "RepairDeskPro"
    sys_version = ""
    timeout = HANDLER_TIMEOUT_SECONDS

    # -- plumbing ------------------------------------------------------
    def log_message(self, fmt, *args):  # never log query strings/tokens
        path = urlparse(self.path).path if self.path else "-"
        import sys

        sys.stderr.write(
            f"{self.client_address[0]} {self.command} {path}\n"
        )

    def _send(self, status, body: bytes, content_type, extra=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_html(self, status, body: bytes, extra=()):
        self._send(status, body, "text/html; charset=utf-8", extra)

    def _send_json(self, status, payload, extra=()):
        body = json.dumps(_jsonable(payload), ensure_ascii=False).encode()
        self._send(status, body, "application/json", extra)

    def _redirect(self, location, extra=()):
        self._send(
            HTTPStatus.SEE_OTHER,
            b"",
            "text/html; charset=utf-8",
            (("Location", location),) + tuple(extra),
        )

    def _error_page(self, status, message):
        self._send_html(
            status,
            _page("Error", f'<p class="error">{_esc(message)}</p>'),
        )

    def _error_json(self, status, message):
        self._send_json(status, {"error": message})

    # -- request guards --------------------------------------------------
    def _host_allowed(self) -> bool:
        raw = self.headers.get("Host", "")
        host = raw.strip()
        # Reject userinfo-like or otherwise malformed Host values
        # (e.g. "127.0.0.1@evil.example") outright.
        if not host or any(c in host for c in "@ /\\\t\r\n"):
            return False
        if host.startswith("["):  # [::1]:8765
            closing = host.find("]")
            if closing < 0:
                return False
            rest = host[closing + 1:]
            if rest and not (rest.startswith(":") and rest[1:].isdigit()):
                return False
            host = host[1:closing]
        elif ":" in host:
            host, _, port = host.rpartition(":")
            if not port.isdigit():
                return False
        host = host.lower()
        bound = str(self.server.bound_host).lower()
        if bound in _WILDCARD_HOSTS:
            # Wildcard bind already requires a token; any Host is
            # accepted because the LAN address is not known here.
            return True
        return host in _LOOPBACK_NAMES or host == bound

    def _read_body(self) -> bytes | None:
        """Return body bytes, or None after sending an error response."""
        if self.headers.get("Transfer-Encoding"):
            self._error_json(HTTPStatus.BAD_REQUEST, "chunked bodies unsupported")
            return None
        raw = self.headers.get("Content-Length")
        if raw is None:
            return b""
        try:
            length = int(raw)
        except ValueError:
            self._error_json(HTTPStatus.BAD_REQUEST, "invalid Content-Length")
            return None
        if length < 0:
            self._error_json(HTTPStatus.BAD_REQUEST, "invalid Content-Length")
            return None
        if length > MAX_BODY_BYTES:
            self._error_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request body too large"
            )
            return None
        return self.rfile.read(length) if length else b""

    def _session(self) -> dict | None:
        cookie = self.headers.get("Cookie", "")
        session_id = None
        for part in cookie.split(";"):
            name, _, value = part.strip().partition("=")
            if name == SESSION_COOKIE:
                session_id = value
        session = self.server.get_session(session_id)
        if session is not None:
            session["id"] = session_id
        return session

    def _bearer_ok(self) -> bool:
        header = self.headers.get("Authorization", "")
        scheme, _, value = header.partition(" ")
        if scheme.lower() != "bearer":
            return False
        # Header bytes arrive latin-1-decoded; re-encoding as latin-1
        # recovers the exact bytes the client sent (UTF-8 for a
        # non-ASCII token), which compare against the token's UTF-8.
        supplied = value.strip().encode("latin-1", "replace")
        return secrets.compare_digest(
            supplied, self.server.token.encode("utf-8", "surrogatepass")
        )

    def _check_csrf(self, form: dict, session: dict) -> bool:
        supplied = (form.get("csrf") or [""])[0]
        return _digest_eq(supplied, session["csrf"])

    # -- entry points ----------------------------------------------------
    def do_GET(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def _dispatch(self):
        try:
            self._route()
        except BrokenPipeError:
            pass
        except Exception as exc:
            if _is_busy(exc):
                try:
                    self._error_json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        "database busy; please retry",
                    )
                except Exception:
                    pass
                return
            # never leak internals or crash the server
            import traceback

            traceback.print_exc()
            try:
                self._error_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR, "internal error"
                )
            except Exception:
                pass

    def _route(self):
        if not self._host_allowed():
            self._error_json(HTTPStatus.BAD_REQUEST, "host not allowed")
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        method = self.command
        is_api = path == "/api" or path.startswith("/api/")

        if path == "/login" and method == "GET":
            if self._session():
                self._redirect("/")
            else:
                self._login_page()
            return
        if path == "/login" and method == "POST":
            self._login_submit()
            return

        if is_api:
            ip = self.client_address[0]
            # While an IP is locked out, all auth from it is refused
            # with 429 -- including a correct Bearer token -- exactly
            # like the login form. See docs/SECURITY.md.
            if self.server.auth_throttled(ip):
                self._error_json(
                    HTTPStatus.TOO_MANY_REQUESTS, "too many failed attempts"
                )
                return
            if not self._bearer_ok():
                if self.headers.get("Authorization"):
                    self.server.record_auth_failure(ip)
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "unauthorized"},
                    (("WWW-Authenticate", "Bearer"),),
                )
                return
            self._api(method, path)
            return

        session = self._session()
        if session is None:
            self._redirect("/login")
            return
        self._page_route(method, path, session)

    # -- login / logout ---------------------------------------------------
    def _login_page(self, status=HTTPStatus.OK, error=None):
        message = f'<p class="error">{_esc(error)}</p>' if error else ""
        body = (
            f"{message}"
            '<form method="post" action="/login">'
            '<label>Access token '
            '<input type="password" name="token" autocomplete="current-password" '
            "required></label> "
            '<button type="submit">Log in</button></form>'
        )
        self._send_html(status, _page("Log in", body))

    def _login_submit(self):
        ip = self.client_address[0]
        if self.server.auth_throttled(ip):
            self._login_page(
                HTTPStatus.TOO_MANY_REQUESTS,
                "Too many failed attempts; try again later.",
            )
            return
        body = self._read_body()
        if body is None:
            return
        form = parse_qs(body.decode("utf-8", "replace"))
        supplied = (form.get("token") or [""])[0]
        if not _digest_eq(supplied, self.server.token):
            self.server.record_auth_failure(ip)
            self._login_page(HTTPStatus.UNAUTHORIZED, "Invalid token.")
            return
        self.server.clear_auth_failures(ip)
        session_id, _csrf = self.server.create_session()
        cookie = (
            f"{SESSION_COOKIE}={session_id}; HttpOnly; SameSite=Strict; "
            f"Path=/; Max-Age={SESSION_TTL_SECONDS}"
        )
        self._redirect("/", (("Set-Cookie", cookie),))

    def _logout(self, session):
        body = self._read_body()
        if body is None:
            return
        form = parse_qs(body.decode("utf-8", "replace"))
        if not self._check_csrf(form, session):
            self._error_page(HTTPStatus.FORBIDDEN, "invalid CSRF token")
            return
        self.server.destroy_session(session.get("id"))
        cookie = f"{SESSION_COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
        self._redirect("/login", (("Set-Cookie", cookie),))

    # -- HTML pages ---------------------------------------------------------
    def _page_route(self, method, path, session):
        csrf = session["csrf"]
        store_mod, services_mod, reports_mod = _siblings()

        if method == "POST" and path == "/logout":
            self._logout(session)
            return
        if method == "POST" and path.startswith("/tickets/") and path.endswith(
            "/status"
        ):
            self._ticket_status_form(path, session)
            return
        if method != "GET":
            self._error_page(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            return

        with _open_store(self.server.store_path) as store:
            if path == "/":
                data = _report(reports_mod, store, "dashboard", date.today().isoformat())
                body = _definition_list(_row_dict(data))
                self._send_html(HTTPStatus.OK, _page("Dashboard", body, csrf))
            elif path == "/tickets":
                rows = _list_entities(store, store_mod, "list_tickets")
                self._send_html(
                    HTTPStatus.OK,
                    _page("Tickets", _table(rows, "/tickets"), csrf),
                )
            elif path.startswith("/tickets/"):
                self._ticket_detail_page(path, store, services_mod, csrf)
            elif path == "/customers":
                rows = _list_entities(store, store_mod, "list_customers")
                self._send_html(
                    HTTPStatus.OK, _page("Customers", _table(rows), csrf)
                )
            elif path == "/parts":
                rows = _list_entities(store, store_mod, "list_parts")
                self._send_html(HTTPStatus.OK, _page("Parts", _table(rows), csrf))
            elif path == "/arrears":
                rows = _report(reports_mod, store, "arrears")
                self._send_html(
                    HTTPStatus.OK,
                    _page("Arrears", _table(rows, "/tickets"), csrf),
                )
            elif path == "/overdue":
                rows = _report(
                    reports_mod, store, "overdue", date.today().isoformat()
                )
                self._send_html(
                    HTTPStatus.OK,
                    _page("Overdue", _table(rows, "/tickets"), csrf),
                )
            else:
                self._error_page(HTTPStatus.NOT_FOUND, "not found")

    def _ticket_detail_page(self, path, store, services_mod, csrf):
        ticket_id = self._ticket_id(path)
        if ticket_id is None:
            self._error_page(HTTPStatus.NOT_FOUND, "ticket not found")
            return
        try:
            detail = services_mod.ticket_detail(store, ticket_id)
        except Exception as exc:
            if _is_busy(exc):
                self._error_page(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    "database busy; please retry")
            else:
                self._error_page(
                    HTTPStatus.NOT_FOUND, str(exc) or "ticket not found")
            return
        options = "".join(
            f'<option value="{_esc(s)}">{_esc(s)}</option>' for s in STATUSES
        )
        form = (
            f'<h2>Change status</h2><form method="post" '
            f'action="/tickets/{ticket_id}/status">'
            f'<input type="hidden" name="csrf" value="{_esc(csrf)}">'
            f'<select name="status">{options}</select> '
            '<button type="submit">Update</button></form>'
        )
        body = _definition_list(_row_dict(detail)) + form
        self._send_html(
            HTTPStatus.OK, _page(f"Ticket {ticket_id}", body, csrf)
        )

    def _ticket_status_form(self, path, session):
        ticket_id = self._ticket_id(path[: -len("/status")])
        if ticket_id is None:
            self._error_page(HTTPStatus.NOT_FOUND, "ticket not found")
            return
        body = self._read_body()
        if body is None:
            return
        form = parse_qs(body.decode("utf-8", "replace"))
        if not self._check_csrf(form, session):
            self._error_page(HTTPStatus.FORBIDDEN, "invalid CSRF token")
            return
        status = (form.get("status") or [""])[0]
        _store_mod, services_mod, _reports_mod = _siblings()
        try:
            with _open_store(self.server.store_path) as store:
                _change_status(services_mod, store, ticket_id, status)
        except Exception as exc:
            if _is_busy(exc):
                self._error_page(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    "database busy; please retry")
            else:
                self._error_page(
                    HTTPStatus.BAD_REQUEST,
                    str(exc) or "status change rejected")
            return
        self._redirect(f"/tickets/{ticket_id}")

    # -- JSON API -------------------------------------------------------------
    @staticmethod
    def _ticket_id(path: str) -> int | None:
        tail = path.rsplit("/", 1)[-1]
        if not tail.isdigit() or len(tail.lstrip("0") or "0") > 19:
            return None
        value = int(tail)
        return value if 0 < value <= 9_223_372_036_854_775_807 else None

    def _api(self, method, path):
        store_mod, services_mod, reports_mod = _siblings()
        if method == "GET" and path == "/api/dashboard":
            with _open_store(self.server.store_path) as store:
                self._send_json(
                    HTTPStatus.OK, _report(reports_mod, store, "dashboard", date.today().isoformat())
                )
        elif method == "GET" and path == "/api/tickets":
            with _open_store(self.server.store_path) as store:
                rows = _list_entities(store, store_mod, "list_tickets")
                self._send_json(HTTPStatus.OK, [_row_dict(r) for r in rows])
        elif method == "GET" and path.startswith("/api/tickets/"):
            ticket_id = self._ticket_id(path)
            if ticket_id is None:
                self._error_json(HTTPStatus.NOT_FOUND, "ticket not found")
                return
            try:
                with _open_store(self.server.store_path) as store:
                    detail = services_mod.ticket_detail(store, ticket_id)
            except Exception as exc:
                if _is_busy(exc):
                    self._error_json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        "database busy; please retry")
                else:
                    self._error_json(
                        HTTPStatus.NOT_FOUND,
                        str(exc) or "ticket not found")
                return
            self._send_json(HTTPStatus.OK, detail)
        elif (
            method == "POST"
            and path.startswith("/api/tickets/")
            and path.endswith("/status")
        ):
            ticket_id = self._ticket_id(path[: -len("/status")])
            if ticket_id is None:
                self._error_json(HTTPStatus.NOT_FOUND, "ticket not found")
                return
            body = self._read_body()
            if body is None:
                return
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
            except (ValueError, UnicodeDecodeError, RecursionError):
                self._error_json(HTTPStatus.BAD_REQUEST, "invalid JSON body")
                return
            status = payload.get("status") if isinstance(payload, dict) else None
            if not isinstance(status, str) or not status:
                self._error_json(
                    HTTPStatus.BAD_REQUEST, "body must be {\"status\": \"...\"}"
                )
                return
            try:
                with _open_store(self.server.store_path) as store:
                    _change_status(services_mod, store, ticket_id, status)
                    detail = services_mod.ticket_detail(store, ticket_id)
            except Exception as exc:
                if _is_busy(exc):
                    self._error_json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        "database busy; please retry")
                else:
                    self._error_json(
                        HTTPStatus.BAD_REQUEST,
                        str(exc) or "status change rejected",
                    )
                return
            self._send_json(HTTPStatus.OK, detail)
        else:
            self._error_json(HTTPStatus.NOT_FOUND, "not found")
