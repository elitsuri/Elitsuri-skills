"""DentalDesk Pro web interface.

A small, dependency-free (standard library only) server-rendered web UI
built on :mod:`http.server`.  Pages: dashboard (``/``), patients,
appointments, arrears and recalls, plus login/logout.  Booking an
appointment in the web UI never creates a charge; billing stays with
treatment-plan completion and manual charges in the CLI.

Security model
--------------
* Access token: read from the ``DENTALDESK_TOKEN`` environment variable
  at :func:`make_server` time, used exactly as set (surrounding
  whitespace is part of the token; it is never stripped).  When set,
  every page requires either an ``Authorization: Bearer <token>``
  header or a session cookie obtained via the ``/login`` form.  When
  binding a non-loopback address the token must be at least 16
  characters (24+ recommended); without a token only loopback binds
  are allowed.
* Sessions are random server-side records (``secrets.token_urlsafe``)
  with a 24-hour expiry; the cookie carries only the session id
  (``HttpOnly``, ``SameSite=Strict``) and logout revokes the session
  server-side.  Each session has its own CSRF token, required on every
  POST.  Bearer-authenticated POSTs also require a CSRF token, fetched
  from any form page (a server-level token is embedded for bearer and
  no-token loopback use).  The login form itself is protected by a
  pre-login cookie plus form token pair, both server-issued.
* Host header allow-list: loopback names, the bind host, any IP-literal
  Host (IPv4 or IPv6, including LAN addresses) when a token is
  configured, and hostnames listed in ``DENTALDESK_ALLOWED_HOSTS``
  (comma-separated).  Other hostnames are rejected (DNS rebinding).
* Security headers on every response, a 64 KiB request-body cap, strict
  Content-Length handling (duplicates rejected; error responses sent
  before the body is consumed close the connection), login throttling
  (10 failures / 5 minutes / IP and 50 / 5 minutes globally -> 429),
  a bounded database work queue, and HTML-escaping of all
  user-supplied data.  Patient/appointment lists show at most 200 rows
  with a note when truncated.
"""

from __future__ import annotations

import hmac
import html
import inspect
import ipaddress
import os
import queue
import re
import secrets
import threading
import time
import traceback
from datetime import date, datetime, time as dt_time, timedelta
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

from . import reports
from .domain import format_cents, parse_money_to_cents
from .errors import DentalDeskError
from .services import DentalService
from .store import Store

__all__ = ["make_server", "serve"]

MAX_BODY_BYTES = 64 * 1024
SESSION_COOKIE = "dentaldesk_session"
PRELOGIN_COOKIE = "dentaldesk_prelogin"
CSRF_FIELD = "csrf_token"
LOGIN_MAX_FAILURES = 10
LOGIN_GLOBAL_MAX_FAILURES = 50
LOGIN_WINDOW_SECONDS = 300
SESSION_TTL_SECONDS = 24 * 60 * 60
PRELOGIN_TTL_SECONDS = 60 * 60
MIN_TOKEN_LENGTH_NON_LOOPBACK = 16
DB_QUEUE_MAXSIZE = 64
DB_CALL_TIMEOUT_SECONDS = 30
LIST_PAGE_CAP = 200

_SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'"),
    ("Cache-Control", "no-store"),
)

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}

_CSS = """
:root{--bg:#f4f7f9;--card:#fff;--ink:#16303c;--muted:#5b7280;--accent:#0e7c86;
--accent-dark:#0a5f67;--line:#dbe6eb;--warn:#b3261e;--ok:#137333}
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;
background:var(--bg);color:var(--ink);line-height:1.45}
header{background:var(--accent-dark);color:#fff;padding:.9rem 1.25rem;
display:flex;flex-wrap:wrap;gap:1rem;align-items:center}
header .brand{font-weight:700;font-size:1.15rem;margin-right:auto}
nav{display:flex;gap:.9rem;flex-wrap:wrap;align-items:center}
nav a{color:#dff3f5;text-decoration:none;font-size:.95rem}
nav a:hover{text-decoration:underline}
nav form{margin:0}
nav button{background:none;border:1px solid #9fd3d9;color:#fff;border-radius:6px;
padding:.25rem .7rem;cursor:pointer}
main{max-width:1020px;margin:0 auto;padding:1.25rem}
h1{font-size:1.45rem;margin:.2rem 0 1rem}
h2{font-size:1.1rem;margin:1.4rem 0 .6rem}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:.9rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;
padding:1rem;box-shadow:0 1px 2px rgba(22,48,60,.05)}
.card .num{font-size:1.7rem;font-weight:700;color:var(--accent-dark)}
.card .label{color:var(--muted);font-size:.88rem}
table{width:100%;border-collapse:collapse;background:var(--card);
border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{text-align:left;padding:.55rem .75rem;border-bottom:1px solid var(--line);
font-size:.94rem;vertical-align:top}
th{background:#eaf3f5;color:var(--accent-dark)}
tr:last-child td{border-bottom:none}
form.panel{background:var(--card);border:1px solid var(--line);border-radius:10px;
padding:1rem;display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));
gap:.8rem;align-items:end}
label{display:block;font-size:.86rem;color:var(--muted);margin-bottom:.25rem}
input,select,textarea{width:100%;padding:.5rem .6rem;border:1px solid var(--line);
border-radius:6px;font:inherit;background:#fff;color:var(--ink)}
button.primary{background:var(--accent);color:#fff;border:none;border-radius:6px;
padding:.55rem 1.1rem;font:inherit;cursor:pointer}
button.primary:hover{background:var(--accent-dark)}
.banner{border-radius:8px;padding:.7rem 1rem;margin-bottom:1rem}
.banner.ok{background:#e6f4ea;color:var(--ok);border:1px solid #a8dab5}
.banner.err{background:#fdecea;color:var(--warn);border:1px solid #f2b8b5}
.empty{color:var(--muted);background:var(--card);border:1px dashed var(--line);
border-radius:10px;padding:1rem}
.login{max-width:380px;margin:8vh auto;background:var(--card);
border:1px solid var(--line);border-radius:12px;padding:1.6rem}
.login h1{margin-top:0}
.login form{display:grid;gap:.8rem}
footer{color:var(--muted);font-size:.82rem;text-align:center;padding:1.2rem}
""".strip()


# --------------------------------------------------------------------------
# Small helpers: escaping, row normalisation, contract-tolerant service calls
# --------------------------------------------------------------------------

