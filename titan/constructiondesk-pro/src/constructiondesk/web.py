"""ConstructionDesk Pro web interface.

A small, dependency-free (standard library only) server-rendered web UI
built on :mod:`http.server`.  Pages: dashboard (``/``), projects,
project detail, clients and subcontractors, plus login/logout.  Forms
cover clients, projects, tasks and progress, subcontractors, expenses,
change orders, invoices, payments, safety checks, daily logs and
project status.  All documentation and UI text is English only.

Security model
--------------
* Access token: prefer the ``CONSTRUCTIONDESK_TOKEN`` environment
  variable -- a ``--token`` command-line argument is visible in the
  process list and shell history.  An explicit ``token`` argument
  (the CLI's ``--token``) still wins when given, then the environment
  variable, used exactly as set (surrounding whitespace is part of
  the token; it is never stripped).  When neither is set a random
  token is generated and printed once at startup so the operator can
  log in.  Every page requires either an ``Authorization: Bearer
  <token>`` header or a session cookie obtained via the ``/login``
  form.  When binding a non-loopback address a supplied token must be
  at least 24 characters with at least 8 distinct characters
  (repeated-character tokens are refused); on loopback a weak token
  still works but prints a startup warning.  The token never appears
  in URLs, links, pages or request logs.  Failed bearer attempts are
  throttled per IP and globally, exactly like failed logins.
* Sessions are random server-side records (``secrets.token_urlsafe``)
  with a 24-hour expiry; the cookie carries only the session id
  (``HttpOnly``, ``SameSite=Strict``) and logout revokes the session
  server-side.  Session and pre-login tables are capped (oldest
  evicted), so repeated ``GET /login`` health checks cannot grow
  server memory without bound.  Set
  ``CONSTRUCTIONDESK_COOKIE_SECURE=1`` when serving behind a TLS
  reverse proxy so cookies also carry ``Secure``.  Each session has
  its own CSRF token, required on every POST.  Bearer-authenticated
  POSTs also require a CSRF token, fetched from any form page (a
  server-level token is embedded for bearer requests).  The login
  form itself is protected by a pre-login cookie plus form token
  pair, both server-issued.  Money-moving forms (payments, invoices,
  expenses, change orders) carry a one-time idempotency key: a
  duplicate submission is a no-op redirect, never a second record.
* Host header allow-list: ``localhost``, ``127.0.0.1``, ``[::1]``, any
  IP-literal Host (IPv4 or IPv6, including LAN addresses), and
  hostnames listed in ``CONSTRUCTIONDESK_ALLOWED_HOSTS``
  (comma-separated).  Other hostnames are rejected (DNS rebinding).
* Security headers on every response (including 501/unknown-method
  errors; the ``Server`` header carries no version), a 64 KiB
  request-body cap, strict Content-Length handling (duplicates and
  absurd digit counts rejected; error responses sent before the body
  is consumed close the connection), login and bearer throttling
  (10 failures / 5 minutes / IP and 50 / 5 minutes globally -> 429),
  a bounded database work queue (a job that times out before starting
  is cancelled and never runs; one that times out while running
  reports an unknown outcome instead of inviting a blind retry), a
  cap on concurrent connections, an overall per-connection request
  deadline against slow-trickle clients, HTTP/1.1 with
  Content-Length on every response, and HTML-escaping of all
  user-supplied data, including flash messages carried in query
  parameters.  Lists show at most 200 rows with a note when
  truncated, and a failed list/report shows an error banner instead
  of silently rendering zeros.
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
import sys
import threading
import time
import traceback
from datetime import date
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, quote, urlsplit

from . import reports
from .domain import format_cents, parse_money_to_cents
from .errors import ConstructionDeskError, NotFoundError
from .services import ConstructionService
from .store import Store

__all__ = ["make_server", "serve"]

MAX_BODY_BYTES = 64 * 1024
SESSION_COOKIE = "constructiondesk_session"
PRELOGIN_COOKIE = "constructiondesk_prelogin"
CSRF_FIELD = "csrf_token"
LOGIN_MAX_FAILURES = 10
LOGIN_GLOBAL_MAX_FAILURES = 50
LOGIN_WINDOW_SECONDS = 300
SESSION_TTL_SECONDS = 24 * 60 * 60
PRELOGIN_TTL_SECONDS = 60 * 60
MIN_TOKEN_LENGTH_NON_LOOPBACK = 24
MIN_TOKEN_DISTINCT_CHARS = 8
DB_QUEUE_MAXSIZE = 64
DB_CALL_TIMEOUT_SECONDS = 30
DB_TIMEOUT_GRACE_SECONDS = 2
LIST_PAGE_CAP = 200
MAX_PRELOGIN_RECORDS = 512
MAX_SESSION_RECORDS = 512
MAX_CONNECTIONS = 64
REQUEST_DEADLINE_SECONDS = 30
IDEMPOTENCY_FIELD = "idempotency_key"
IDEMPOTENCY_TTL_SECONDS = 60 * 60
MAX_IDEMPOTENCY_RECORDS = 1024

PROJECT_STATUSES = ("planned", "active", "on_hold", "completed", "cancelled")
CHANGE_ORDER_STATUSES = ("draft", "submitted", "approved", "rejected")
SAFETY_RESULTS = ("pass", "fail", "na")

_SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Content-Security-Policy",
     "default-src 'self'; style-src 'unsafe-inline'; "
     "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
    ("Cache-Control", "no-store"),
)

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}

_CSS = """
:root{--bg:#f3f5f7;--card:#fff;--ink:#1d2a33;--muted:#5d6f7a;--accent:#b45f06;
--accent-dark:#8a4a04;--line:#dde4e8;--warn:#b3261e;--ok:#137333}
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;
background:var(--bg);color:var(--ink);line-height:1.45}
header{background:#24313a;color:#fff;padding:.9rem 1.25rem;
display:flex;flex-wrap:wrap;gap:1rem;align-items:center}
header .brand{font-weight:700;font-size:1.15rem;margin-right:auto}
nav{display:flex;gap:.9rem;flex-wrap:wrap;align-items:center}
nav a{color:#f3d9bd;text-decoration:none;font-size:.95rem}
nav a:hover{text-decoration:underline}
nav form{margin:0}
nav button{background:none;border:1px solid #8fa3ae;color:#fff;border-radius:6px;
padding:.25rem .7rem;cursor:pointer}
main{max-width:1080px;margin:0 auto;padding:1.25rem}
h1{font-size:1.45rem;margin:.2rem 0 1rem}
h2{font-size:1.1rem;margin:1.4rem 0 .6rem}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:.9rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;
padding:1rem;box-shadow:0 1px 2px rgba(29,42,51,.05)}
.card .num{font-size:1.55rem;font-weight:700;color:var(--accent-dark)}
.card .label{color:var(--muted);font-size:.88rem}
table{width:100%;border-collapse:collapse;background:var(--card);
border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{text-align:left;padding:.55rem .75rem;border-bottom:1px solid var(--line);
font-size:.94rem;vertical-align:top}
th{background:#eef1f3;color:#24313a}
tr:last-child td{border-bottom:none}
form.panel{background:var(--card);border:1px solid var(--line);border-radius:10px;
padding:1rem;display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));
gap:.8rem;align-items:end;margin-bottom:1rem}
label{display:block;font-size:.86rem;color:var(--muted);margin-bottom:.25rem}
input,select,textarea{width:100%;padding:.5rem .6rem;border:1px solid var(--line);
border-radius:6px;font:inherit;background:#fff;color:var(--ink)}
input[type=checkbox]{width:auto}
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
        for key in ("items", "rows", "data", "results", "categories",
                    "arrears", "shortages", "projects_at_risk"):
            if isinstance(value.get(key), (list, tuple)):
                return list(value[key])
        return [value] if value else []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _extract_id(result):
    """Id from a created-record dict/object, or a bare int id."""
    if isinstance(result, bool):
        return None
    if isinstance(result, int):
        return result
    value = _get(result, "id", default=None)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value.isdigit() and len(value) <= 18:
        return int(value)
    return None


def _call(func, fields):
    """Call ``func`` passing only the keyword arguments it accepts.

    ``fields`` is a list of ``(value, (name, synonym, ...))`` groups.
    For each group the first name the callee actually accepts is used,
    so synonyms never collide (e.g. a safety check's ``result`` is not
    also passed as ``status`` when both parameters exist).  Fields
    whose value is ``None`` are dropped so service defaults apply.
    """
    fields = [(value, names) for value, names in fields
              if value is not None and names]
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        params = {}
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return func(**{names[0]: value for value, names in fields})
    kwargs = {}
    for value, names in fields:
        for name in names:
            if name in params:
                kwargs[name] = value
                break
    missing = [
        name for name, p in params.items()
        if p.default is inspect.Parameter.empty
        and p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                       inspect.Parameter.POSITIONAL_OR_KEYWORD,
                       inspect.Parameter.KEYWORD_ONLY)
        and name not in kwargs
    ]
    if missing:
        raise ConstructionDeskError(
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
    if isinstance(row, int) and not isinstance(row, bool):
        return row
    if isinstance(row, dict) or hasattr(row, "__dict__"):
        value = _get(row, *names, default=None)
    else:
        value = None
    if value is None or value == "":
        return None
    if isinstance(value, str) and len(value.strip().lstrip("-")) > 18:
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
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


def _humanize(name) -> str:
    text = str(name).replace("_cents", "").replace("_", " ").strip()
    return text[:1].upper() + text[1:] if text else str(name)


# --------------------------------------------------------------------------
# Server construction
# --------------------------------------------------------------------------

class _DbJob:
    """One queued unit of database work with an explicit lifecycle.

    ``queued`` -> ``running`` -> ``done``, or ``queued`` ->
    ``cancelled`` when the caller times out before the worker picks
    the job up.  The state transitions are lock-guarded so a timeout
    and the worker can never both claim the job: a cancelled job is
    guaranteed never to execute, and a running job is never reported
    as safely retryable.
    """

    __slots__ = ("func", "done", "box", "state", "lock")

    def __init__(self, func):
        self.func = func
        self.done = threading.Event()
        self.box = {}
        self.state = "queued"
        self.lock = threading.Lock()


class _DbWorker:
    """Owns the Store on one dedicated thread.

    SQLite connections are thread-bound by default and the store does
    not opt out of that, while ``ThreadingHTTPServer`` handles each
    request on its own thread.  Funnelling every service/report call
    through this single worker thread keeps the connection on its
    creating thread, serializes access, and preserves ``:memory:``
    databases.  The queue is bounded.  A call that times out while
    still queued is cancelled and will never execute later, after the
    caller has already been told it failed; a call that times out
    while running waits a short grace period and then reports an
    unknown outcome, so the caller checks state instead of blindly
    retrying a money-moving POST.
    """

    def __init__(self, db_path):
        self._queue = queue.Queue(maxsize=DB_QUEUE_MAXSIZE)
        self._ready = threading.Event()
        self._init_error = None
        self._thread = threading.Thread(
            target=self._run, args=(db_path,), daemon=True,
            name="constructiondesk-db")
        self._thread.start()
        if not self._ready.wait(timeout=30):
            raise RuntimeError("database worker did not start")
        if self._init_error is not None:
            raise self._init_error

    def _run(self, db_path):
        try:
            store = Store(db_path)
            service = ConstructionService(store)
        except BaseException as exc:  # surfaced to make_server's caller
            self._init_error = exc
            self._ready.set()
            return
        self._ready.set()
        try:
            while True:
                job = self._queue.get()
                if job is None:
                    break
                with job.lock:
                    if job.state == "cancelled":
                        job.done.set()
                        continue
                    job.state = "running"
                try:
                    job.box["result"] = job.func(service, store)
                except BaseException as exc:
                    job.box["error"] = exc
                finally:
                    with job.lock:
                        job.state = "done"
                    job.done.set()
        finally:
            close = getattr(store, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

    def call(self, func, timeout=DB_CALL_TIMEOUT_SECONDS):
        """Run ``func(service, store)`` on the DB thread.

        Raises RuntimeError when the bounded queue is full (the job
        never started; safe to retry), when the job times out while
        queued (cancelled; it will not run; safe to retry), or when
        it times out while running (outcome unknown; check before
        retrying).  The job's own exception propagates unchanged.
        """
        job = _DbJob(func)
        try:
            self._queue.put(job, timeout=timeout)
        except queue.Full:
            raise RuntimeError(
                "database queue is full; the operation was not "
                "started and is safe to retry") from None
        if not job.done.wait(timeout=timeout):
            with job.lock:
                state = job.state
                if state == "queued":
                    job.state = "cancelled"
            if state == "queued":
                raise RuntimeError(
                    "database operation timed out before it started; "
                    "it was cancelled and will not run, so it is "
                    "safe to retry")
            # Already running: it may still commit.  Wait briefly for
            # the real outcome, then say plainly that it is unknown.
            if not job.done.wait(timeout=DB_TIMEOUT_GRACE_SECONDS):
                raise RuntimeError(
                    "database operation timed out while running; its "
                    "outcome is unknown - check the current state "
                    "before retrying, and do not resubmit blindly")
        if "error" in job.box:
            raise job.box["error"]
        return job.box.get("result")

    def stop(self):
        if self._thread.is_alive():
            try:
                self._queue.put(None, timeout=10)
            except queue.Full:
                return
            self._thread.join(timeout=10)


class _ConstructionDeskServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, *args, **kwargs):
        # Bounded concurrency: ThreadingHTTPServer would otherwise
        # spawn a thread per connection without limit.
        self._connection_slots = threading.BoundedSemaphore(
            MAX_CONNECTIONS)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self._connection_slots.acquire(blocking=False):
            try:
                body = b"503 Service Unavailable: too many connections"
                lines = [
                    "HTTP/1.1 503 Service Unavailable",
                    "Server: ConstructionDeskPro",
                    "Content-Type: text/plain; charset=utf-8",
                    f"Content-Length: {len(body)}",
                    "Connection: close",
                ]
                lines += [f"{name}: {value}"
                          for name, value in _SECURITY_HEADERS]
                request.sendall(
                    ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
                    + body)
            except OSError:
                pass
            finally:
                try:
                    request.close()
                except OSError:
                    pass
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._connection_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_slots.release()

    def handle_error(self, request, client_address):
        # Slow-trickle deadlines and vanished clients are routine;
        # do not dump a traceback for them.
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError,
                            TimeoutError)):
            return
        super().handle_error(request, client_address)

    def server_close(self):  # noqa: D102 - stop the DB worker too
        worker = getattr(self, "db_worker", None)
        if worker is not None:
            self.db_worker = None
            try:
                worker.stop()
            except Exception:
                pass
        super().server_close()