def _esc(value) -> str:
    """HTML-escape any value for text or attribute context."""
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def _get(row, *names, default=""):
    """Fetch the first present field from a dict- or object-style row."""
    for name in names:
        if isinstance(row, dict):
            if name in row and row[name] is not None:
                return row[name]
        elif hasattr(row, name):
            value = getattr(row, name)
            if value is not None and not callable(value):
                return value
    return default


def _rows(value) -> list:
    """Normalise a service/report result into a list of rows."""
    if value is None:
        return []
    if isinstance(value, dict):
        for key in ("items", "rows", "data", "results", "patients",
                    "dentists", "appointments", "arrears", "recalls"):
            if isinstance(value.get(key), (list, tuple)):
                return list(value[key])
        return [value] if value else []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _coerce_id(value):
    text = str(value).strip()
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    return text


def _call(func, candidates: dict, canonical=()):
    """Call ``func`` passing only the keyword arguments it accepts.

    ``candidates`` maps many possible parameter names (synonyms) to values;
    the callee's signature decides which spelling is used.  This keeps the
    web layer working against the documented service contract without
    hard-coding one spelling of every parameter.
    """
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        params = {}
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        # Open-ended callee: pass only the canonical spelling of each field.
        kwargs = {k: candidates[k] for k in canonical if k in candidates}
        return func(**kwargs)
    kwargs = {k: v for k, v in candidates.items() if k in params}
    missing = [
        name for name, p in params.items()
        if p.default is inspect.Parameter.empty
        and p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                       inspect.Parameter.POSITIONAL_OR_KEYWORD,
                       inspect.Parameter.KEYWORD_ONLY)
        and name not in kwargs
    ]
    if missing:
        raise DentalDeskError(
            "Missing required field(s): " + ", ".join(sorted(missing)))
    return func(**kwargs)


def _money(cents) -> str:
    try:
        text = format_cents(int(cents))
    except (TypeError, ValueError):
        return _esc(cents)
    if text.startswith(("$", "-$")):
        return text
    if text.startswith("-"):
        return "-$" + text[1:]
    return "$" + text


def _cents_of(row, *names):
    """Return an integer cent amount from a row/value, or None."""
    if isinstance(row, (int,)):
        return row
    if isinstance(row, dict) or hasattr(row, "__dict__"):
        value = _get(row, *names, default=None)
    else:
        value = None
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _is_loopback_host(host: str) -> bool:
    text = str(host).strip().strip("[]").lower()
    if text in _LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False


def _normalise_host_header(raw: str) -> str:
    """Strip the port (and IPv6 brackets) from a Host header value."""
    text = raw.strip()
    if text.startswith("["):
        end = text.find("]")
        if end != -1:
            return text[1:end].lower()
        return text.lower()
    if text.count(":") == 1:
        text = text.split(":", 1)[0]
    return text.lower()


# --------------------------------------------------------------------------
# Server construction
# --------------------------------------------------------------------------