def make_server(db_path, host: str = "127.0.0.1", port: int = 8765,
                token=None):
    """Create (but do not start) the ConstructionDesk Pro HTTP server.

    Token resolution: the explicit ``token`` argument, else
    ``CONSTRUCTIONDESK_TOKEN`` (used exactly as set, never stripped;
    an empty value means unset), else a generated random token that
    is printed once so the operator can log in.  Prefer the
    environment variable in real use: a ``--token`` argument is
    visible in the process list and shell history.  The resolved
    token is available as ``server.token``;
    ``server.generated_token`` says whether it was generated.
    ``CONSTRUCTIONDESK_ALLOWED_HOSTS`` may list extra Host-header
    hostnames, comma-separated, and ``CONSTRUCTIONDESK_COOKIE_SECURE=1``
    adds ``Secure`` to cookies (for TLS reverse-proxy deployments).
    """
    if not isinstance(port, int) or isinstance(port, bool) \
            or not 0 <= port <= 65535:
        raise ValueError(f"invalid port: {port!r} (expected 0-65535)")
    generated = False
    if token is not None:
        if not isinstance(token, str) or token == "":
            raise ValueError("access token must be a non-empty string")
    else:
        token = os.environ.get("CONSTRUCTIONDESK_TOKEN")
        if token == "":
            token = None
        if token is None:
            token = secrets.token_urlsafe(24)
            generated = True
    if not generated:
        distinct = len(set(token))
        weak = len(token) < MIN_TOKEN_LENGTH_NON_LOOPBACK \
            or distinct < MIN_TOKEN_DISTINCT_CHARS
        if not _is_loopback_host(host) and weak:
            raise ValueError(
                "Refusing to bind ConstructionDesk Pro to a "
                f"non-loopback address ({host!r}) with a weak access "
                f"token: use at least {MIN_TOKEN_LENGTH_NON_LOOPBACK} "
                f"characters with at least {MIN_TOKEN_DISTINCT_CHARS} "
                "distinct characters (a long random token, supplied "
                "via CONSTRUCTIONDESK_TOKEN rather than --token).")
        if _is_loopback_host(host) and (
                len(token) < 16 or distinct < MIN_TOKEN_DISTINCT_CHARS):
            print("ConstructionDesk Pro warning: the access token is "
                  "weak (short or low-variety). It works on loopback, "
                  "but use a long random token before exposing the "
                  "dashboard beyond this machine.", file=sys.stderr,
                  flush=True)

    worker = _DbWorker(db_path)
    try:
        server = _ConstructionDeskServer((host, port), _Handler)
    except Exception:
        worker.stop()
        raise

    server.db_worker = worker
    server.db_path = db_path
    server.bind_host = str(host)
    server.token = token
    server.generated_token = generated
    # Random server-side sessions: id -> {csrf, expires}.  Logout and
    # expiry revoke them; the cookie holds only the random id.
    server.sessions = {}
    server.sessions_lock = threading.Lock()
    # Pre-login CSRF pairs: cookie id -> {csrf, expires}.
    server.prelogin = {}
    # CSRF token embedded for bearer-authenticated requests, which
    # have no session of their own.  Bearer POSTs must present it
    # (fetch it from any form page).
    server.bearer_csrf_token = secrets.token_urlsafe(32)
    server.allowed_hosts = {
        _normalise_host_header(entry)
        for entry in os.environ.get(
            "CONSTRUCTIONDESK_ALLOWED_HOSTS", "").split(",")
        if entry.strip()
    }
    server.login_failures = {}  # ip -> [monotonic timestamps]
    server.login_global_failures = []  # [monotonic timestamps]
    # Bearer guessing gets its own throttle budget, same limits.
    server.bearer_failures = {}
    server.bearer_global_failures = []
    server.login_lock = threading.Lock()
    # One-time idempotency keys for money-moving forms:
    # key -> {"path", "state" (in_progress/done), "expires"}.
    server.idempotency = {}
    server.idempotency_lock = threading.Lock()
    server.cookie_secure = os.environ.get(
        "CONSTRUCTIONDESK_COOKIE_SECURE", "").strip().lower() in (
            "1", "true", "yes")
    if generated:
        print("ConstructionDesk Pro access token (generated, "
              f"shown once): {token}", flush=True)
    return server


def serve(db_path, host: str = "127.0.0.1", port: int = 8765,
          token=None) -> None:
    """Serve ConstructionDesk Pro until interrupted (blocking).

    ``token`` is the CLI's ``--token`` value; when omitted the
    ``CONSTRUCTIONDESK_TOKEN`` environment variable is used
    (preferred: argv is visible in the process list), and when that
    is unset too a random token is generated and printed.
    """
    server = make_server(db_path, host=host, port=port, token=token)
    actual_port = server.server_address[1]
    print(f"ConstructionDesk Pro listening on http://{host}:{actual_port}/ "
          "(log in with the access token)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


# --------------------------------------------------------------------------
# Request handler
# --------------------------------------------------------------------------

class _DeadlineReader:
    """Wrap the request stream with an overall read deadline.

    The socket timeout alone only bounds each individual recv, so a
    client trickling one byte just inside every timeout could hold a
    connection (and a thread) indefinitely.  Before each read the
    socket timeout is shrunk to the time left until the deadline,
    and an expired deadline raises TimeoutError.
    """

    def __init__(self, raw, connection, deadline):
        self._raw = raw
        self._connection = connection
        self._deadline = deadline

    def _arm(self):
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("request deadline exceeded")
        try:
            self._connection.settimeout(remaining)
        except OSError:
            pass

    def readline(self, size=-1):
        self._arm()
        return self._raw.readline(size)

    def read(self, size=-1):
        self._arm()
        return self._raw.read(size)

    def close(self):
        try:
            self._raw.close()
        except Exception:
            pass


class _Handler(BaseHTTPRequestHandler):
    server_version = "ConstructionDeskPro"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 10  # seconds; bounds slow/stalled request reads

    def version_string(self):
        # No version numbers in the Server header.
        return "ConstructionDeskPro"

    def handle(self):
        self._request_deadline = (
            time.monotonic() + REQUEST_DEADLINE_SECONDS)
        self.rfile = _DeadlineReader(
            self.rfile, self.connection, self._request_deadline)
        super().handle()

    def send_error(self, code, message=None, explain=None):
        # Unknown methods (501) and malformed request lines land here;
        # they get the same security headers as every other response
        # instead of BaseHTTPRequestHandler's bare error page.
        self.close_connection = True
        if getattr(self, "_response_started", False):
            return
        text = message or self.responses.get(code, ("Error",))[0]
        try:
            self._error_page(code, f"{code} {text}", nav=False)
        except Exception:
            pass

    # -- plumbing ---------------------------------------------------------

    def log_message(self, format, *args):  # never log (token safety)
        pass

    def _cookie_secure_attr(self):
        return "; Secure" if getattr(
            self.server, "cookie_secure", False) else ""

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
        self._response_started = True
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

    def _page(self, status, title, body_html, *, nav=True, extra_headers=()):
        nav_html = ""
        if nav:
            nav_html = (
                "<nav>"
                '<a href="/">Dashboard</a>'
                '<a href="/projects">Projects</a>'
                '<a href="/clients">Clients</a>'
                '<a href="/subcontractors">Subcontractors</a>'
                '<form method="post" action="/logout">'
                f'<input type="hidden" name="{CSRF_FIELD}" '
                f'value="{_esc(self._csrf_token())}">'
                "<button type=\"submit\">Log out</button></form>"
                "</nav>"
            )
        document = (
            "<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{_esc(title)} - ConstructionDesk Pro</title>"
            f"<style>{_CSS}</style></head><body>"
            '<header><span class="brand">ConstructionDesk Pro</span>'
            f"{nav_html}</header>"
            f"<main>{body_html}</main>"
            "<footer>ConstructionDesk Pro - contractor project management"
            "</footer></body></html>"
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
        if host in self.server.allowed_hosts:
            return True
        # Any IP-literal Host (including a LAN address such as
        # 192.168.1.20) is allowed: an IP literal cannot be a
        # DNS-rebinding name, and token auth is always required.
        # Other hostnames are rejected unless allow-listed above.
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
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
        for table in (self.server.sessions, self.server.prelogin):
            expired = [key for key, record in table.items()
                       if record["expires"] <= now]
            for key in expired:
                del table[key]

    @staticmethod
    def _cap_table_locked(table, maximum):
        """Evict oldest records (insertion order) beyond ``maximum``.

        This is what keeps repeated unauthenticated ``GET /login``
        health checks from growing server memory without bound.
        """
        while len(table) > maximum:
            table.pop(next(iter(table)))

    def _auth_kind(self):
        """Return "session", "bearer" or None (cached per request)."""
        cached = getattr(self, "_auth_kind_cached", False)
        if cached is not False:
            return cached
        token = self.server.token
        kind = None
        self._session_id = None
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            presented = auth[len("Bearer "):]
            ip = (self.client_address[0]
                  if self.client_address else "unknown")
            if presented and hmac.compare_digest(
                    presented.encode("utf-8"), token.encode("utf-8")):
                kind = "bearer"
                with self.server.login_lock:
                    self.server.bearer_failures.pop(ip, None)
            elif self._failures_throttled(
                    self.server.bearer_failures,
                    self.server.bearer_global_failures, ip):
                # Already over the limit: 429, and do not record
                # another failure (the window must be able to drain).
                self._bearer_throttled = True
            else:
                self._record_failure(
                    self.server.bearer_failures,
                    self.server.bearer_global_failures, ip)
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
        """CSRF token to embed in forms: the per-session token for
        cookie sessions, else the server-level bearer token."""
        if self._auth_kind() == "session" and self._session_id:
            with self.server.sessions_lock:
                record = self.server.sessions.get(self._session_id)
                if record is not None:
                    return record["csrf"]
        return self.server.bearer_csrf_token

    def _read_form(self):
        """Read and parse a urlencoded POST body, enforcing the cap.

        Returns a dict of first-values, or None after sending an error
        (the connection is then closed; see ``_send``).  Duplicate or
        non-numeric Content-Length headers are rejected.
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
        if not re.fullmatch(r"[0-9]+", raw_length) \
                or len(raw_length) > 10:
            # The digit-count bound keeps int() away from absurd
            # inputs (a 5000-digit length is a 400, never a 500).
            self._error_page(400, "Invalid Content-Length header.")
            return None
        length = int(raw_length)
        if length > MAX_BODY_BYTES:
            self._error_page(413, "Request body too large (64 KB limit).")
            return None
        content_type = (self.headers.get("Content-Type") or "") \
            .split(";")[0].strip()
        if content_type and content_type != "application/x-www-form-urlencoded":
            self._error_page(400, "Expected a form submission.")
            return None
        chunks = []
        remaining = length
        try:
            while remaining > 0:
                if time.monotonic() > getattr(
                        self, "_request_deadline", float("inf")):
                    raise TimeoutError("request deadline exceeded")
                chunk = self.rfile.read(min(8192, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            raw = b"".join(chunks)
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

    def do_TRACE(self):
        self._dispatch("TRACE")

    _GET_PATHS = ("/", "/projects", "/project", "/clients",
                  "/subcontractors", "/login")
    _POST_PATHS = ("/login", "/logout", "/clients", "/projects",
                   "/project/status", "/projects/status", "/tasks",
                   "/task/progress", "/tasks/progress",
                   "/subcontractors", "/expenses", "/change-orders",
                   "/change-order/status", "/change-orders/status",
                   "/invoices", "/payments", "/safety-checks",
                   "/safety-check/resolve", "/safety-checks/resolve",
                   "/daily-logs")

    def _dispatch(self, method):
        # Until the body is read, any response must close the
        # connection (see _send).  A declared body counts as pending
        # even when its length header is malformed.
        self._body_pending = bool(
            self.headers.get("Transfer-Encoding")
            or (self.headers.get_all("Content-Length") or []))
        self._auth_kind_cached = False
        self._session_id = None
        self._bearer_throttled = False
        self._data_errors = []
        try:
            if not self._host_ok():
                self._error_page(400, "Unrecognized Host header.", nav=False)
                return
            split = urlsplit(self.path)
            path = split.path or "/"
            if len(path) > 1 and path.endswith("/"):
                path = path.rstrip("/") or "/"
            query = {}
            for key, value in parse_qsl(split.query, keep_blank_values=True):
                query.setdefault(key, value)

            if method == "GET" and path == "/login":
                self._login_page()
                return
            if method == "POST" and path == "/login":
                self._login_submit()
                return

            if not self._authenticated():
                if getattr(self, "_bearer_throttled", False):
                    self._error_page(
                        429, "Too many failed authentication attempts. "
                             "Try again later.", nav=False)
                elif method in ("GET", "HEAD"):
                    self._redirect("/login")
                else:
                    self._error_page(401, "Authentication required.",
                                     nav=False)
                return

            if method in ("GET", "HEAD"):
                if path in self._POST_PATHS and path not in self._GET_PATHS:
                    self._error_page(405, "Method not allowed.")
                    return
                self._handle_get(path, query)
                return
            if method == "POST":
                if path in self._GET_PATHS and path not in self._POST_PATHS:
                    # Consume nothing: _send closes the connection
                    # because the body is still pending.
                    self._error_page(405, "Method not allowed.")
                    return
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
        if self._authenticated():
            self._redirect("/")
            return
        # Pre-login CSRF pair: a random cookie id whose matching form
        # token is held server-side.  A still-valid pair from the
        # request cookie is reused (health checks and extra tabs do
        # not mint new records); otherwise a fresh pair is issued
        # into a capped table whose oldest records are evicted, so
        # unauthenticated GET /login cannot grow memory without
        # bound.
        with self.server.sessions_lock:
            self._prune_sessions_locked()
            existing_id = self._cookie_value(PRELOGIN_COOKIE)
            record = (self.server.prelogin.get(existing_id)
                      if existing_id else None)
            if record is not None:
                prelogin_id, csrf = existing_id, record["csrf"]
            else:
                prelogin_id = secrets.token_urlsafe(32)
                csrf = secrets.token_urlsafe(32)
                self.server.prelogin[prelogin_id] = {
                    "csrf": csrf,
                    "expires": time.monotonic() + PRELOGIN_TTL_SECONDS,
                }
                self._cap_table_locked(
                    self.server.prelogin, MAX_PRELOGIN_RECORDS)
        error_html = (f'<div class="banner err">{_esc(error)}</div>'
                      if error else "")
        body = (
            '<div class="login"><h1>ConstructionDesk Pro</h1>'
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
            f"Max-Age={PRELOGIN_TTL_SECONDS}"
            f"{self._cookie_secure_attr()}")
        self._page(status, "Log in", body, nav=False,
                   extra_headers=(("Set-Cookie", cookie),))

    @staticmethod
    def _prune_failures_locked(per_ip, global_failures):
        now = time.monotonic()
        for ip in list(per_ip):
            attempts = [t for t in per_ip[ip]
                        if now - t < LOGIN_WINDOW_SECONDS]
            if attempts:
                per_ip[ip] = attempts
            else:
                del per_ip[ip]
        global_failures[:] = [
            t for t in global_failures
            if now - t < LOGIN_WINDOW_SECONDS]

    def _failures_throttled(self, per_ip, global_failures, ip) -> bool:
        with self.server.login_lock:
            self._prune_failures_locked(per_ip, global_failures)
            if len(global_failures) >= LOGIN_GLOBAL_MAX_FAILURES:
                return True
            return len(per_ip.get(ip, [])) >= LOGIN_MAX_FAILURES

    def _record_failure(self, per_ip, global_failures, ip):
        now = time.monotonic()
        with self.server.login_lock:
            self._prune_failures_locked(per_ip, global_failures)
            per_ip.setdefault(ip, []).append(now)
            global_failures.append(now)

    def _login_throttled(self, ip) -> bool:
        return self._failures_throttled(
            self.server.login_failures,
            self.server.login_global_failures, ip)

    def _record_login_failure(self, ip):
        self._record_failure(
            self.server.login_failures,
            self.server.login_global_failures, ip)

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
                self._cap_table_locked(
                    self.server.sessions, MAX_SESSION_RECORDS)
            cookie = (
                f"{SESSION_COOKIE}={session_id}; "
                "HttpOnly; SameSite=Strict; Path=/; "
                f"Max-Age={SESSION_TTL_SECONDS}"
                f"{self._cookie_secure_attr()}")
            clear_prelogin = (
                f"{PRELOGIN_COOKIE}=; HttpOnly; SameSite=Strict; "
                f"Path=/; Max-Age=0{self._cookie_secure_attr()}")
            self._redirect("/", extra_headers=(
                ("Set-Cookie", cookie),
                ("Set-Cookie", clear_prelogin)))
            return
        self._record_login_failure(ip)
        self._login_page(401, "Invalid access token.")

    def _logout(self):
        if self._auth_kind() == "session" and self._session_id:
            with self.server.sessions_lock:
                self.server.sessions.pop(self._session_id, None)
        cookie = (f"{SESSION_COOKIE}=; HttpOnly; SameSite=Strict; "
                  f"Path=/; Max-Age=0{self._cookie_secure_attr()}")
        self._redirect("/login", extra_headers=(("Set-Cookie", cookie),))

    # -- data access (all on the DB worker thread; see _DbWorker) ---------

    def _db(self, func):
        return self.server.db_worker.call(func)

    def _svc(self, method_name, fields):
        """Call a service method with contract-tolerant field groups."""
        def work(service, store):
            method = getattr(service, method_name, None)
            if method is None:
                raise ConstructionDeskError(
                    f"Operation {method_name} is not available.")
            return _call(method, fields)
        return self._db(work)

    def _list(self, method_name, project_id=None):
        """List rows via a service method, tolerating signature drift.

        Optional parameters keep their defaults, except ``project_id``
        which is passed when given and accepted.  A method that
        requires a project id returns [] when none is given (the
        dashboard cannot list those rows globally).
        """
        def work(service, store):
            method = getattr(service, method_name, None)
            if method is None:
                return []
            try:
                params = inspect.signature(method).parameters
            except (TypeError, ValueError):
                params = {}
            kwargs = {}
            if project_id is not None and "project_id" in params:
                kwargs["project_id"] = project_id
            for name, param in params.items():
                if param.default is inspect.Parameter.empty and \
                        param.kind in (
                            inspect.Parameter.POSITIONAL_ONLY,
                            inspect.Parameter.POSITIONAL_OR_KEYWORD,
                            inspect.Parameter.KEYWORD_ONLY) and \
                        name not in kwargs:
                    if name == "project_id" and project_id is not None:
                        kwargs[name] = project_id
                    else:
                        return []
            return method(**kwargs)
        try:
            return _rows(self._db(work))
        except Exception as exc:
            self._note_data_error(method_name, exc)
            return []

    def _report(self, name, *args):
        """Call a reports function; a failing report yields None so
        pages still render from service data."""
        def work(service, store):
            func = getattr(reports, name, None)
            if func is None:
                return None
            try:
                return func(store, *args)
            except (TypeError, ValueError, ConstructionDeskError):
                # Retry with ISO date strings if a date was passed.
                converted = tuple(
                    a.isoformat() if isinstance(a, date) else a
                    for a in args)
                if converted == args:
                    raise
                return func(store, *converted)
        try:
            return self._db(work)
        except Exception as exc:
            self._note_data_error(name, exc)
            return None

    def _note_data_error(self, what, exc):
        """Remember a failed list/report so the page can say so
        instead of silently rendering zeros/empty tables."""
        errors = getattr(self, "_data_errors", None)
        if errors is None:
            errors = self._data_errors = []
        message = f"{what}: {exc}" if str(exc) else what
        if message not in errors and len(errors) < 5:
            errors.append(message)

    def _data_error_banner(self):
        errors = getattr(self, "_data_errors", [])
        if not errors:
            return ""
        detail = "; ".join(errors)
        return ('<div class="banner err">Some data could not be '
                "loaded, so the figures below may be incomplete. "
                f"{_esc(detail)}</div>")

    def _project_balance(self, project_id):
        def work(service, store):
            method = getattr(service, "project_balance", None)
            if method is not None:
                return _call(method, [(project_id,
                                       ("project_id", "id"))])
            func = getattr(reports, "project_summary", None)
            if func is not None:
                return func(store, project_id)
            return {}
        try:
            result = self._db(work)
        except Exception as exc:
            self._note_data_error("project balance", exc)
            return {}
        return result if isinstance(result, dict) else {"balance": result}

    # -- rendering helpers --------------------------------------------------

    def _csrf_input(self):
        return (f'<input type="hidden" name="{CSRF_FIELD}" '
                f'value="{_esc(self._csrf_token())}">')

    @staticmethod
    def _flash(query):
        """Escaped flash banner from ?error= / ?msg= / ?ok= params."""
        error = (query.get("error") or "")[:300]
        if error:
            return f'<div class="banner err">{_esc(error)}</div>'
        msg = (query.get("msg") or "")[:300]
        if msg:
            return f'<div class="banner ok">{_esc(msg)}</div>'
        ok = (query.get("ok") or "")[:300]
        if ok == "1":
            return '<div class="banner ok">Saved successfully.</div>'
        if ok:
            return f'<div class="banner ok">{_esc(ok)}</div>'
        return ""

    @staticmethod
    def _cell(row, *names, money=False):
        value = _get(row, *names, default="")
        if money:
            cents = _cents_of(row, *names)
            return _esc(_money(cents)) if cents is not None else _esc(value)
        if isinstance(value, bool):
            return "Yes" if value else "No"
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(item) for item in value)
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
            keys = row.keys() if isinstance(row, dict) else \
                vars(row).keys() if hasattr(row, "__dict__") else []
            for key in keys:
                if key not in columns and not str(key).startswith("_") \
                        and key not in ("created_at",):
                    columns.append(key)
        columns = columns[:10]
        if not columns:
            return f'<div class="empty">{_esc(empty)}</div>'
        head = "".join(f"<th>{_esc(_humanize(c))}</th>" for c in columns)
        body_rows = []
        for row in rows[:LIST_PAGE_CAP]:
            cells = []
            for column in columns:
                if str(column).endswith("_cents"):
                    cells.append(
                        f"<td>{self._cell(row, column, money=True)}</td>")
                elif str(column).endswith("_milli"):
                    raw = _cents_of(row, column)
                    text = f"{raw / 1000:g}" if raw is not None \
                        else self._cell(row, column)
                    cells.append(f"<td>{_esc(text)}</td>")
                else:
                    cells.append(f"<td>{self._cell(row, column)}</td>")
            body_rows.append("<tr>" + "".join(cells) + "</tr>")
        note = self._cap_note(len(rows), "rows")
        return (f"{note}<table><thead><tr>{head}</tr></thead>"
                f"<tbody>{''.join(body_rows)}</tbody></table>")

    @staticmethod
    def _cap_note(total, noun):
        if total > LIST_PAGE_CAP:
            return (f'<div class="banner">Showing the first '
                    f"{LIST_PAGE_CAP} of {total} {noun}. Use the CLI "
                    "for the full list.</div>")
        return ""

    @staticmethod
    def _name_map(rows, *id_names):
        mapping = {}
        for row in rows:
            rid = _get(row, *(id_names or ("id",)), default=None)
            if rid is not None:
                mapping[str(rid)] = str(_get(
                    row, "name", "title", "full_name", default=rid))
        return mapping

    def _options(self, rows, placeholder, label_names=("name", "title")):
        parts = [f'<option value="">{_esc(placeholder)}</option>']
        for row in rows[:LIST_PAGE_CAP]:
            rid = _get(row, "id", default="")
            label = _get(row, *label_names, default=rid)
            parts.append(
                f'<option value="{_esc(rid)}">{_esc(label)} '
                f"(#{_esc(rid)})</option>")
        return "".join(parts)

    def _input(self, prefix, name, label, *, type="text", value="",
               required=False, placeholder="", maxlength=None,
               min_value=None, max_value=None, step=None):
        attrs = ""
        if required:
            attrs += " required"
        if placeholder:
            attrs += f' placeholder="{_esc(placeholder)}"'
        if maxlength:
            attrs += f' maxlength="{int(maxlength)}"'
        if min_value is not None:
            attrs += f' min="{_esc(min_value)}"'
        if max_value is not None:
            attrs += f' max="{_esc(max_value)}"'
        if step is not None:
            attrs += f' step="{_esc(step)}"'
        return (
            f'<div><label for="{_esc(prefix)}-{_esc(name)}">'
            f"{_esc(label)}</label>"
            f'<input id="{_esc(prefix)}-{_esc(name)}" name="{_esc(name)}" '
            f'type="{_esc(type)}" value="{_esc(value)}"{attrs}></div>')

    def _select(self, prefix, name, label, options_html, *, required=False):
        req = " required" if required else ""
        return (
            f'<div><label for="{_esc(prefix)}-{_esc(name)}">'
            f"{_esc(label)}</label>"
            f'<select id="{_esc(prefix)}-{_esc(name)}" name="{_esc(name)}"'
            f"{req}>{options_html}</select></div>")

    @staticmethod
    def _enum_options(values, placeholder=None):
        parts = []
        if placeholder is not None:
            parts.append(f'<option value="">{_esc(placeholder)}</option>')
        for value in values:
            parts.append(
                f'<option value="{_esc(value)}">{_esc(_humanize(value))}'
                "</option>")
        return "".join(parts)

    def _form(self, action, fields_html, button, *, next_url=None,
              hidden=(), idempotency=False):
        hidden_html = "".join(
            f'<input type="hidden" name="{_esc(name)}" '
            f'value="{_esc(value)}">' for name, value in hidden)
        if idempotency:
            # One-time key: a double-click / retry / refresh-resubmit
            # of this exact form is a no-op, not a second record.
            hidden_html += (
                f'<input type="hidden" name="{IDEMPOTENCY_FIELD}" '
                f'value="{_esc(secrets.token_urlsafe(24))}">')
        if next_url:
            hidden_html += (
                f'<input type="hidden" name="next" '
                f'value="{_esc(next_url)}">')
        return (
            f'<form class="panel" method="post" action="{_esc(action)}">'
            f"{self._csrf_input()}{hidden_html}{fields_html}"
            f'<div><button class="primary" type="submit">'
            f"{_esc(button)}</button></div></form>")

    # -- shared form fragments ----------------------------------------------

    def _client_form(self, next_url="/clients"):
        fields = (
            self._input("client", "name", "Client name", required=True,
                        maxlength=200)
            + self._input("client", "contact", "Contact person",
                          maxlength=200)
            + self._input("client", "email", "Email", type="email",
                          maxlength=254)
            + self._input("client", "phone", "Phone", maxlength=40)
            + self._input("client", "address", "Address", maxlength=500)
        )
        return self._form("/clients", fields, "Add client",
                          next_url=next_url)

    def _project_form(self, clients):
        hint = ""
        if not clients:
            hint = ('<div class="banner err">No clients exist yet. '
                    '<a href="/clients">Add a client</a> first; a project '
                    "needs a client.</div>")
        fields = (
            self._select("project", "client_id", "Client",
                         self._options(clients, "Select a client"),
                         required=True)
            + self._input("project", "name", "Project name",
                          required=True, maxlength=200)
            + self._input("project", "site_address", "Site address",
                          maxlength=500)
            + self._input("project", "contract_value", "Contract value",
                          placeholder="250000.00")
            + self._input("project", "start_date", "Start date",
                          type="date")
            + self._input("project", "end_date", "End date", type="date")
            + self._input("project", "manager", "Project manager",
                          maxlength=200)
        )
        return hint + self._form("/projects", fields, "Add project",
                                 next_url="/projects")

    def _subcontractor_form(self):
        fields = (
            self._input("sub", "name", "Subcontractor name",
                        required=True, maxlength=200)
            + self._input("sub", "trade", "Trade", maxlength=200)
            + self._input("sub", "contact", "Contact person",
                          maxlength=200)
            + self._input("sub", "email", "Email", type="email",
                          maxlength=254)
            + self._input("sub", "phone", "Phone", maxlength=40)
        )
        return self._form("/subcontractors", fields, "Add subcontractor",
                          next_url="/subcontractors")

    # -- GET pages ----------------------------------------------------------

    def _handle_get(self, path, query):
        try:
            if path == "/":
                self._dashboard_page(query)
            elif path == "/projects":
                self._projects_page(query)
            elif path == "/project":
                self._project_page(query)
            elif path == "/clients":
                self._clients_page(query)
            elif path == "/subcontractors":
                self._subcontractors_page(query)
            else:
                self._error_page(404, "Page not found.")
        except NotFoundError as exc:
            self._error_page(404, str(exc) or "Not found.")
        except ConstructionDeskError as exc:
            self._error_page(400, str(exc) or "Invalid request.")

    @staticmethod
    def _is_overdue_task(task, today_str):
        status = str(_get(task, "status", default="")).lower()
        if status in ("done", "completed", "cancelled", "canceled"):
            return False
        progress = _cents_of(task, "progress_percent", "progress")
        if progress is not None and progress >= 100:
            return False
        due = str(_get(task, "due_date", "deadline", default=""))[:10]
        return bool(due) and due < today_str

    @staticmethod
    def _is_open_safety_fail(check):
        result = str(_get(check, "result", "outcome",
                          default="")).lower()
        status = str(_get(check, "status", default="")).lower()
        resolved = _get(check, "resolved", "is_resolved", default=False)
        if resolved in (True, 1, "1", "true", "True"):
            return False
        if status in ("resolved", "closed"):
            return False
        if _get(check, "resolved_date", "resolved_at", default=""):
            return False
        return result in ("fail", "failed", "failure") or \
            (not result and status in ("fail", "failed", "open"))

    def _dashboard_page(self, query):
        today = date.today()
        today_str = today.isoformat()
        data = self._report("dashboard", today)
        data = data if isinstance(data, dict) else {}
        arrears_rows = _rows(self._report("arrears", today))
        shortages = _rows(self._report("material_shortages"))
        projects = self._list("list_projects")
        clients = self._list("list_clients")
        tasks = self._list("list_tasks")
        safety = self._list("list_safety_checks")
        subcontractors = self._list("list_subcontractors")

        overdue = [t for t in tasks if self._is_overdue_task(t, today_str)]
        open_fails = [c for c in safety if self._is_open_safety_fail(c)]
        arrears_cents = data.get("outstanding_cents")
        if not isinstance(arrears_cents, int):
            arrears_cents = sum(
                _cents_of(r, "balance_cents", "outstanding_cents",
                          "amount_cents") or 0 for r in arrears_rows)
        at_risk = _rows(data.get("projects_at_risk"))

        def metric(key, fallback):
            value = data.get(key)
            return value if isinstance(value, (int, float)) \
                and not isinstance(value, bool) else fallback

        active = sum(
            1 for p in projects
            if str(_get(p, "status", default="")).lower()
            in ("planned", "active"))
        cards = [
            ("Projects", metric("projects", len(projects))),
            ("Active projects (planned or running)",
             metric("active_projects", active)),
            ("Clients", metric("clients", len(clients))),
            ("Subcontractors", len(subcontractors)),
            ("Overdue tasks", metric("overdue_tasks", len(overdue))),
            ("Milestones due (14 days)",
             metric("milestones_due_14d", 0)),
            ("Open safety fails",
             metric("open_safety_fails", len(open_fails))),
            ("Overdue invoices",
             metric("overdue_invoices", len(arrears_rows))),
            ("Outstanding balance", _money(arrears_cents)),
            ("Total contract value",
             _money(metric("total_contract_cents", 0))),
            ("Total expenses", _money(metric("total_expenses_cents", 0))),
            ("Material shortages", len(shortages)),
            ("Projects at risk", len(at_risk)),
        ]
        cards_html = "".join(
            f'<div class="card"><div class="num">{_esc(value)}</div>'
            f'<div class="label">{_esc(label)}</div></div>'
            for label, value in cards)

        project_names = self._name_map(projects)
        overdue_rows = []
        for task in overdue:
            row = dict(task) if isinstance(task, dict) else {
                "id": _get(task, "id"), "title": _get(task, "title"),
                "project_id": _get(task, "project_id"),
                "due_date": _get(task, "due_date"),
                "status": _get(task, "status"),
                "progress_percent": _get(task, "progress_percent"),
            }
            row["project"] = project_names.get(
                str(_get(task, "project_id", default="")), "")
            overdue_rows.append(row)

        body = (
            f"<h1>Dashboard</h1>{self._flash(query)}{self._data_error_banner()}"
            f'<div class="cards">{cards_html}</div>'
            "<h2>Overdue tasks</h2>"
            + self._generic_table(
                overdue_rows,
                preferred=("id", "title", "project", "assignee",
                           "due_date", "status", "progress_percent"),
                empty="No tasks are overdue.")
            + "<h2>Open safety fails</h2>"
            + self._generic_table(
                open_fails,
                preferred=("id", "project_id", "check_date", "inspector",
                           "item", "result", "corrective_due", "notes"),
                empty="No open safety failures.")
            + "<h2>Arrears (overdue invoices)</h2>"
            + self._generic_table(
                arrears_rows,
                preferred=("invoice_id", "number", "project_name",
                           "client_name", "amount_cents", "paid_cents",
                           "balance_cents", "due_date", "days_overdue"),
                empty="No invoices are in arrears.")
            + "<h2>Material shortages</h2>"
            + self._generic_table(
                shortages,
                preferred=("material_id", "project_name", "name", "unit",
                           "planned_qty", "received_qty", "shortfall_qty",
                           "supplier", "shortfall_value_cents"),
                empty="No material shortages.")
            + "<h2>Projects at risk</h2>"
            + self._generic_table(
                at_risk,
                preferred=("project_id", "name", "status", "reasons",
                           "overdue_tasks", "open_safety_fails",
                           "overdue_invoices"),
                empty="No projects are flagged at risk.")
            + '<p><a href="/projects">Go to projects</a> to add a '
              "project, task, expense or invoice.</p>"
        )
        self._page(200, "Dashboard", body)

    def _projects_table(self, projects, clients):
        if not projects:
            return ('<div class="empty">No projects yet. Add a client, '
                    "then add the first project below.</div>")
        client_names = self._name_map(clients)
        rows_html = []
        for project in projects[:LIST_PAGE_CAP]:
            pid = _get(project, "id", default="")
            rows_html.append(
                "<tr>"
                f"<td>{_esc(pid)}</td>"
                f'<td><a href="/project?id={_esc(pid)}">'
                f"{self._cell(project, 'name', 'title')}</a></td>"
                f"<td>{_esc(client_names.get(str(_get(project, 'client_id', default='')), ''))}</td>"
                f"<td>{self._cell(project, 'status')}</td>"
                f"<td>{self._cell(project, 'contract_cents', money=True)}</td>"
                f"<td>{self._cell(project, 'site_address', 'address')}</td>"
                f"<td>{self._cell(project, 'start_date')}</td>"
                f"<td>{self._cell(project, 'end_date')}</td>"
                f"<td>{self._cell(project, 'manager')}</td>"
                "</tr>")
        return (
            self._cap_note(len(projects), "projects")
            + "<table><thead><tr><th>ID</th><th>Project</th><th>Client</th>"
              "<th>Status</th><th>Contract</th><th>Site address</th>"
              "<th>Start</th><th>End</th><th>Manager</th></tr></thead>"
            f"<tbody>{''.join(rows_html)}</tbody></table>")

    def _projects_page(self, query):
        projects = self._list("list_projects")
        clients = self._list("list_clients")
        body = (
            f"<h1>Projects</h1>{self._flash(query)}{self._data_error_banner()}"
            + self._projects_table(projects, clients)
            + "<h2>Add a project</h2>" + self._project_form(clients)
            + "<h2>Add a client</h2>" + self._client_form("/projects")
        )
        self._page(200, "Projects", body)

    def _clients_page(self, query):
        clients = self._list("list_clients")
        body = (
            f"<h1>Clients</h1>{self._flash(query)}{self._data_error_banner()}"
            + self._generic_table(
                clients,
                preferred=("id", "name", "contact", "email", "phone",
                           "address"),
                empty="No clients yet. Add the first one below.")
            + "<h2>Add a client</h2>" + self._client_form("/clients")
        )
        self._page(200, "Clients", body)

    def _subcontractors_page(self, query):
        subcontractors = self._list("list_subcontractors")
        body = (
            f"<h1>Subcontractors</h1>{self._flash(query)}{self._data_error_banner()}"
            + self._generic_table(
                subcontractors,
                preferred=("id", "name", "trade", "contact", "email",
                           "phone"),
                empty="No subcontractors yet. Add the first one below.")
            + "<h2>Add a subcontractor</h2>" + self._subcontractor_form()
        )
        self._page(200, "Subcontractors", body)

    def _project_page(self, query):
        raw_id = (query.get("id") or "").strip()
        if not re.fullmatch(r"[0-9]+", raw_id or "") \
                or len(raw_id) > 18:
            self._error_page(400, "A numeric project id is required, "
                                  "for example /project?id=1.")
            return
        project_id = int(raw_id)
        project = self._svc("get_project",
                            [(project_id, ("project_id", "id"))])
        if not project:
            self._error_page(404, f"Project {project_id} not found.")
            return
        today = date.today().isoformat()
        next_url = f"/project?id={project_id}"
        clients = self._list("list_clients")
        client_names = self._name_map(clients)
        balance = self._project_balance(project_id)
        budget = self._report("budget_vs_actual", project_id)
        budget_rows = []
        if isinstance(budget, dict):
            budget_rows = _rows(budget.get("categories"))
            total = budget.get("total")
            if isinstance(total, dict) and total:
                budget_rows = budget_rows + [dict(total, category="Total")]
        elif budget is not None:
            budget_rows = _rows(budget)

        tasks = self._list("list_tasks", project_id)
        expenses = self._list("list_expenses", project_id)
        change_orders = self._list("list_change_orders", project_id)
        invoices = self._list("list_invoices", project_id)
        payments = self._list("list_payments", project_id)
        safety = self._list("list_safety_checks", project_id)
        logs = self._list("list_daily_logs", project_id)
        budget_lines = self._list("list_budget_lines", project_id)
        materials = self._list("list_materials", project_id)
        subcontracts = self._list("list_subcontracts", project_id)
        open_fails = [c for c in safety if self._is_open_safety_fail(c)]

        balance_cards = []
        for key, value in balance.items():
            if key == "project_id":
                continue
            if str(key).endswith("_cents") and isinstance(value, int):
                balance_cards.append((_humanize(key), _money(value)))
            elif isinstance(value, (int, float, str)) and value != "":
                balance_cards.append((_humanize(key), value))
        if not balance_cards:
            balance_cards = [("Balance", "Not available")]
        cards_html = "".join(
            f'<div class="card"><div class="num">{_esc(value)}</div>'
            f'<div class="label">{_esc(label)}</div></div>'
            for label, value in balance_cards[:9])

        name = _get(project, "name", "title", default=f"Project {project_id}")
        client_name = client_names.get(
            str(_get(project, "client_id", default="")), "")
        summary = (
            f"<p>Status: <strong>{self._cell(project, 'status')}</strong>"
            f" &middot; Client: {_esc(client_name)}"
            f" &middot; Site: {self._cell(project, 'site_address', 'address')}"
            f" &middot; Manager: {self._cell(project, 'manager')}"
            f" &middot; {self._cell(project, 'start_date')} to "
            f"{self._cell(project, 'end_date')}</p>")

        hidden_project = (("project_id", str(project_id)),)
        status_form = self._form(
            "/project/status",
            self._select("pstatus", "status", "New project status",
                         self._enum_options(PROJECT_STATUSES),
                         required=True),
            "Update project status", next_url=next_url,
            hidden=hidden_project)
        task_form = self._form(
            "/tasks",
            self._input("task", "title", "Task title", required=True,
                        maxlength=200)
            + self._input("task", "assignee", "Assignee", maxlength=200)
            + self._input("task", "due_date", "Due date", type="date")
            + '<div><label for="task-milestone">Milestone</label>'
              '<input id="task-milestone" name="milestone" '
              'type="checkbox" value="1"></div>',
            "Add task", next_url=next_url, hidden=hidden_project)
        progress_form = self._form(
            "/task/progress",
            self._select("progress", "task_id", "Task",
                         self._options(tasks, "Select a task",
                                       ("title", "name")),
                         required=True)
            + self._input("progress", "progress_percent",
                          "Progress percent (0-100)", type="number",
                          required=True, min_value=0, max_value=100,
                          step=1),
            "Update progress", next_url=next_url, hidden=hidden_project)
        expense_form = self._form(
            "/expenses",
            self._input("expense", "category", "Category", required=True,
                        maxlength=200)
            + self._input("expense", "amount", "Amount", required=True,
                          placeholder="1250.00")
            + self._input("expense", "expense_date", "Expense date",
                          type="date", value=today, required=True)
            + self._input("expense", "vendor", "Vendor", maxlength=200)
            + self._select("expense", "budget_line_id", "Budget line",
                           self._options(budget_lines,
                                         "No budget line",
                                         ("category", "name")))
            + self._input("expense", "notes", "Notes", maxlength=500),
            "Add expense", next_url=next_url, hidden=hidden_project, idempotency=True)
        co_form = self._form(
            "/change-orders",
            self._input("co", "title", "Change order title",
                        required=True, maxlength=200)
            + self._input("co", "amount", "Amount (negative for a credit)",
                          required=True, placeholder="5000.00")
            + self._input("co", "description", "Description",
                          maxlength=500),
            "Add change order", next_url=next_url, hidden=hidden_project, idempotency=True)
        co_status_form = self._form(
            "/change-order/status",
            self._select("costatus", "change_order_id", "Change order",
                         self._options(change_orders,
                                       "Select a change order",
                                       ("title", "name")),
                         required=True)
            + self._select("costatus", "status", "New status",
                           self._enum_options(
                               ("submitted", "approved", "rejected")),
                           required=True),
            "Update change order", next_url=next_url,
            hidden=hidden_project, idempotency=True)
        invoice_form = self._form(
            "/invoices",
            self._input("invoice", "amount", "Invoice amount",
                        required=True, placeholder="10000.00")
            + self._input("invoice", "issue_date", "Issue date",
                          type="date", value=today, required=True)
            + self._input("invoice", "due_date", "Due date", type="date",
                          required=True)
            + self._input("invoice", "description", "Description",
                          maxlength=500),
            "Add invoice", next_url=next_url, hidden=hidden_project, idempotency=True)
        invoice_labels = []
        for invoice in invoices:
            label = dict(invoice) if isinstance(invoice, dict) else {}
            label["name"] = "{} - {}".format(
                _get(invoice, "number", default="Invoice"),
                _money(_cents_of(invoice, "amount_cents") or 0))
            invoice_labels.append(label)
        payment_form = self._form(
            "/payments",
            self._select("payment", "invoice_id", "Invoice",
                         self._options(invoice_labels,
                                       "Select an invoice"),
                         required=True)
            + self._input("payment", "amount", "Payment amount",
                          required=True, placeholder="10000.00")
            + self._input("payment", "payment_date", "Payment date",
                          type="date", value=today, required=True)
            + self._select("payment", "method", "Method",
                           self._enum_options(
                               ("bank_transfer", "card", "cash", "check"))),
            "Record payment", next_url=next_url, hidden=hidden_project, idempotency=True)
        safety_form = self._form(
            "/safety-checks",
            self._input("safety", "check_date", "Check date", type="date",
                        value=today, required=True)
            + self._input("safety", "inspector", "Inspector",
                          required=True, maxlength=200)
            + self._input("safety", "item", "Item checked", required=True,
                          maxlength=200)
            + self._select("safety", "result", "Result",
                           self._enum_options(SAFETY_RESULTS),
                           required=True)
            + self._input("safety", "corrective_due",
                          "Corrective action due", type="date")
            + self._input("safety", "notes", "Notes", maxlength=500),
            "Add safety check", next_url=next_url, hidden=hidden_project)
        resolve_form = self._form(
            "/safety-check/resolve",
            self._select("resolve", "safety_check_id",
                         "Open failed check",
                         self._options(open_fails,
                                       "Select an open failed check",
                                       ("item", "name")),
                         required=True)
            + self._input("resolve", "resolved_date", "Resolved date",
                          type="date", value=today, required=True),
            "Resolve safety check", next_url=next_url,
            hidden=hidden_project)
        log_form = self._form(
            "/daily-logs",
            self._input("log", "log_date", "Log date", type="date",
                        value=today, required=True)
            + self._input("log", "crew_count", "Crew count",
                          type="number", value="0", required=True,
                          min_value=0, step=1)
            + self._input("log", "weather", "Weather", maxlength=200)
            + self._input("log", "work_done", "Work done", maxlength=500)
            + self._input("log", "delays", "Delays", maxlength=500),
            "Add daily log", next_url=next_url, hidden=hidden_project)

        body = (
            f"<h1>{_esc(name)}</h1>{self._flash(query)}{self._data_error_banner()}{summary}"
            f'<div class="cards">{cards_html}</div>'
            "<h2>Project status</h2>" + status_form
            + "<h2>Budget vs actual</h2>"
            + self._generic_table(
                budget_rows,
                preferred=("category", "planned_cents", "actual_cents",
                           "variance_cents", "percent_spent",
                           "over_budget"),
                empty="No budget lines or expenses yet.")
            + "<h2>Budget lines</h2>"
            + self._generic_table(
                budget_lines,
                preferred=("id", "category", "planned_cents", "notes"),
                empty="No budget lines yet.")
            + "<h2>Tasks</h2>"
            + self._generic_table(
                tasks,
                preferred=("id", "title", "assignee", "due_date",
                           "status", "progress_percent", "milestone"),
                empty="No tasks yet.")
            + task_form + progress_form
            + "<h2>Expenses</h2>"
            + self._generic_table(
                expenses,
                preferred=("id", "expense_date", "category",
                           "amount_cents", "vendor", "notes", "voided"),
                empty="No expenses yet.")
            + expense_form
            + "<h2>Change orders</h2>"
            + self._generic_table(
                change_orders,
                preferred=("id", "title", "amount_cents", "status",
                           "description"),
                empty="No change orders yet.")
            + co_form + co_status_form
            + "<h2>Invoices</h2>"
            + self._generic_table(
                invoices,
                preferred=("id", "number", "amount_cents", "issue_date",
                           "due_date", "status", "description"),
                empty="No invoices yet.")
            + invoice_form
            + "<h2>Payments</h2>"
            + self._generic_table(
                payments,
                preferred=("id", "invoice_id", "amount_cents",
                           "payment_date", "method"),
                empty="No payments recorded yet.")
            + payment_form
            + "<h2>Safety checks</h2>"
            + self._generic_table(
                safety,
                preferred=("id", "check_date", "inspector", "item",
                           "result", "corrective_due", "resolved",
                           "resolved_date", "notes"),
                empty="No safety checks yet.")
            + safety_form + resolve_form
            + "<h2>Daily logs</h2>"
            + self._generic_table(
                logs,
                preferred=("id", "log_date", "crew_count", "weather",
                           "work_done", "delays"),
                empty="No daily logs yet.")
            + log_form
            + "<h2>Materials</h2>"
            + self._generic_table(
                materials,
                preferred=("id", "name", "unit", "planned_qty_milli",
                           "received_qty_milli", "used_qty_milli",
                           "unit_cost_cents", "supplier"),
                empty="No materials yet.")
            + "<h2>Subcontracts</h2>"
            + self._generic_table(
                subcontracts,
                preferred=("id", "subcontractor_id", "trade",
                           "agreed_cents", "start_date", "end_date",
                           "status"),
                empty="No subcontracts yet.")
            + '<p><a href="/projects">Back to projects</a></p>'
        )
        self._page(200, str(name), body)

    # -- POST actions -------------------------------------------------------

    @staticmethod
    def _field(form, *names, required=False, max_len=500):
        value = ""
        for name in names:
            if form.get(name):
                value = form[name].strip()
                break
        if required and not value:
            raise ConstructionDeskError(f"Field '{names[0]}' is required.")
        if len(value) > max_len:
            raise ConstructionDeskError(f"Field '{names[0]}' is too long.")
        return value

    @staticmethod
    def _id_field(form, *names, required=True):
        value = ""
        for name in names:
            if form.get(name):
                value = form[name].strip()
                break
        if not value:
            if required:
                raise ConstructionDeskError(
                    f"Field '{names[0]}' is required.")
            return None
        if not re.fullmatch(r"[0-9]+", value) or len(value) > 18 \
                or int(value) <= 0:
            raise ConstructionDeskError(
                f"Field '{names[0]}' must be a positive whole number.")
        return int(value)

    @staticmethod
    def _date_field(form, *names, required=False):
        value = ""
        for name in names:
            if form.get(name):
                value = form[name].strip()
                break
        if not value:
            if required:
                raise ConstructionDeskError(
                    f"Field '{names[0]}' is required.")
            return ""
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            raise ConstructionDeskError(
                f"Field '{names[0]}' must be a date (YYYY-MM-DD)."
            ) from None

    @staticmethod
    def _money_field(form, *names, required=True, allow_zero=False,
                     allow_negative=False):
        value = ""
        for name in names:
            if form.get(name):
                value = form[name].strip()
                break
        if not value:
            if required:
                raise ConstructionDeskError(
                    f"Field '{names[0]}' is required.")
            return 0
        try:
            cents = parse_money_to_cents(value)
        except Exception:
            raise ConstructionDeskError(
                f"Field '{names[0]}' must be a valid amount, "
                "for example 1250.00.") from None
        if cents < 0 and not allow_negative:
            raise ConstructionDeskError(
                f"Field '{names[0]}' must not be negative.")
        if cents == 0 and not allow_zero:
            raise ConstructionDeskError(
                f"Field '{names[0]}' must be greater than zero.")
        return cents

    @staticmethod
    def _int_field(form, *names, required=False, minimum=None,
                   maximum=None, default=0):
        value = ""
        for name in names:
            if form.get(name):
                value = form[name].strip()
                break
        if not value:
            if required:
                raise ConstructionDeskError(
                    f"Field '{names[0]}' is required.")
            return default
        if not re.fullmatch(r"-?[0-9]+", value) \
                or len(value.lstrip("-")) > 18:
            raise ConstructionDeskError(
                f"Field '{names[0]}' must be a whole number.")
        number = int(value)
        if minimum is not None and number < minimum:
            raise ConstructionDeskError(
                f"Field '{names[0]}' must be at least {minimum}.")
        if maximum is not None and number > maximum:
            raise ConstructionDeskError(
                f"Field '{names[0]}' must be at most {maximum}.")
        return number

    @staticmethod
    def _enum_field(form, name, allowed, *, required=True):
        value = (form.get(name) or "").strip().lower() \
            .replace("-", "_").replace(" ", "_")
        if not value:
            if required:
                raise ConstructionDeskError(f"Field '{name}' is required.")
            return ""
        if value not in allowed:
            raise ConstructionDeskError(
                f"Field '{name}' must be one of: {', '.join(allowed)}.")
        return value

    @staticmethod
    def _safe_next(raw, default):
        """Validate a post-submit redirect target (local paths only,
        so the flash/next parameters can never become an open
        redirect).  Only a numeric project id query survives."""
        if not raw or not isinstance(raw, str):
            return default
        text = raw.strip()
        if not text.startswith("/") or text.startswith("//") \
                or "\\" in text or any(ord(c) < 32 for c in text):
            return default
        split = urlsplit(text)
        if split.path not in ("/", "/projects", "/project", "/clients",
                              "/subcontractors"):
            return default
        if split.path == "/project":
            query = dict(parse_qsl(split.query, keep_blank_values=True))
            pid = (query.get("id") or "").strip()
            if re.fullmatch(r"[0-9]+", pid or "") and len(pid) <= 18:
                return f"/project?id={int(pid)}"
            return default
        return split.path

    @staticmethod
    def _with_flash(url, key, message):
        separator = "&" if "?" in url else "?"
        return f"{url}{separator}{key}={quote(str(message)[:300])}"

    _IDEMPOTENT_PATHS = frozenset({
        "/expenses", "/change-orders", "/change-order/status",
        "/change-orders/status", "/invoices", "/payments"})

    def _idempotency_claim(self, path, form):
        """Claim a form's idempotency key.

        Returns ``(state, key)`` where state is ``"none"`` (no key
        supplied; proceed unprotected for API clients), ``"claimed"``
        (first submission; proceed), ``"duplicate"`` (already
        processed or in flight; no-op), or ``"invalid"``.
        """
        key = (form.get(IDEMPOTENCY_FIELD) or "").strip()
        if path not in self._IDEMPOTENT_PATHS or not key:
            return "none", None
        if not re.fullmatch(r"[A-Za-z0-9_\-]{16,128}", key):
            return "invalid", None
        now = time.monotonic()
        with self.server.idempotency_lock:
            table = self.server.idempotency
            for old_key in [k for k, record in table.items()
                            if record["expires"] <= now]:
                del table[old_key]
            existing = table.get(key)
            if existing is not None:
                return "duplicate", key
            table[key] = {
                "path": path, "state": "in_progress",
                "expires": now + IDEMPOTENCY_TTL_SECONDS}
            while len(table) > MAX_IDEMPOTENCY_RECORDS:
                table.pop(next(iter(table)))
            return "claimed", key

    def _idempotency_finish(self, key, success):
        if not key:
            return
        with self.server.idempotency_lock:
            record = self.server.idempotency.get(key)
            if record is None:
                return
            if success:
                record["state"] = "done"
                record["expires"] = (
                    time.monotonic() + IDEMPOTENCY_TTL_SECONDS)
            else:
                # A refused submission may be corrected and resent.
                del self.server.idempotency[key]

    def _handle_post(self, path, form):
        # path -> (handler, default redirect, success message)
        routes = {
            "/clients": (self._create_client, "/clients", "Client added."),
            "/projects": (self._create_project, "/projects",
                          "Project added."),
            "/project/status": (self._set_project_status, "/projects",
                                "Project status updated."),
            "/projects/status": (self._set_project_status, "/projects",
                                 "Project status updated."),
            "/tasks": (self._create_task, "/projects", "Task added."),
            "/task/progress": (self._set_task_progress, "/projects",
                               "Task progress updated."),
            "/tasks/progress": (self._set_task_progress, "/projects",
                                "Task progress updated."),
            "/subcontractors": (self._create_subcontractor,
                                "/subcontractors",
                                "Subcontractor added."),
            "/expenses": (self._create_expense, "/projects",
                          "Expense added."),
            "/change-orders": (self._create_change_order, "/projects",
                               "Change order added."),
            "/change-order/status": (self._set_change_order_status,
                                     "/projects",
                                     "Change order updated."),
            "/change-orders/status": (self._set_change_order_status,
                                      "/projects",
                                      "Change order updated."),
            "/invoices": (self._create_invoice, "/projects",
                          "Invoice added."),
            "/payments": (self._create_payment, "/projects",
                          "Payment recorded."),
            "/safety-checks": (self._create_safety_check, "/projects",
                               "Safety check added."),
            "/safety-check/resolve": (self._resolve_safety_check,
                                      "/projects",
                                      "Safety check resolved."),
            "/safety-checks/resolve": (self._resolve_safety_check,
                                       "/projects",
                                       "Safety check resolved."),
            "/daily-logs": (self._create_daily_log, "/projects",
                            "Daily log added."),
        }
        if path == "/logout":
            self._logout()
            return
        route = routes.get(path)
        if route is None:
            self._error_page(404, "Page not found.")
            return
        handler, default_next, success = route
        # Project-scoped forms carry project_id; default back to that
        # project page when no explicit next was supplied.
        project_id = (form.get("project_id") or "").strip()
        if re.fullmatch(r"[0-9]+", project_id or "") \
                and len(project_id) <= 18 \
                and path not in ("/projects", "/clients",
                                 "/subcontractors"):
            default_next = f"/project?id={int(project_id)}"
        next_url = self._safe_next(form.get("next"), default_next)
        claim, idem_key = self._idempotency_claim(path, form)
        if claim == "duplicate":
            self._redirect(self._with_flash(
                next_url, "msg",
                "Duplicate submission ignored: this form was already "
                "processed, so nothing was recorded twice."))
            return
        if claim == "invalid":
            self._redirect(self._with_flash(
                next_url, "error", "Invalid idempotency key."))
            return
        try:
            override = handler(form)
        except (ConstructionDeskError, ValueError, TypeError,
                KeyError, RuntimeError) as exc:
            # Validation errors (and database timeouts, whose message
            # says whether the outcome is unknown) are shown as an
            # escaped flash message after a redirect, never a 500.
            # Keep the idempotency claim when the outcome is unknown
            # so a blind resubmit cannot double-record; release it
            # for plain validation refusals.
            unknown = isinstance(exc, RuntimeError) \
                and "outcome is unknown" in str(exc)
            self._idempotency_finish(idem_key, success=unknown)
            message = str(exc) or "Invalid request."
            self._redirect(self._with_flash(next_url, "error", message))
            return
        self._idempotency_finish(idem_key, success=True)
        target = self._safe_next(override, next_url) if override \
            else next_url
        self._redirect(self._with_flash(target, "msg", success))

    def _create_client(self, form):
        self._svc("add_client", [
            (self._field(form, "name", required=True, max_len=200),
             ("name", "full_name")),
            (self._field(form, "contact", "contact_name", max_len=200)
             or None, ("contact", "contact_name")),
            (self._field(form, "email", max_len=254) or None, ("email",)),
            (self._field(form, "phone", max_len=40) or None, ("phone",)),
            (self._field(form, "address", max_len=500) or None,
             ("address",)),
        ])

    def _create_project(self, form):
        result = self._svc("add_project", [
            (self._id_field(form, "client_id"),
             ("client_id", "client")),
            (self._field(form, "name", "title", required=True,
                         max_len=200), ("name", "title")),
            (self._field(form, "site_address", "address", max_len=500)
             or None, ("site_address", "address")),
            (self._money_field(form, "contract_value", "contract",
                               required=False, allow_zero=True),
             ("contract_cents", "contract_value_cents",
              "contract_value", "amount_cents")),
            (self._date_field(form, "start_date") or None,
             ("start_date",)),
            (self._date_field(form, "end_date") or None, ("end_date",)),
            (self._field(form, "manager", max_len=200) or None,
             ("manager",)),
        ])
        project_id = _extract_id(result)
        if project_id is not None:
            return f"/project?id={project_id}"
        return None

    def _set_project_status(self, form):
        self._svc("set_project_status", [
            (self._id_field(form, "project_id", "id"),
             ("project_id", "id")),
            (self._enum_field(form, "status", PROJECT_STATUSES),
             ("status", "new_status")),
        ])

    def _create_task(self, form):
        milestone = (form.get("milestone") or "").strip().lower() \
            in ("1", "true", "yes", "on")
        self._svc("add_task", [
            (self._id_field(form, "project_id"), ("project_id",)),
            (self._field(form, "title", "name", required=True,
                         max_len=200), ("title", "name")),
            (self._date_field(form, "due_date") or None, ("due_date",)),
            (self._field(form, "assignee", max_len=200) or None,
             ("assignee",)),
            (True if milestone else None, ("milestone", "is_milestone")),
        ])

    def _set_task_progress(self, form):
        self._svc("set_task_progress", [
            (self._id_field(form, "task_id", "id"), ("task_id", "id")),
            (self._int_field(form, "progress_percent", "progress",
                             "percent", required=True, minimum=0,
                             maximum=100),
             ("progress_percent", "percent", "progress")),
        ])

    def _create_subcontractor(self, form):
        self._svc("add_subcontractor", [
            (self._field(form, "name", required=True, max_len=200),
             ("name",)),
            (self._field(form, "trade", max_len=200) or None, ("trade",)),
            (self._field(form, "contact", "contact_name", max_len=200)
             or None, ("contact", "contact_name")),
            (self._field(form, "email", max_len=254) or None, ("email",)),
            (self._field(form, "phone", max_len=40) or None, ("phone",)),
        ])

    def _create_expense(self, form):
        self._svc("add_expense", [
            (self._id_field(form, "project_id"), ("project_id",)),
            (self._field(form, "category", required=True, max_len=200),
             ("category",)),
            (self._money_field(form, "amount", "amount_cents"),
             ("amount_cents", "amount", "cost_cents")),
            (self._date_field(form, "expense_date", "date", required=True),
             ("expense_date", "date")),
            (self._field(form, "vendor", max_len=200) or None,
             ("vendor",)),
            (self._id_field(form, "budget_line_id", required=False),
             ("budget_line_id",)),
            (self._field(form, "notes", "note", max_len=500) or None,
             ("notes", "note")),
        ])

    def _create_change_order(self, form):
        self._svc("add_change_order", [
            (self._id_field(form, "project_id"), ("project_id",)),
            (self._field(form, "title", "name", required=True,
                         max_len=200), ("title", "name")),
            (self._money_field(form, "amount", "amount_cents",
                               allow_negative=True),
             ("amount_cents", "amount", "delta_cents")),
            (self._field(form, "description", "notes", max_len=500)
             or None, ("description", "notes")),
        ])

    def _set_change_order_status(self, form):
        self._svc("set_change_order_status", [
            (self._id_field(form, "change_order_id", "id"),
             ("change_order_id", "id")),
            (self._enum_field(form, "status", CHANGE_ORDER_STATUSES),
             ("status", "new_status")),
        ])

    def _create_invoice(self, form):
        self._svc("add_invoice", [
            (self._id_field(form, "project_id"), ("project_id",)),
            (self._money_field(form, "amount", "amount_cents"),
             ("amount_cents", "amount", "total_cents")),
            (self._date_field(form, "issue_date", "date", required=True),
             ("issue_date", "date")),
            (self._date_field(form, "due_date", required=True),
             ("due_date",)),
            (self._field(form, "description", "notes", max_len=500)
             or None, ("description", "notes")),
        ])

    def _create_payment(self, form):
        self._svc("record_payment", [
            (self._id_field(form, "invoice_id"), ("invoice_id",)),
            (self._money_field(form, "amount", "amount_cents"),
             ("amount_cents", "amount", "paid_cents")),
            (self._date_field(form, "payment_date", "date",
                              "paid_on", required=True),
             ("payment_date", "date", "paid_on")),
            (self._field(form, "method", "payment_method", max_len=50)
             or None, ("method", "payment_method")),
        ])

    def _create_safety_check(self, form):
        self._svc("add_safety_check", [
            (self._id_field(form, "project_id"), ("project_id",)),
            (self._date_field(form, "check_date", "date", required=True),
             ("check_date", "date")),
            (self._field(form, "inspector", required=True, max_len=200),
             ("inspector",)),
            (self._field(form, "item", "area", "location", required=True,
                         max_len=200), ("item", "area", "location")),
            (self._enum_field(form, "result", SAFETY_RESULTS),
             ("result", "outcome")),
            (self._date_field(form, "corrective_due") or None,
             ("corrective_due",)),
            (self._field(form, "notes", "note", max_len=500) or None,
             ("notes", "note")),
        ])

    def _resolve_safety_check(self, form):
        self._svc("resolve_safety_check", [
            (self._id_field(form, "safety_check_id", "check_id", "id"),
             ("safety_check_id", "check_id", "id")),
            (self._date_field(form, "resolved_date", "date")
             or date.today().isoformat(),
             ("resolved_date", "date", "resolved_on")),
        ])

    def _create_daily_log(self, form):
        self._svc("add_daily_log", [
            (self._id_field(form, "project_id"), ("project_id",)),
            (self._date_field(form, "log_date", "date", required=True),
             ("log_date", "date")),
            (self._int_field(form, "crew_count", "workers_count",
                             "crew", required=False, minimum=0,
                             maximum=100000, default=0),
             ("crew_count", "workers_count")),
            (self._field(form, "weather", max_len=200) or None,
             ("weather",)),
            (self._field(form, "work_done", "summary", "work",
                         max_len=500) or None,
             ("work_done", "summary")),
            (self._field(form, "delays", "delay", "notes", max_len=500)
             or None, ("delays", "notes")),
        ])