class _DbWorker:
    """Owns the Store on one dedicated thread.

    SQLite connections are thread-bound by default and the store does not
    opt out of that, while ``ThreadingHTTPServer`` handles each request on
    its own thread.  Funnelling every service/report call through this
    single worker thread keeps the connection on its creating thread,
    serializes access, and preserves ``:memory:`` databases.

    The queue is bounded; a call that times out marks its job cancelled
    so the worker skips it instead of executing it later, after the
    caller has already been told it failed.
    """

    def __init__(self, db_path):
        self._queue = queue.Queue(maxsize=DB_QUEUE_MAXSIZE)
        self._ready = threading.Event()
        self._init_error = None
        self._thread = threading.Thread(
            target=self._run, args=(db_path,), daemon=True,
            name="dentaldesk-db")
        self._thread.start()
        self._ready.wait(timeout=30)
        if self._init_error is not None:
            raise self._init_error

    def _run(self, db_path):
        try:
            store = Store(db_path)
            service = DentalService(store)
        except BaseException as exc:  # surfaced to make_server's caller
            self._init_error = exc
            self._ready.set()
            return
        self._ready.set()
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                func, done, box = item
                if box.get("cancelled"):
                    done.set()
                    continue
                try:
                    box["result"] = func(service, store)
                except BaseException as exc:
                    box["error"] = exc
                finally:
                    done.set()
        finally:
            close = getattr(store, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

    def call(self, func, timeout=DB_CALL_TIMEOUT_SECONDS):
        """Run ``func(service, store)`` on the DB thread; return its result.

        Raises RuntimeError when the bounded queue is full or the call
        times out (in which case the queued job is cancelled and will
        not execute later).
        """
        done = threading.Event()
        box = {}
        try:
            self._queue.put((func, done, box), timeout=timeout)
        except queue.Full:
            raise RuntimeError("database queue is full") from None
        if not done.wait(timeout=timeout):
            box["cancelled"] = True
            raise RuntimeError("database operation timed out")
        if "error" in box:
            raise box["error"]
        return box.get("result")

    def stop(self):
        if self._thread.is_alive():
            try:
                self._queue.put(None, timeout=10)
            except queue.Full:
                return
            self._thread.join(timeout=10)


class _DentalDeskServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_close(self):  # noqa: D102 - stop the DB worker too
        worker = getattr(self, "db_worker", None)
        if worker is not None:
            self.db_worker = None
            try:
                worker.stop()
            except Exception:
                pass
        super().server_close()


def make_server(db_path, host: str = "127.0.0.1", port: int = 8765):
    """Create (but do not start) the DentalDesk Pro HTTP server.

    The access token is read from ``DENTALDESK_TOKEN`` at call time and
    used exactly as set (never stripped; an empty value means no
    token).  With no token configured, only loopback binds are
    allowed; with a token, non-loopback binds require a token of at
    least 16 characters.  ``DENTALDESK_ALLOWED_HOSTS`` may list extra
    Host-header hostnames, comma-separated.
    """
    token = os.environ.get("DENTALDESK_TOKEN")
    if token == "":
        token = None
    if not isinstance(port, int) or isinstance(port, bool) \
            or not 0 <= port <= 65535:
        raise ValueError(
            f"invalid port: {port!r} (expected 0-65535)")
    if token is None and not _is_loopback_host(host):
        raise ValueError(
            "Refusing to bind DentalDesk Pro to a non-loopback address "
            f"({host!r}) without DENTALDESK_TOKEN set.")
    if token is not None and not _is_loopback_host(host) \
            and len(token) < MIN_TOKEN_LENGTH_NON_LOOPBACK:
        raise ValueError(
            "Refusing to bind DentalDesk Pro to a non-loopback address "
            f"({host!r}) with a DENTALDESK_TOKEN shorter than "
            f"{MIN_TOKEN_LENGTH_NON_LOOPBACK} characters; use a long "
            "random token (24+ characters recommended).")

    worker = _DbWorker(db_path)
    try:
        server = _DentalDeskServer((host, port), _Handler)
    except Exception:
        worker.stop()
        raise

    server.db_worker = worker
    server.db_path = db_path
    server.bind_host = str(host)
    server.token = token
    # Random server-side sessions: id -> {csrf, expires}.  Logout and
    # expiry revoke them; the cookie holds only the random id.
    server.sessions = {}
    server.sessions_lock = threading.Lock()
    # Pre-login CSRF pairs: cookie id -> {csrf, expires}.
    server.prelogin = {}
    # CSRF token embedded for bearer-authenticated and no-token
    # loopback requests, which have no session of their own.  Bearer
    # POSTs must still present it (fetch it from any form page).
    server.bearer_csrf_token = secrets.token_urlsafe(32)
    server.allowed_hosts = {
        _normalise_host_header(entry)
        for entry in os.environ.get(
            "DENTALDESK_ALLOWED_HOSTS", "").split(",")
        if entry.strip()
    }
    server.login_failures = {}  # ip -> [monotonic timestamps]
    server.login_global_failures = []  # [monotonic timestamps]
    server.login_lock = threading.Lock()
    return server


def serve(db_path, host: str = "127.0.0.1", port: int = 8765) -> None:
    """Serve DentalDesk Pro until interrupted (blocking)."""
    server = make_server(db_path, host=host, port=port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


# --------------------------------------------------------------------------
# Request handler
# --------------------------------------------------------------------------

class _Handler(BaseHTTPRequestHandler):
    server_version = "DentalDeskPro/1.0"
    protocol_version = "HTTP/1.1"
    timeout = 10  # seconds; bounds slow/stalled request reads

    # -- plumbing ---------------------------------------------------------

    def log_message(self, format, *args):  # keep test/server output clean
        pass

    def _send(self, status, body=b"", content_type="text/html; charset=utf-8",
              extra_headers=()):
        if isinstance(body, str):
            body = body.encode("utf-8")
        # HTTP desync guard: if we answer before consuming the request
        # body, the leftover bytes could be parsed as the next request
        # on a keep-alive connection.  Close instead.
        close = bool(getattr(self, "_body_pending", False))
        if close:
            self.close_connection = True
        self.send_response(status)
        sent = set()
        for name, value in _SECURITY_HEADERS:
            self.send_header(name, value)
            sent.add(name.lower())
        for name, value in extra_headers:
            if name.lower() in sent and name.lower() != "set-cookie":
                continue  # security headers appear exactly once
            self.send_header(name, value)
            sent.add(name.lower())
        if close and "connection" not in sent:
            self.send_header("Connection", "close")
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def _redirect(self, location, extra_headers=()):
        self._send(303, b"", extra_headers=(("Location", location),)
                   + tuple(extra_headers))

    def _page(self, status, title, body_html, *, nav=True):
        self._page_with_headers(status, title, body_html, nav=nav)

    def _page_with_headers(self, status, title, body_html, *, nav=True,
                           extra_headers=()):
        nav_html = ""
        if nav:
            nav_html = (
                "<nav>"
                '<a href="/">Dashboard</a>'
                '<a href="/patients">Patients</a>'
                '<a href="/appointments">Appointments</a>'
                '<a href="/arrears">Arrears</a>'
                '<a href="/recalls">Recalls</a>'
                '<form method="post" action="/logout">'
                f'<input type="hidden" name="{CSRF_FIELD}" '
                f'value="{_esc(self._csrf_token())}">'
                "<button type=\"submit\">Log out</button></form>"
                "</nav>"
            )
        document = (
            "<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{_esc(title)} - DentalDesk Pro</title>"
            f"<style>{_CSS}</style></head><body>"
            f'<header><span class="brand">DentalDesk Pro</span>{nav_html}</header>'
            f"<main>{body_html}</main>"
            "<footer>DentalDesk Pro - practice management</footer>"
            "</body></html>"
        )
        self._send(status, document, extra_headers=extra_headers)

    def _error_page(self, status, message, *, nav=True):
        body = (
            f"<h1>{status}</h1>"
            f'<div class="banner err">{_esc(message)}</div>'
            '<p><a href="/">Back to dashboard</a></p>'
        )
        self._page(status, f"Error {status}", body, nav=nav)

    # -- request guards ---------------------------------------------------

    def _host_ok(self) -> bool:
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or not hosts[0].strip():
            return False
        host = _normalise_host_header(hosts[0])
        if host in _LOOPBACK_HOSTS:
            return True
        if host == str(self.server.bind_host).strip().strip("[]").lower():
            return True
        if host in self.server.allowed_hosts:
            return True
        # Any IP-literal Host (including a LAN address such as
        # 192.168.1.20) is allowed when token auth is configured: an
        # IP literal cannot be a DNS-rebinding name.  Other hostnames
        # are rejected unless explicitly allow-listed above.
        if self.server.token is not None:
            try:
                ipaddress.ip_address(host)
                return True
            except ValueError:
                return False
        return False

    def _cookie_value(self, name):
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return None
        jar = cookies.SimpleCookie()
        try:
            jar.load(raw_cookie)
        except cookies.CookieError:
            return None
        morsel = jar.get(name)
        return morsel.value if morsel is not None else None

    def _prune_sessions_locked(self):
        now = time.monotonic()
        expired = [sid for sid, record in self.server.sessions.items()
                   if record["expires"] <= now]
        for sid in expired:
            del self.server.sessions[sid]
        expired = [pid for pid, record in self.server.prelogin.items()
                   if record["expires"] <= now]
        for pid in expired:
            del self.server.prelogin[pid]

    def _auth_kind(self):
        """Return "session", "bearer", "open" (no token configured) or
        None.  The result (and session id) is cached per request."""
        cached = getattr(self, "_auth_kind_cached", False)
        if cached is not False:
            return cached
        token = self.server.token
        kind = None
        self._session_id = None
        if token is None:
            kind = "open"
        else:
            auth = self.headers.get("Authorization", "")
            if auth.startswith("Bearer "):
                presented = auth[len("Bearer "):]
                if presented and hmac.compare_digest(
                        presented.encode("utf-8"),
                        token.encode("utf-8")):
                    kind = "bearer"
            if kind is None:
                session_id = self._cookie_value(SESSION_COOKIE)
                if session_id:
                    with self.server.sessions_lock:
                        self._prune_sessions_locked()
                        if session_id in self.server.sessions:
                            kind = "session"
                            self._session_id = session_id
        self._auth_kind_cached = kind
        return kind

    def _authenticated(self) -> bool:
        return self._auth_kind() is not None

    def _csrf_token(self) -> str:
        """CSRF token to embed in forms for this request: the
        per-session token for cookie sessions, else the server-level
        token used by bearer / no-token loopback requests."""
        if self._auth_kind() == "session" and self._session_id:
            with self.server.sessions_lock:
                record = self.server.sessions.get(self._session_id)
                if record is not None:
                    return record["csrf"]
        return self.server.bearer_csrf_token

    def _read_form(self):
        """Read and parse a urlencoded POST body, enforcing the size cap.

        Returns a dict of first-values, or None after sending an error
        (in which case the connection is closed; see ``_send``).
        Duplicate or non-numeric Content-Length headers are rejected.
        """
        if self.headers.get("Transfer-Encoding"):
            self._error_page(400, "Chunked request bodies are not supported.")
            return None
        lengths = self.headers.get_all("Content-Length") or []
        if not lengths:
            self._error_page(400, "Missing Content-Length header.")
            return None
        if len(lengths) > 1:
            self._error_page(400, "Duplicate Content-Length header.")
            return None
        raw_length = lengths[0].strip()
        if not re.fullmatch(r"[0-9]+", raw_length):
            self._error_page(400, "Invalid Content-Length header.")
            return None
        length = int(raw_length)
        if length > MAX_BODY_BYTES:
            self._error_page(413, "Request body too large (64 KB limit).")
            return None
        content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip()
        if content_type and content_type != "application/x-www-form-urlencoded":
            self._error_page(400, "Expected a form submission.")
            return None
        try:
            raw = self.rfile.read(length) if length else b""
        except (OSError, TimeoutError):
            self._error_page(400, "Could not read the request body.")
            return None
        if len(raw) == length:
            self._body_pending = False
        if len(raw) < length:
            self._error_page(400, "Request body was truncated.")
            return None
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            self._error_page(400, "Request body is not valid UTF-8.")
            return None
        form = {}
        for key, value in parse_qsl(text, keep_blank_values=True):
            form.setdefault(key, value)
        return form

    def _csrf_ok(self, form) -> bool:
        presented = form.get(CSRF_FIELD) or form.get("_csrf") or ""
        return bool(presented) and hmac.compare_digest(
            presented.encode("utf-8"),
            self._csrf_token().encode("utf-8"))

    # -- dispatch ---------------------------------------------------------

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_OPTIONS(self):
        self._dispatch("OPTIONS")

    def _dispatch(self, method):
        # Until the body is read, any response must close the
        # connection (see _send).  A declared body counts as pending
        # even when its length header is malformed.
        self._body_pending = bool(
            self.headers.get("Transfer-Encoding")
            or (self.headers.get_all("Content-Length") or []))
        self._auth_kind_cached = False
        self._session_id = None
        try:
            if not self._host_ok():
                self._error_page(400, "Unrecognized Host header.", nav=False)
                return
            split = urlsplit(self.path)
            path = split.path or "/"
            if len(path) > 1 and path.endswith("/"):
                path = path.rstrip("/") or "/"
            query = dict(parse_qsl(split.query, keep_blank_values=True))

            if method == "GET" and path == "/login":
                self._login_page()
                return
            if method == "POST" and path == "/login":
                self._login_submit()
                return

            if not self._authenticated():
                if method in ("GET", "HEAD"):
                    self._redirect("/login")
                else:
                    self._error_page(401, "Authentication required.", nav=False)
                return

            if method in ("GET", "HEAD"):
                self._handle_get(path, query)
                return
            if method == "POST":
                form = self._read_form()
                if form is None:
                    return
                if not self._csrf_ok(form):
                    self._error_page(403, "Invalid or missing CSRF token.")
                    return
                self._handle_post(path, form)
                return
            self._error_page(405, "Method not allowed.")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            traceback.print_exc()
            try:
                self._error_page(500, "Internal server error.", nav=False)
            except Exception:
                pass

    # -- login / logout ---------------------------------------------------

    def _login_page(self, status=200, error=None):
        if self.server.token is None or self._authenticated():
            self._redirect("/")
            return
        # Issue a fresh pre-login CSRF pair: a random cookie id whose
        # matching form token is held server-side.
        prelogin_id = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        with self.server.sessions_lock:
            self._prune_sessions_locked()
            self.server.prelogin[prelogin_id] = {
                "csrf": csrf,
                "expires": time.monotonic() + PRELOGIN_TTL_SECONDS,
            }
        error_html = (f'<div class="banner err">{_esc(error)}</div>'
                      if error else "")
        body = (
            '<div class="login"><h1>DentalDesk Pro</h1>'
            f"{error_html}"
            '<form method="post" action="/login">'
            f'<input type="hidden" name="{CSRF_FIELD}" '
            f'value="{_esc(csrf)}">'
            '<div><label for="token">Access token</label>'
            '<input id="token" name="token" type="password" '
            'autocomplete="current-password" required autofocus></div>'
            '<button class="primary" type="submit">Log in</button>'
            "</form></div>"
        )
        cookie = (
            f"{PRELOGIN_COOKIE}={prelogin_id}; "
            "HttpOnly; SameSite=Strict; Path=/; "
            f"Max-Age={PRELOGIN_TTL_SECONDS}")
        self._page_with_headers(status, "Log in", body, nav=False,
                                extra_headers=(("Set-Cookie", cookie),))

    def _prune_login_failures_locked(self):
        now = time.monotonic()
        for ip in list(self.server.login_failures):
            attempts = [t for t in self.server.login_failures[ip]
                        if now - t < LOGIN_WINDOW_SECONDS]
            if attempts:
                self.server.login_failures[ip] = attempts
            else:
                del self.server.login_failures[ip]
        self.server.login_global_failures = [
            t for t in self.server.login_global_failures
            if now - t < LOGIN_WINDOW_SECONDS]

    def _login_throttled(self, ip) -> bool:
        with self.server.login_lock:
            self._prune_login_failures_locked()
            if len(self.server.login_global_failures) \
                    >= LOGIN_GLOBAL_MAX_FAILURES:
                return True
            return len(self.server.login_failures.get(ip, [])) \
                >= LOGIN_MAX_FAILURES

    def _record_login_failure(self, ip):
        now = time.monotonic()
        with self.server.login_lock:
            self._prune_login_failures_locked()
            self.server.login_failures.setdefault(ip, []).append(now)
            self.server.login_global_failures.append(now)

    def _prelogin_csrf_ok(self, form) -> bool:
        prelogin_id = self._cookie_value(PRELOGIN_COOKIE)
        presented = form.get(CSRF_FIELD) or ""
        if not prelogin_id or not presented:
            return False
        with self.server.sessions_lock:
            self._prune_sessions_locked()
            record = self.server.prelogin.get(prelogin_id)
            if record is None:
                return False
            return hmac.compare_digest(
                presented.encode("utf-8"),
                record["csrf"].encode("utf-8"))

    def _login_submit(self):
        if self.server.token is None:
            self._redirect("/")
            return
        ip = self.client_address[0] if self.client_address else "unknown"
        if self._login_throttled(ip):
            self._login_page(
                429, "Too many failed login attempts. Try again later.")
            return
        form = self._read_form()
        if form is None:
            return
        if not self._prelogin_csrf_ok(form):
            self._error_page(
                403, "Invalid or missing CSRF token. Reload the "
                     "login page and try again.", nav=False)
            return
        presented = form.get("token", "")
        if presented and hmac.compare_digest(
                presented.encode("utf-8"),
                self.server.token.encode("utf-8")):
            with self.server.login_lock:
                self.server.login_failures.pop(ip, None)
            session_id = secrets.token_urlsafe(32)
            with self.server.sessions_lock:
                self._prune_sessions_locked()
                prelogin_id = self._cookie_value(PRELOGIN_COOKIE)
                if prelogin_id:
                    self.server.prelogin.pop(prelogin_id, None)
                self.server.sessions[session_id] = {
                    "csrf": secrets.token_urlsafe(32),
                    "expires": time.monotonic() + SESSION_TTL_SECONDS,
                }
            cookie = (
                f"{SESSION_COOKIE}={session_id}; "
                "HttpOnly; SameSite=Strict; Path=/; "
                f"Max-Age={SESSION_TTL_SECONDS}")
            clear_prelogin = (
                f"{PRELOGIN_COOKIE}=; HttpOnly; SameSite=Strict; "
                "Path=/; Max-Age=0")
            self._redirect("/", extra_headers=(
                ("Set-Cookie", cookie),
                ("Set-Cookie", clear_prelogin)))
            return
        self._record_login_failure(ip)
        self._login_page(401, "Invalid access token.")

    # -- data access (all on the DB worker thread; see _DbWorker) ---------

    def _db(self, func):
        return self.server.db_worker.call(func)

    def _patients(self):
        return _rows(self._db(lambda service, store: service.list_patients()))

    def _dentists(self):
        return _rows(self._db(lambda service, store: service.list_dentists()))

    def _appointments(self):
        def work(service, store):
            try:
                return service.list_appointments()
            except TypeError:
                return service.list_appointments(None)
        return _rows(self._db(work))

    def _dashboard(self, today):
        def work(service, store):
            try:
                return reports.dashboard(store, today)
            except (TypeError, ValueError, DentalDeskError):
                return reports.dashboard(store, today.isoformat())
        result = self._db(work)
        return result if isinstance(result, dict) else {}

    def _arrears(self):
        return _rows(self._db(lambda service, store: reports.arrears(store)))

    def _recalls(self, today):
        def work(service, store):
            try:
                return reports.recalls_due(store, today)
            except (TypeError, ValueError, DentalDeskError):
                return reports.recalls_due(store, today.isoformat())
        return _rows(self._db(work))

    def _balance_cents(self, patient_id):
        try:
            result = self._db(
                lambda service, store: service.patient_balance(patient_id))
        except Exception:
            return None
        return _cents_of(result, "balance_cents", "amount_cents", "balance",
                         "amount", "owed_cents")

    # -- rendering helpers --------------------------------------------------

    def _csrf_input(self):
        return (f'<input type="hidden" name="{CSRF_FIELD}" '
                f'value="{_esc(self._csrf_token())}">')

    @staticmethod
    def _ok_banner(query):
        if query.get("ok") == "1":
            return '<div class="banner ok">Saved successfully.</div>'
        return ""

    @staticmethod
    def _cell(row, *names, money=False):
        value = _get(row, *names, default="")
        if money:
            cents = _cents_of(row, *names)
            return _esc(_money(cents)) if cents is not None else _esc(value)
        if isinstance(value, bool):
            return "Yes" if value else "No"
        return _esc(value)

    def _generic_table(self, rows, preferred=(), empty="Nothing to show yet."):
        rows = _rows(rows)
        if not rows:
            return f'<div class="empty">{_esc(empty)}</div>'
        columns = []
        for name in preferred:
            if any(_get(r, name, default=None) is not None for r in rows):
                columns.append(name)
        for row in rows:
            keys = row.keys() if isinstance(row, dict) else vars(row).keys() \
                if hasattr(row, "__dict__") else []
            for key in keys:
                if key not in columns and not str(key).startswith("_"):
                    columns.append(key)
        columns = columns[:9]
        if not columns:
            return f'<div class="empty">{_esc(empty)}</div>'
        head = "".join(
            f"<th>{_esc(str(c).replace('_', ' ').title())}</th>"
            for c in columns)
        body_rows = []
        for row in rows:
            cells = []
            for column in columns:
                if str(column).endswith("_cents"):
                    cells.append(f"<td>{self._cell(row, column, money=True)}</td>")
                else:
                    cells.append(f"<td>{self._cell(row, column)}</td>")
            body_rows.append("<tr>" + "".join(cells) + "</tr>")
        return (f"<table><thead><tr>{head}</tr></thead>"
                f"<tbody>{''.join(body_rows)}</tbody></table>")

    @staticmethod
    def _name_map(rows):
        mapping = {}
        for row in rows:
            rid = _get(row, "id", "patient_id", "dentist_id", default=None)
            if rid is not None:
                mapping[str(rid)] = str(_get(
                    row, "name", "full_name", "patient_name", "dentist_name",
                    default=rid))
        return mapping

    def _options(self, rows, placeholder):
        parts = [f'<option value="">{_esc(placeholder)}</option>']
        for row in rows[:LIST_PAGE_CAP]:
            rid = _get(row, "id", "patient_id", "dentist_id", default="")
            name = _get(row, "name", "full_name", default=rid)
            parts.append(
                f'<option value="{_esc(rid)}">{_esc(name)} (#{_esc(rid)})</option>')
        return "".join(parts)

    def _payment_form(self, patients):
        today = date.today().isoformat()
        return (
            "<h2>Record a payment</h2>"
            '<form class="panel" method="post" action="/payments">'
            f"{self._csrf_input()}"
            '<div><label for="pay-patient">Patient</label>'
            f'<select id="pay-patient" name="patient_id" required>'
            f'{self._options(patients, "Select a patient")}</select></div>'
            '<div><label for="pay-amount">Amount</label>'
            '<input id="pay-amount" name="amount" inputmode="decimal" '
            'placeholder="120.00" required></div>'
            '<div><label for="pay-date">Date</label>'
            f'<input id="pay-date" name="date" type="date" value="{today}" '
            "required></div>"
            '<div><label for="pay-method">Method</label>'
            '<select id="pay-method" name="method">'
            '<option value="card">Card</option>'
            '<option value="cash">Cash</option>'
            '<option value="bank_transfer">Bank transfer</option>'
            '<option value="check">Check</option>'
            '<option value="insurance">Insurance</option>'
            "</select></div>"
            '<div><button class="primary" type="submit">Record payment'
            "</button></div></form>"
        )

    # -- GET pages ----------------------------------------------------------

    def _handle_get(self, path, query):
        try:
            if path == "/":
                self._dashboard_page(query)
            elif path == "/patients":
                self._patients_page(query)
            elif path == "/appointments":
                self._appointments_page(query)
            elif path == "/arrears":
                self._arrears_page(query)
            elif path == "/recalls":
                self._recalls_page(query)
            else:
                self._error_page(404, "Page not found.")
        except DentalDeskError as exc:
            self._error_page(400, str(exc) or "Invalid request.")

    def _dashboard_page(self, query):
        today = date.today()
        data = self._dashboard(today)
        patients = self._patients()
        dentists = self._dentists()
        appointments = self._appointments()
        arrears_rows = self._arrears()
        recalls = self._recalls(today)

        def metric(*names, fallback=0):
            for name in names:
                if isinstance(data.get(name), (int, float)):
                    return data[name]
            counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}
            money = data.get("money") if isinstance(data.get("money"), dict) else {}
            for name in names:
                for source in (counts, money):
                    if isinstance(source.get(name), (int, float)):
                        return source[name]
            return fallback

        today_str = today.isoformat()
        todays = [a for a in appointments
                  if str(_get(a, "starts_at", "start", "date",
                              "appointment_date", default=""))[:10] == today_str]
        arrears_cents = metric(
            "arrears_cents", "arrears_total_cents",
            fallback=sum(_cents_of(r, "balance_cents", "amount_cents") or 0
                         for r in arrears_rows))
        low_supplies = data.get("low_supplies", data.get("low_stock", 0))
        if isinstance(low_supplies, (list, tuple)):
            low_count = len(low_supplies)
            low_html = self._generic_table(
                list(low_supplies),
                preferred=("name", "quantity", "stock_qty", "reorder_level"),
                empty="No supplies are running low.")
        else:
            low_count = low_supplies if isinstance(low_supplies, int) else 0
            low_html = (f'<div class="empty">{_esc(low_count)} supply item(s) '
                        "at or below reorder level.</div>")

        cards = [
            ("Patients", metric("patients", "patient_count",
                                fallback=len(patients))),
            ("Dentists", metric("dentists", "dentist_count",
                                fallback=len(dentists))),
            ("Appointments today", metric("appointments_today",
                                          fallback=len(todays))),
            ("Upcoming appointments", metric("scheduled_upcoming",
                                             "upcoming_appointments",
                                             fallback=len(appointments))),
            ("Arrears total", _money(arrears_cents)),
            ("Patients in arrears", metric("arrears_patients",
                                           fallback=len(arrears_rows))),
            ("Recalls due", metric("recalls_due", fallback=len(recalls))),
            ("Recalls overdue", metric("recalls_overdue", fallback=0)),
            ("Low supplies", low_count),
            ("Open treatment plans", metric("open_plans", fallback=0)),
            ("Open lab orders", metric("lab_open", fallback=0)),
        ]
        cards_html = "".join(
            f'<div class="card"><div class="num">{_esc(value)}</div>'
            f'<div class="label">{_esc(label)}</div></div>'
            for label, value in cards)

        patient_names = self._name_map(patients)
        dentist_names = self._name_map(dentists)
        today_rows = []
        for appt in todays:
            row = dict(appt) if isinstance(appt, dict) else {}
            row.setdefault("patient", patient_names.get(
                str(_get(appt, "patient_id", default="")), ""))
            row.setdefault("dentist", dentist_names.get(
                str(_get(appt, "dentist_id", default="")), ""))
            today_rows.append(row)

        body = (
            f"<h1>Dashboard</h1>{self._ok_banner(query)}"
            f'<div class="cards">{cards_html}</div>'
            "<h2>Today's appointments</h2>"
            + self._generic_table(
                today_rows[:LIST_PAGE_CAP],
                preferred=("start_at", "end_at", "patient", "dentist",
                           "reason", "status"),
                empty="No appointments scheduled for today.")
            + "<h2>Low supplies</h2>" + low_html
            + "<h2>Recalls due</h2>"
            + self._generic_table(
                recalls[:10],
                preferred=("patient_name", "recall_type", "due_date",
                           "days_until", "overdue"),
                empty="No recalls are due.")
        )
        self._page(200, "Dashboard", body)

    @staticmethod
    def _cap_note(total, noun):
        if total > LIST_PAGE_CAP:
            return (f'<div class="banner">Showing the first '
                    f"{LIST_PAGE_CAP} of {total} {noun}. Use the CLI "
                    "for the full list.</div>")
        return ""

    def _patients_page(self, query):
        patients = self._patients()
        rows_html = []
        for patient in patients[:LIST_PAGE_CAP]:
            pid = _get(patient, "id", "patient_id", default="")
            balance = self._balance_cents(_coerce_id(pid)) if pid != "" else None
            rows_html.append(
                "<tr>"
                f"<td>{_esc(pid)}</td>"
                f"<td>{self._cell(patient, 'name', 'full_name')}</td>"
                f"<td>{self._cell(patient, 'phone')}</td>"
                f"<td>{self._cell(patient, 'email')}</td>"
                f"<td>{self._cell(patient, 'dob', 'date_of_birth', 'birth_date')}</td>"
                f"<td>{_esc(_money(balance)) if balance is not None else ''}</td>"
                "</tr>")
        table = (
            "<table><thead><tr><th>ID</th><th>Name</th><th>Phone</th>"
            "<th>Email</th><th>Date of birth</th><th>Balance</th></tr></thead>"
            f"<tbody>{''.join(rows_html)}</tbody></table>"
            if rows_html else
            '<div class="empty">No patients yet. Add the first one below.</div>')
        body = (
            f"<h1>Patients</h1>{self._ok_banner(query)}"
            f"{self._cap_note(len(patients), 'patients')}{table}"
            "<h2>Add a patient</h2>"
            '<form class="panel" method="post" action="/patients">'
            f"{self._csrf_input()}"
            '<div><label for="p-name">Full name</label>'
            '<input id="p-name" name="name" maxlength="200" required></div>'
            '<div><label for="p-phone">Phone</label>'
            '<input id="p-phone" name="phone" maxlength="50"></div>'
            '<div><label for="p-email">Email</label>'
            '<input id="p-email" name="email" type="email" maxlength="200"></div>'
            '<div><label for="p-dob">Date of birth</label>'
            '<input id="p-dob" name="dob" type="date"></div>'
            '<div><label for="p-notes">Notes</label>'
            '<input id="p-notes" name="notes" maxlength="500"></div>'
            '<div><button class="primary" type="submit">Add patient</button></div>'
            "</form>"
            + self._payment_form(patients)
        )
        self._page(200, "Patients", body)

    def _appointments_page(self, query):
        patients = self._patients()
        dentists = self._dentists()
        appointments = self._appointments()
        patient_names = self._name_map(patients)
        dentist_names = self._name_map(dentists)
        rows = []
        for appt in appointments[:LIST_PAGE_CAP]:
            row = dict(appt) if isinstance(appt, dict) else {
                "id": _get(appt, "id"), "patient_id": _get(appt, "patient_id"),
                "dentist_id": _get(appt, "dentist_id"),
                "starts_at": _get(appt, "starts_at", "start", "date"),
                "treatment": _get(appt, "treatment", "procedure"),
                "status": _get(appt, "status"),
            }
            row["patient"] = patient_names.get(
                str(_get(appt, "patient_id", default="")),
                str(_get(appt, "patient_name", default="")))
            row["dentist"] = dentist_names.get(
                str(_get(appt, "dentist_id", default="")),
                str(_get(appt, "dentist_name", default="")))
            rows.append(row)
        today = date.today().isoformat()
        hint = ""
        if not dentists:
            hint = ('<div class="banner err">No dentists exist yet. Add one '
                    "via the command line (or seed demo data) before booking."
                    "</div>")
        if not patients:
            hint += ('<div class="banner err">No patients exist yet. '
                     '<a href="/patients">Add a patient</a> first.</div>')
        body = (
            f"<h1>Appointments</h1>{self._ok_banner(query)}{hint}"
            f"{self._cap_note(len(appointments), 'appointments')}"
            + self._generic_table(
                rows,
                preferred=("id", "start_at", "end_at", "patient",
                           "dentist", "reason", "status"),
                empty="No appointments booked yet.")
            + "<h2>Book an appointment</h2>"
            '<form class="panel" method="post" action="/appointments">'
            f"{self._csrf_input()}"
            '<div><label for="a-patient">Patient</label>'
            f'<select id="a-patient" name="patient_id" required>'
            f'{self._options(patients, "Select a patient")}</select></div>'
            '<div><label for="a-dentist">Dentist</label>'
            f'<select id="a-dentist" name="dentist_id" required>'
            f'{self._options(dentists, "Select a dentist")}</select></div>'
            '<div><label for="a-date">Date</label>'
            f'<input id="a-date" name="date" type="date" value="{today}" '
            "required></div>"
            '<div><label for="a-time">Start time</label>'
            '<input id="a-time" name="start_time" type="time" value="09:00" '
            "required></div>"
            '<div><label for="a-duration">Duration (minutes)</label>'
            '<input id="a-duration" name="duration_minutes" type="number" '
            'min="5" max="480" step="5" value="30" required></div>'
            '<div><label for="a-treatment">Treatment</label>'
            '<input id="a-treatment" name="treatment" maxlength="200" '
            'placeholder="Checkup and clean"></div>'
            '<div><button class="primary" type="submit">Book appointment'
            "</button></div></form>"
            "<p>Booking does not create a charge. Billing happens when "
            "a treatment-plan item is completed, or via a manual charge "
            "in the CLI.</p>"
        )
        self._page(200, "Appointments", body)

    def _arrears_page(self, query):
        rows = self._arrears()
        patients = self._patients()
        total = sum(_cents_of(r, "balance_cents", "amount_cents") or 0
                    for r in rows)
        body = (
            f"<h1>Arrears</h1>{self._ok_banner(query)}"
            f'<div class="cards"><div class="card">'
            f'<div class="num">{_esc(_money(total))}</div>'
            '<div class="label">Total outstanding</div></div>'
            f'<div class="card"><div class="num">{len(rows)}</div>'
            '<div class="label">Patients in arrears</div></div></div>'
            "<h2>Outstanding balances</h2>"
            + self._generic_table(
                rows,
                preferred=("patient_id", "name", "patient_name",
                           "charged_cents", "paid_cents", "balance_cents",
                           "oldest_charge_date"),
                empty="No patient is in arrears. All balances are settled.")
            + self._payment_form(patients)
        )
        self._page(200, "Arrears", body)

    def _recalls_page(self, query):
        rows = self._recalls(date.today())
        body = (
            f"<h1>Recalls due</h1>{self._ok_banner(query)}"
            + self._generic_table(
                rows,
                preferred=("patient_name", "patient_id", "recall_type",
                           "due_date", "days_until", "overdue", "recall_id"),
                empty="No recalls are due in the next 30 days.")
        )
        self._page(200, "Recalls", body)

    # -- POST actions -------------------------------------------------------

    @staticmethod
    def _field(form, *names, required=False, max_len=500):
        value = ""
        for name in names:
            if form.get(name):
                value = form[name].strip()
                break
        if required and not value:
            raise DentalDeskError(f"Field '{names[0]}' is required.")
        if len(value) > max_len:
            raise DentalDeskError(f"Field '{names[0]}' is too long.")
        return value

    @staticmethod
    def _parse_date_field(value, field):
        try:
            return date.fromisoformat(value)
        except (TypeError, ValueError):
            raise DentalDeskError(
                f"Field '{field}' must be a date (YYYY-MM-DD).") from None

    @staticmethod
    def _parse_money_field(value, field, *, required=False):
        if not value:
            if required:
                raise DentalDeskError(f"Field '{field}' is required.")
            return 0
        try:
            return parse_money_to_cents(value)
        except Exception:
            raise DentalDeskError(
                f"Field '{field}' must be a valid amount.") from None

    def _handle_post(self, path, form):
        try:
            if path == "/patients":
                self._create_patient(form)
                self._redirect("/patients?ok=1")
            elif path == "/appointments":
                self._create_appointment(form)
                self._redirect("/appointments?ok=1")
            elif path == "/payments":
                self._create_payment(form)
                self._redirect("/arrears?ok=1")
            elif path == "/logout":
                if self._auth_kind() == "session" and self._session_id:
                    with self.server.sessions_lock:
                        self.server.sessions.pop(self._session_id, None)
                cookie = (f"{SESSION_COOKIE}=; HttpOnly; SameSite=Strict; "
                          "Path=/; Max-Age=0")
                self._redirect("/login",
                               extra_headers=(("Set-Cookie", cookie),))
            else:
                self._error_page(404, "Page not found.")
        except DentalDeskError as exc:
            self._error_page(400, str(exc) or "Invalid request.")
        except (ValueError, TypeError) as exc:
            self._error_page(400, str(exc) or "Invalid request.")

    def _create_patient(self, form):
        name = self._field(form, "name", "full_name", required=True, max_len=200)
        phone = self._field(form, "phone", max_len=50)
        email = self._field(form, "email", max_len=200)
        dob = self._field(form, "dob", "date_of_birth", "birth_date", max_len=20)
        if dob:
            self._parse_date_field(dob, "dob")
        notes = self._field(form, "notes", "note")
        address = self._field(form, "address")
        insurance = self._field(form, "insurance", "insurance_provider",
                                max_len=200)
        candidates = {
            "name": name, "full_name": name,
            "phone": phone, "email": email,
            "dob": dob, "date_of_birth": dob, "birth_date": dob,
            "notes": notes, "note": notes,
            "address": address,
            "insurance": insurance, "insurance_provider": insurance,
            "patient_name": name, "mobile": phone, "telephone": phone,
        }
        # Drop empty optional values so service defaults apply, but keep the
        # required name even though it is never empty here.
        candidates = {k: v for k, v in candidates.items() if v != ""}
        candidates["name"] = name
        candidates["full_name"] = name
        self._db(lambda service, store: _call(
            service.add_patient, candidates,
            canonical=("name", "phone", "email", "dob", "notes")))

    def _create_appointment(self, form):
        patient_raw = self._field(form, "patient_id", required=True, max_len=50)
        dentist_raw = self._field(form, "dentist_id", required=True, max_len=50)
        date_text = self._field(form, "date", "appointment_date",
                                required=True, max_len=20)
        day = self._parse_date_field(date_text, "date")
        time_text = self._field(form, "start_time", "time", max_len=20) or "09:00"
        try:
            start_clock = dt_time.fromisoformat(time_text)
        except ValueError:
            raise DentalDeskError(
                "Field 'start_time' must be a time (HH:MM).") from None
        duration_text = self._field(form, "duration_minutes", "duration",
                                    max_len=10) or "30"
        try:
            duration = int(duration_text)
        except ValueError:
            raise DentalDeskError(
                "Field 'duration_minutes' must be a whole number.") from None
        if duration < 5 or duration > 480:
            raise DentalDeskError(
                "Field 'duration_minutes' must be between 5 and 480.")
        treatment = self._field(form, "treatment", "procedure", "service",
                                "reason", max_len=200)
        # No fee field: web booking never creates a charge (see the
        # note on the appointments page).  A stray fee field in the
        # submission is ignored.
        notes = self._field(form, "notes", "note")

        starts = datetime.combine(day, start_clock)
        ends = starts + timedelta(minutes=duration)
        starts_text = starts.strftime("%Y-%m-%dT%H:%M")
        ends_text = ends.strftime("%Y-%m-%dT%H:%M")
        candidates = {
            "patient_id": _coerce_id(patient_raw),
            "dentist_id": _coerce_id(dentist_raw),
            "date": day.isoformat(),
            "appointment_date": day.isoformat(),
            "day": day.isoformat(),
            "start_time": start_clock.strftime("%H:%M"),
            "time": start_clock.strftime("%H:%M"),
            "starts_at": starts_text,
            "start": starts_text,
            "start_at": starts_text,
            "ends_at": ends_text,
            "end": ends_text,
            "end_at": ends_text,
            "end_time": ends.strftime("%H:%M"),
            "duration_minutes": duration,
            "duration": duration,
            "treatment": treatment,
            "procedure": treatment,
            "service": treatment,
            "reason": treatment,
            "type": treatment,
            "appointment_type": treatment,
            "notes": notes,
            "note": notes,
            "starts": starts_text, "ends": ends_text,
            "scheduled_at": starts_text,
            "appointment_start": starts_text, "appointment_end": ends_text,
        }
        def work(service, store):
            _call(service.book_appointment, candidates,
                  canonical=("patient_id", "dentist_id", "date",
                             "start_time", "duration_minutes",
                             "treatment", "notes"))
        self._db(work)

    def _create_payment(self, form):
        patient_raw = self._field(form, "patient_id", required=True, max_len=50)
        amount_cents = self._parse_money_field(
            self._field(form, "amount", "payment", max_len=50), "amount",
            required=True)
        if amount_cents <= 0:
            raise DentalDeskError("Payment amount must be greater than zero.")
        date_text = self._field(form, "date", "payment_date", "paid_date",
                                max_len=20) or date.today().isoformat()
        paid_day = self._parse_date_field(date_text, "date")
        method = self._field(form, "method", "payment_method",
                             max_len=50) or "card"
        notes = self._field(form, "notes", "note")
        candidates = {
            "patient_id": _coerce_id(patient_raw),
            "amount_cents": amount_cents,
            "amount": amount_cents,
            "date": paid_day.isoformat(),
            "payment_date": paid_day.isoformat(),
            "paid_date": paid_day.isoformat(),
            "paid_on": paid_day.isoformat(),
            "method": method,
            "payment_method": method,
            "notes": notes,
            "note": notes,
            "paid_at": paid_day.isoformat(),
            "payment_amount_cents": amount_cents,
        }
        self._db(lambda service, store: _call(
            service.record_payment, candidates,
            canonical=("patient_id", "amount_cents", "date", "method",
                       "notes")))
