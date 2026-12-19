"""Local token-authenticated web UI and JSON API for GymDesk Pro.

Routes::

    GET  /                  dashboard HTML            (?as_of=YYYY-MM-DD)
    GET  /login             login form HTML
    POST /login             exchange the token for a session cookie
    POST /logout            revoke the session, clear the cookie
    GET  /api/dashboard     dashboard JSON            (?as_of=YYYY-MM-DD)
    GET  /api/members       {"members": [...]}        (?status=)
    GET  /api/plans         {"plans": [...]}          (?status=)
    GET  /api/trainers      {"trainers": [...]}       (?status=)
    GET  /api/subscriptions {"subscriptions": [...]}  (?member_id=&status=)
    GET  /api/sessions      {"sessions": [...]}       (?trainer_id=&session_on=)
    GET  /api/arrears       {"as_of": ..., "arrears": [...]}  (?as_of=)
    GET  /api/expiring      {"as_of": ..., "expiring": [...]}
                            (?as_of=&within_days=)
    POST /api/members       create a member           -> 201 member JSON
    POST /api/plans         create a plan             -> 201 plan JSON
    POST /api/trainers      create a trainer          -> 201 trainer JSON
    POST /api/subscriptions create a subscription     -> 201 JSON
    POST /api/sessions      create a class session    -> 201 session JSON
    POST /api/bookings      book a class              -> 201 booking JSON
    POST /api/checkins      check a member in         -> 201 check-in JSON
    POST /api/payments      record a payment          -> 201 payment JSON

POST bodies are JSON objects whose field names mirror the service
layer (money is integer cents).  ``joined_on`` (members),
``booked_on`` (bookings) and ``checked_on`` (check-ins) default to
today when omitted.  A non-default ``status`` (``archived``) on a
member/plan/trainer is validated before creation and applied after
creation through the store, atomically in one transaction.

Security model (standard library only):

- A token is always required: 16-512 characters from the
  cookie-safe set ``[A-Za-z0-9._~-]``.  When ``token`` is None one
  is generated with :func:`secrets.token_urlsafe` -- but only for a
  loopback bind; a non-loopback bind without an explicit token
  fails closed.  :func:`serve` prints a generated token once to
  stderr; :func:`make_server` never prints and exposes it as
  ``server.token`` so the caller can show it exactly once.  The
  master token is accepted only via ``Authorization: Bearer
  <your-token>`` or the ``POST /login`` form/JSON field -- never in
  the URL query string -- compared with :func:`hmac.compare_digest`,
  and never logged (request logging is disabled entirely).
- ``POST /login`` exchanges the master token for a server-side
  session: the cookie holds only a random session id mapped
  server-side to an expiry (12 hours), never the token itself, so
  a leaked cookie cannot be replayed as a Bearer token, and logout
  revokes the session immediately.  The cookie is HttpOnly,
  SameSite=Strict, and carries ``Secure`` when
  ``GYMDESK_COOKIE_SECURE=1`` (set that behind TLS).  The session
  table is bounded and expired entries are pruned.
- Failed logins are throttled per client IP (in-memory, bounded):
  after 5 failures the IP is locked out for 60 seconds (HTTP 429
  with ``Retry-After``), even for the correct token; a successful
  login resets the counter.  Failed ``Authorization: Bearer``
  attempts are throttled the same way, in a separate per-IP table
  (5 failures in 60 seconds -> 429 with ``Retry-After``, even for
  the correct token; a successful Bearer request resets it), so
  the API header is not an unthrottled guessing oracle.  A valid
  session cookie is unaffected by the Bearer table.
- The ``Host`` header must be a loopback name (``127.0.0.1``,
  ``localhost``, ``[::1]``, optional port) or the bound host,
  unless ``GYMDESK_ALLOW_ANY_HOST=1`` is set (for example behind a
  trusted reverse proxy).  This blocks DNS-rebinding style access
  from other origins.
- Cookie-authenticated POSTs require a CSRF token equal to the
  HMAC-SHA256 of the master token, sent as the ``X-CSRF-Token``
  header or a ``csrf_token`` form/JSON field.  Bearer-authenticated
  POSTs are exempt (they are not ambient credentials).  The CSRF
  token is returned by ``POST /login`` (JSON field and
  ``X-CSRF-Token`` response header) and embedded in HTML forms.
- Every response carries ``Content-Security-Policy: default-src
  'self'``, ``X-Content-Type-Options: nosniff``,
  ``X-Frame-Options: DENY``, ``Referrer-Policy: no-referrer`` and
  ``Cache-Control: no-store``.  All HTML output is escaped with
  :func:`html.escape`; there is no JavaScript at all.
- Duplicate singleton headers (``Content-Length``, ``Host``,
  ``Authorization``) are rejected outright (400, or 403 for a
  duplicate ``Host``) with the connection closed, never silently
  first-wins, so header smuggling cannot make this server and a
  front proxy disagree about framing or identity.  A
  ``Content-Length`` with more than 18 digits is rejected as
  malformed (400, connection closed) *before* any integer
  conversion, so an absurd digit count cannot trip Python's
  int-parsing limit and crash the handler -- including on
  unauthenticated requests, where the length is checked before
  the auth failure is reported.
- JSON request bodies are bounded to 1 MiB, must be a single JSON
  object with no duplicate keys, and fields are type-checked
  strictly (``bool`` is not an ``int``, floats and strings are
  never coerced to numbers, unknown fields are rejected).  Text
  containing lone surrogates is rejected with 400, never a 500.
- Slow-loris resistance: each connection has a socket timeout
  (``HANDLER_TIMEOUT_SECONDS``) covering request reads and response
  writes, and at most ``MAX_CONNECTIONS`` connections are served
  concurrently; excess connections get an immediate 503 and are
  closed instead of spawning unbounded threads.
- An early error response (auth, host, method, validation) sent
  before the request body was consumed closes the connection
  (``Connection: close``) instead of leaving unread body bytes to
  poison the next keep-alive request.  Security headers are sent
  on every response, including framework-level errors such as an
  unsupported method.
- Errors are ``{"error": message}`` with status mapping:
  ValidationError 400, authentication 401, CSRF/host failures 403,
  NotFoundError 404, ConflictError/StateError 409.

Creation goes through the service layer so all domain rules apply.
For a database file path each request opens its own store (and
closes it afterwards), so handler threads never share a SQLite
connection; ``:memory:`` uses one shared store serialised by a lock.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import hashlib
import hmac
import html
import inspect
import ipaddress
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, urlsplit

from .errors import (
    ConflictError,
    GymDeskError,
    NotFoundError,
    StateError,
    ValidationError,
)

__all__ = [
    "make_server", "serve", "csrf_token_for", "validate_token",
    "is_loopback_host", "MAX_BODY_BYTES", "SESSION_TTL_SECONDS",
    "HANDLER_TIMEOUT_SECONDS", "MAX_CONNECTIONS",
]

MAX_BODY_BYTES = 1024 * 1024
#: Per-connection socket timeout (seconds) for reads and writes, so
#: a slow-loris client dribbling a request cannot hold a thread
#: forever.  Also bounds idle keep-alive connections.
HANDLER_TIMEOUT_SECONDS = 30
#: Maximum concurrently served connections; beyond this, new
#: connections receive 503 and are closed (no unbounded threads).
MAX_CONNECTIONS = 64
#: Session-cookie lifetime: 12 hours from login.
SESSION_TTL_SECONDS = 12 * 60 * 60
#: Failed logins per IP before lockout, and the lockout length.
#: The same limits throttle failed Bearer-token attempts.
LOGIN_MAX_FAILURES = 5
LOGIN_LOCKOUT_SECONDS = 60
#: Longest accepted Content-Length digit string; checked before
#: int() so a huge digit count cannot trip Python's int-parsing
#: limit (4300 digits by default) and crash the handler.
_MAX_CONTENT_LENGTH_DIGITS = 18
#: Headers that must appear at most once; duplicates are rejected
#: instead of silently taking the first value.
_SINGLETON_HEADERS = ("Content-Length", "Host", "Authorization")
_MAX_SESSIONS = 1024
_COOKIE_NAME = "gymdesk_session"
_CSRF_CONTEXT = b"gymdesk-csrf-v1"
_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}
_CSP = "default-src 'self'"
_TOKEN_RE = re.compile(r"^[A-Za-z0-9._~-]{16,512}$")
_ID_QUERY_RE = re.compile(r"^\d{1,19}$")

_GET_ROUTES = {
    "/", "/login", "/api/dashboard", "/api/members", "/api/plans",
    "/api/trainers", "/api/subscriptions", "/api/sessions",
    "/api/arrears", "/api/expiring",
}
_POST_ROUTES = {
    "/api/members", "/api/plans", "/api/trainers",
    "/api/subscriptions", "/api/sessions", "/api/bookings",
    "/api/checkins", "/api/payments", "/login", "/logout",
}

_ACTIVE_STATUSES = {"active", "archived"}
_SUBSCRIPTION_STATUSES = {"active", "frozen", "expired", "cancelled"}


def csrf_token_for(token: str) -> str:
    """Return the CSRF token bound to the master token (HMAC-SHA256).

    Derived from the master token, not from any one session, so it
    is stable across logins and the dashboard form can embed it for
    any cookie session; knowing it reveals neither the master token
    nor a session id.
    """
    return hmac.new(
        token.encode("utf-8"), _CSRF_CONTEXT, hashlib.sha256
    ).hexdigest()


def validate_token(token: Any) -> str:
    """Validate a master token; return it unchanged.

    16-512 characters from the cookie-safe set ``[A-Za-z0-9._~-]``
    only, so the token can never break cookie/header syntax and a
    short, guessable token is rejected outright.
    """
    if not isinstance(token, str) or not _TOKEN_RE.match(token):
        raise ValueError(
            "token must be 16-512 characters using only "
            "letters, digits, and . _ ~ -"
        )
    return token


def is_loopback_host(host: Any) -> bool:
    """True only for loopback bind hosts (fail closed otherwise).

    ``localhost`` (optional trailing dot) and loopback IP literals
    (``127.0.0.0/8``, ``::1``, bracketed or not) count; every other
    hostname or address -- including ``0.0.0.0`` and names that
    might resolve to loopback -- does not.
    """
    if not isinstance(host, str) or not host:
        return False
    name = host.strip().lower()
    if name.startswith("[") and name.endswith("]"):
        name = name[1:-1]
    if name in ("localhost", "localhost."):
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


class _AuthError(Exception):
    """Internal: authentication required or invalid (HTTP 401)."""


class _ThrottledError(Exception):
    """Internal: too many failed Bearer attempts (HTTP 429)."""

    def __init__(self, retry_after: float) -> None:
        super().__init__(
            "too many failed authentication attempts; try again later")
        self.retry_after = retry_after


class _SessionStore:
    """Server-side session ids mapped to expiry times, bounded.

    The cookie carries only the random session id; the master token
    is never stored in or derivable from it.  Logout deletes the
    entry, revoking the session immediately.
    """

    def __init__(self, ttl_seconds: float = SESSION_TTL_SECONDS,
                 max_sessions: int = _MAX_SESSIONS) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_sessions = max_sessions
        self._lock = threading.Lock()
        self._sessions: dict[str, float] = {}  # session id -> expiry

    def create(self, now: float | None = None) -> str:
        moment = time.time() if now is None else now
        session_id = secrets.token_urlsafe(32)
        with self._lock:
            self._prune(moment)
            while len(self._sessions) >= self.max_sessions:
                oldest = min(self._sessions, key=self._sessions.get)
                del self._sessions[oldest]
            self._sessions[session_id] = moment + self.ttl_seconds
        return session_id

    def valid(self, session_id: str, now: float | None = None) -> bool:
        if not session_id or len(session_id) > 128:
            return False
        moment = time.time() if now is None else now
        with self._lock:
            expiry = self._sessions.get(session_id)
            if expiry is None:
                return False
            if expiry <= moment:
                del self._sessions[session_id]
                return False
            return True

    def revoke(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def _prune(self, now: float) -> None:
        expired = [sid for sid, expiry in self._sessions.items()
                   if expiry <= now]
        for sid in expired:
            del self._sessions[sid]


class _LoginThrottle:
    """Per-IP failed-login lockout, in-memory and bounded.

    After ``max_failures`` failures an IP is locked for
    ``lockout_seconds`` (monotonic clock, so wall-clock changes do
    not shorten it); a success clears the IP.  At most
    ``max_entries`` IPs are tracked -- expired entries are pruned
    and the oldest are evicted -- so the table cannot grow without
    bound under a distributed guessing attempt.
    """

    def __init__(self, max_failures: int = LOGIN_MAX_FAILURES,
                 lockout_seconds: float = LOGIN_LOCKOUT_SECONDS,
                 max_entries: int = 1024) -> None:
        self.max_failures = max_failures
        self.lockout_seconds = lockout_seconds
        self.max_entries = max_entries
        self._lock = threading.Lock()
        # ip -> [failure_count, locked_until_monotonic, last_seen]
        self._entries: dict[str, list[float]] = {}

    def _prune(self, now: float) -> None:
        stale = [
            ip for ip, (_count, locked_until, last_seen)
            in self._entries.items()
            if locked_until <= now
            and now - last_seen > self.lockout_seconds
        ]
        for ip in stale:
            del self._entries[ip]
        while len(self._entries) > self.max_entries:
            oldest = min(self._entries,
                         key=lambda ip: self._entries[ip][2])
            del self._entries[oldest]

    def retry_after(self, ip: str, now: float | None = None) -> float:
        """Seconds until ``ip`` may try again; 0 when not locked."""
        moment = time.monotonic() if now is None else now
        with self._lock:
            entry = self._entries.get(ip)
            if entry is None or entry[1] <= moment:
                return 0.0
            return entry[1] - moment

    def record_failure(self, ip: str, now: float | None = None) -> None:
        moment = time.monotonic() if now is None else now
        with self._lock:
            self._prune(moment)
            entry = self._entries.get(ip)
            if entry is None:
                entry = [0, 0.0, moment]
                self._entries[ip] = entry
            if entry[1] and entry[1] <= moment:
                entry[0] = 0  # lockout served; start fresh
                entry[1] = 0.0
            entry[0] += 1
            entry[2] = moment
            if entry[0] >= self.max_failures:
                entry[1] = moment + self.lockout_seconds
            self._prune(moment)

    def record_success(self, ip: str) -> None:
        with self._lock:
            self._entries.pop(ip, None)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _e(value: Any) -> str:
    """HTML-escape any value for text or attribute context."""
    return html.escape("" if value is None else str(value), quote=True)


def _to_jsonable(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, dict):
        return {str(k): _to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if hasattr(value, "__dict__"):
        return {k: _to_jsonable(v) for k, v in vars(value).items()
                if not k.startswith("_")}
    return str(value)


def _validate_as_of(raw: str | None, field: str = "as_of") -> str:
    if raw is None or raw == "":
        return datetime.date.today().isoformat()
    # Reject lone surrogates / control characters before echoing.
    safe = "".join(
        "\ufffd" if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in raw
    )
    try:
        parsed = datetime.date.fromisoformat(raw)
    except ValueError:
        raise ValidationError(
            f"{field} must be YYYY-MM-DD, got {safe[:80]!r}")
    if parsed.isoformat() != raw or not 2000 <= parsed.year <= 2100:
        raise ValidationError(
            f"{field} must be YYYY-MM-DD, got {safe[:80]!r}")
    return raw


def _call_adaptive(func: Callable[..., Any], fields: dict[str, Any]) -> Any:
    """Call a service wrapper with the fields its signature accepts."""
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):  # pragma: no cover
        return func(**fields)
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return func(**fields)
    return func(**{k: v for k, v in fields.items() if k in params})


def _format_cents(cents: Any) -> str:
    """Display integer cents as ``1234.56`` (no currency assumed)."""
    try:
        from .domain import format_cents
    except Exception:  # pragma: no cover - domain always present
        format_cents = None
    if format_cents is not None:
        try:
            return str(format_cents(cents))
        except Exception:
            pass
    if isinstance(cents, bool) or not isinstance(cents, int):
        return str(cents)
    if cents > 10**18 or cents < -(10**18):
        # Bound-check before formatting: str() of a huge int raises
        # ValueError past Python's int-to-string limit.
        return "<amount too large to display>"
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(cents), 100)
    return f"{sign}{whole}.{fraction:02d}"


# ---------------------------------------------------------------------------
# Strict JSON field validation
# ---------------------------------------------------------------------------

# field name -> (kind, required); kind in {"str", "int", "bool", "int|null",
# "str|null"}
_MEMBER_FIELDS = {
    "name": ("str", True), "email": ("str", False),
    "phone": ("str", False), "status": ("str", False),
    "joined_on": ("str", False),
}
_PLAN_FIELDS = {
    "name": ("str", True), "duration_days": ("int", True),
    "price_cents": ("int", True), "max_checkins": ("int", False),
    "status": ("str", False),
}
_TRAINER_FIELDS = {
    "name": ("str", True), "specialty": ("str", False),
    "status": ("str", False),
}
_SUBSCRIPTION_FIELDS = {
    "member_id": ("int", True), "plan_id": ("int", True),
    "start_on": ("str", True),
}
_SESSION_FIELDS = {
    "trainer_id": ("int", True), "title": ("str", True),
    "session_on": ("str", True), "start_time": ("str", True),
    "duration_min": ("int", True), "capacity": ("int", True),
    "room": ("str", False),
}
_BOOKING_FIELDS = {
    "session_id": ("int", True), "member_id": ("int", True),
    "booked_on": ("str|null", False),
}
_CHECKIN_FIELDS = {
    "member_id": ("int", True), "checked_on": ("str", False),
    "method": ("str", False),
}
_PAYMENT_FIELDS = {
    "subscription_id": ("int", True), "amount_cents": ("int", True),
    "paid_on": ("str", True), "method": ("str", False),
    "reference": ("str", False),
}


def _check_fields(body: dict[str, Any],
                  spec: dict[str, tuple[str, bool]]) -> dict[str, Any]:
    """Validate types strictly; return only the fields that were sent."""
    unknown = sorted(set(body) - set(spec))
    if unknown:
        raise ValidationError(f"unknown field(s): {', '.join(unknown)}")
    out: dict[str, Any] = {}
    for name, (kind, required) in spec.items():
        if name not in body:
            if required:
                raise ValidationError(f"missing required field: {name}")
            continue
        value = body[name]
        if kind == "str":
            if not isinstance(value, str):
                raise ValidationError(f"{name} must be a string")
        elif kind == "int":
            if type(value) is not int:  # bool is not an int here
                raise ValidationError(f"{name} must be an integer")
        elif kind == "bool":
            if not isinstance(value, bool):
                raise ValidationError(f"{name} must be a boolean")
        elif kind == "int|null":
            if value is not None and type(value) is not int:
                raise ValidationError(f"{name} must be an integer or null")
        elif kind == "str|null":
            if value is not None and not isinstance(value, str):
                raise ValidationError(f"{name} must be a string or null")
        out[name] = value
    return out


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------

class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, store_path: Any, token: str,
                 bound_host: str,
                 login_max_failures: int = LOGIN_MAX_FAILURES,
                 login_lockout_seconds: float = LOGIN_LOCKOUT_SECONDS):
        # Resolve/open the database before binding so a bad path
        # fails fast at startup, not on the first request.
        self.store_path = store_path
        self._connection_slots = threading.BoundedSemaphore(
            MAX_CONNECTIONS
        )
        self._shared_service: Any = None
        self._shared_store: Any = None
        self._service_lock = threading.RLock()
        self._prepare_backend()
        super().__init__(address, handler)
        self.token = token
        self.gymdesk_token = token
        self.csrf_token = csrf_token_for(token)
        self.bound_host = bound_host
        self.sessions = _SessionStore()
        self.login_throttle = _LoginThrottle(
            max_failures=login_max_failures,
            lockout_seconds=login_lockout_seconds,
        )
        # Separate table for failed Bearer attempts, same limits:
        # locking one surface must not lock the other.
        self.bearer_throttle = _LoginThrottle(
            max_failures=login_max_failures,
            lockout_seconds=login_lockout_seconds,
        )

    # -- backend handling ---------------------------------------------

    def _prepare_backend(self) -> None:
        """Validate the backend; keep a shared service only if needed.

        A file path gets a fresh store per request.  ``:memory:``
        (and an already-constructed store/service object, accepted
        for embedders) keeps one shared service serialised by a
        lock, because per-request stores would see an empty database.
        """
        target = self.store_path
        if hasattr(target, "dashboard") and hasattr(target, "store"):
            self._shared_service = target
            return
        if hasattr(target, "list_members"):
            from .services import GymService

            self._shared_store = target
            self._shared_service = GymService(target)
            return
        path = os.fspath(target)  # str or path-like; TypeError otherwise
        if not isinstance(path, str) or not path:
            raise ValueError("store_path must be a non-empty path")
        self.store_path = path
        if path == ":memory:" or "mode=memory" in path:
            from .services import GymService
            from .store import Store

            self._shared_store = Store(path)
            self._shared_store.init_schema()
            self._shared_service = GymService(self._shared_store)
            return
        # Fail fast on an unwritable/missing directory and make sure
        # the schema exists before serving.
        from .store import Store

        store = Store(path)
        try:
            store.init_schema()
        finally:
            store.close()

    @contextlib.contextmanager
    def service_context(self) -> Iterator[Any]:
        """Yield a service for one request, closing its store after."""
        if self._shared_service is not None:
            with self._service_lock:
                yield self._shared_service
            return
        from .services import GymService
        from .store import Store

        store = Store(self.store_path)
        try:
            store.init_schema()
            yield GymService(store)
        finally:
            store.close()

    def process_request(self, request, client_address) -> None:
        """Serve at most MAX_CONNECTIONS connections concurrently."""
        if not self._connection_slots.acquire(blocking=False):
            body = b'{"error": "too many connections"}'
            response = (
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Content-Type: application/json; charset=utf-8\r\n"
                b"Content-Length: " + str(len(body)).encode("ascii")
                + b"\r\n"
                b"Content-Security-Policy: default-src 'self'\r\n"
                b"X-Content-Type-Options: nosniff\r\n"
                b"X-Frame-Options: DENY\r\n"
                b"Referrer-Policy: no-referrer\r\n"
                b"Cache-Control: no-store\r\n"
                b"Retry-After: 5\r\n"
                b"Connection: close\r\n\r\n" + body
            )
            with contextlib.suppress(OSError):
                request.sendall(response)
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._connection_slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_slots.release()

    def handle_error(self, request, client_address) -> None:
        # A client that times out (slow-loris), disconnects, or
        # resets the connection is routine, not a server fault:
        # close quietly instead of printing a traceback.  The
        # exception is available via sys.exc_info() here.
        exc = sys.exc_info()[1]
        if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
            return
        super().handle_error(request, client_address)

    @property
    def service(self) -> Any:
        """The shared service, when one is kept (else None).

        For a file path there is deliberately no long-lived service;
        use :meth:`service_context`.
        """
        return self._shared_service

    def server_close(self) -> None:
        super().server_close()
        if self._shared_store is not None:
            close = getattr(self._shared_store, "close", None)
            if close is not None:
                with contextlib.suppress(Exception):
                    close()
            self._shared_store = None
            self._shared_service = None


class _Server6(_Server):
    address_family = socket.AF_INET6


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"
    # StreamRequestHandler applies this as the socket timeout in
    # setup(), bounding slow request reads and stalled writes.
    timeout = HANDLER_TIMEOUT_SECONDS
    # Whether the current request's body has been fully read.
    _body_consumed = False
    # Never advertise the server/Python version in the Server header.
    server_version = ""
    sys_version = ""

    def version_string(self) -> str:
        return ""

    # -- plumbing ------------------------------------------------------

    def log_message(self, format: str, *args: Any) -> None:
        # Never log requests: URLs/headers may carry credentials.
        return

    def handle_one_request(self) -> None:
        self._body_consumed = False
        super().handle_one_request()

    def handle_expect_100(self) -> bool:
        """100-continue, with the same security headers as final replies.

        A request whose singleton headers are duplicated or whose
        Content-Length is malformed/over-long is rejected here with
        the final 400/403 instead of a 100, so the client is never
        invited to send a body we are about to refuse.
        """
        problem = self._header_problem()
        if problem is not None:
            status, message = problem
            self.close_connection = True
            with contextlib.suppress(Exception):
                self._send_error_json(status, message)
            return False
        self.send_response_only(100)
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        return True

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_PATCH(self) -> None:
        self._handle("PATCH")

    def do_DELETE(self) -> None:
        self._handle("DELETE")

    def do_HEAD(self) -> None:
        self._handle("HEAD")

    def do_OPTIONS(self) -> None:
        self._handle("OPTIONS")

    def _header_problem(self) -> tuple[int, str] | None:
        """(status, message) for duplicate/malformed singleton headers.

        Duplicate ``Content-Length``/``Host``/``Authorization``
        headers are rejected rather than silently first-wins, and a
        ``Content-Length`` that is non-numeric or has more than
        ``_MAX_CONTENT_LENGTH_DIGITS`` digits is malformed.  The
        digit count is bounded *before* any ``int()`` conversion,
        so an absurd length cannot trip Python's int-parsing limit
        and crash the handler.  Checked before routing/auth, so the
        rejection is a clean 400/403 even unauthenticated.
        """
        headers = getattr(self, "headers", None)
        if headers is None:
            return None
        for name in _SINGLETON_HEADERS:
            values = headers.get_all(name, [])
            if len(values) > 1:
                status = 403 if name == "Host" else 400
                return status, f"duplicate {name} header"
        raw_length = headers.get("Content-Length")
        if raw_length is not None:
            text = raw_length.strip()
            if not text.isdigit() \
                    or len(text) > _MAX_CONTENT_LENGTH_DIGITS:
                return 400, "invalid Content-Length"
        return None

    def _unconsumed_body(self) -> bool:
        """True when unread request-body bytes remain on the socket."""
        if self._body_consumed:
            return False
        headers = getattr(self, "headers", None)
        if headers is None:
            return False
        if headers.get("Transfer-Encoding"):
            return True
        if len(headers.get_all("Content-Length", [])) > 1:
            return True
        raw_length = headers.get("Content-Length")
        if raw_length is None:
            return False
        text = raw_length.strip()
        # A malformed or non-zero length means bytes may follow that
        # we have not read; they must not be parsed as the next
        # keep-alive request.  Zero is detected without int(), so a
        # huge digit string can never crash this check.
        return not (text.isdigit() and not text.strip("0"))

    def _send(self, status: int, body: bytes, content_type: str,
              extra: list[tuple[str, str]] | None = None) -> None:
        if self._unconsumed_body():
            # Early response before the body was read: close rather
            # than let the unread body poison keep-alive parsing.
            self.close_connection = True
        if getattr(self, "request_version", "") == "HTTP/0.9":
            # BaseHTTPRequestHandler suppresses the status line and
            # headers for HTTP/0.9 (including malformed request
            # lines, which default to it); force HTTP/1.1 so every
            # response carries its status and security headers.
            self.request_version = "HTTP/1.1"
            self.close_connection = True
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", _CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            sent = set()
            for name, value in extra or []:
                self.send_header(name, value)
                sent.add(name.lower())
            if self.close_connection and "connection" not in sent:
                self.send_header("Connection", "close")
            self.end_headers()
            if getattr(self, "command", None) != "HEAD" and body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True

    def send_error(self, code, message=None, explain=None) -> None:
        """Framework errors (bad request line, unsupported method...).

        The default implementation sends an HTML page with no
        security headers; route these through the same JSON +
        security-header path as every other response, and close the
        connection since the request body (if any) was not consumed.
        """
        self.close_connection = True
        text = message or self.responses.get(code, ("error",))[0]
        # Never echo a client-supplied method/line verbatim beyond a
        # short, sanitized fragment.
        text = "".join(
            "\ufffd" if 0xD800 <= ord(ch) <= 0xDFFF else ch
            for ch in str(text)
        )[:200]
        with contextlib.suppress(Exception):
            self._send_error_json(code, text)

    def _send_json(self, status: int, payload: Any,
                   extra: list[tuple[str, str]] | None = None) -> None:
        body = json.dumps(_to_jsonable(payload)).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", extra)

    def _send_error_json(self, status: int, message: str,
                         extra: list[tuple[str, str]] | None = None) -> None:
        self._send_json(status, {"error": message}, extra)

    def _send_html(self, status: int, page: str,
                   extra: list[tuple[str, str]] | None = None) -> None:
        # errors="replace" is defence in depth: stored text cannot
        # contain lone surrogates (domain validation rejects them),
        # but rendering must never 500 on encoding.
        self._send(status, page.encode("utf-8", "replace"),
                   "text/html; charset=utf-8", extra)

    # -- request inspection ---------------------------------------------

    def _host_ok(self) -> bool:
        if os.environ.get("GYMDESK_ALLOW_ANY_HOST") == "1":
            return True
        raw = self.headers.get("Host", "")
        if not raw or any(c in raw for c in " \t\r\n/@"):
            return False
        host = raw.strip().lower()
        if host.startswith("["):
            end = host.find("]")
            if end < 0:
                return False
            name, rest = host[1:end], host[end + 1:]
            if rest and not (rest.startswith(":") and rest[1:].isdigit()):
                return False
        elif ":" in host:
            name, _, port = host.rpartition(":")
            if not port.isdigit():
                return False
        else:
            name = host
        if name in _ALLOWED_HOSTS:
            return True
        bound = self.server.bound_host.strip().lower()
        if bound.startswith("[") and bound.endswith("]"):
            bound = bound[1:-1]
        # A wildcard bind (0.0.0.0 / ::) names no host, so it adds
        # nothing; use GYMDESK_ALLOW_ANY_HOST=1 behind a proxy.
        return bool(bound) and bound not in ("0.0.0.0", "::") \
            and name == bound

    def _session_id(self) -> str | None:
        """The session-id cookie value, or None (duplicates rejected)."""
        values = []
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == _COOKIE_NAME and value:
                values.append(value)
        if len(values) != 1:
            return None
        return values[0]

    def _auth_kind(self) -> str | None:
        """Return "bearer", "cookie", or None.  Query tokens never count.

        Bearer carries the master token; the cookie carries only a
        server-side session id (the raw master token in a cookie is
        rejected because it is not a known session id).
        """
        expected = self.server.token.encode("utf-8")
        header = self.headers.get("Authorization", "")
        scheme, _, value = header.partition(" ")
        if scheme.lower() == "bearer" and value:
            # Failed Bearer attempts are throttled per IP exactly
            # like failed logins (separate table): once locked, even
            # the correct token gets 429 until the lockout expires.
            client_ip = self.client_address[0] \
                if self.client_address else ""
            retry_after = self.server.bearer_throttle.retry_after(
                client_ip)
            if retry_after > 0:
                raise _ThrottledError(retry_after)
            if hmac.compare_digest(value.strip().encode("utf-8", "replace"), expected):
                self.server.bearer_throttle.record_success(client_ip)
                return "bearer"
            self.server.bearer_throttle.record_failure(client_ip)
            return None
        session_id = self._session_id()
        if session_id is not None and self.server.sessions.valid(session_id):
            return "cookie"
        return None

    def _csrf_ok(self, supplied: Any) -> bool:
        if not supplied or not isinstance(supplied, str):
            return False
        return hmac.compare_digest(
            supplied.encode("utf-8", "replace"),
            self.server.csrf_token.encode("utf-8"),
        )

    def _read_body(self) -> bytes:
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            raise ValidationError("chunked request bodies are not supported")
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self._body_consumed = True
            return b""
        text = raw_length.strip()
        # Bound the digit count before int(): an over-long length
        # must be a clean 400, never an int-parsing-limit crash.
        if not text.isdigit() \
                or len(text) > _MAX_CONTENT_LENGTH_DIGITS:
            self.close_connection = True
            raise ValidationError("invalid Content-Length")
        length = int(text)
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            raise ValidationError(
                f"request body exceeds {MAX_BODY_BYTES} bytes"
            )
        body = self.rfile.read(length) if length else b""
        if len(body) != length:
            self.close_connection = True
            raise ValidationError("request body was truncated")
        self._body_consumed = True
        return body

    def _content_type(self) -> str:
        return self.headers.get("Content-Type", "").split(";")[0].strip().lower()

    def _read_json_object(self) -> dict[str, Any]:
        if self._content_type() != "application/json":
            raise ValidationError("Content-Type must be application/json")
        raw = self._read_body()
        if not raw:
            raise ValidationError("request body must be a JSON object")
        return _parse_json_bytes(raw)

    def _read_form(self) -> dict[str, str]:
        raw = self._read_body()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ValidationError("form body must be UTF-8")
        try:
            parsed = parse_qs(text, keep_blank_values=True, max_num_fields=50)
        except ValueError:
            raise ValidationError("form body has too many fields")
        form: dict[str, str] = {}
        for key, values in parsed.items():
            if len(values) != 1:
                raise ValidationError(f"duplicate field: {key}")
            form[key] = values[0]
        return form

    # -- main dispatch ---------------------------------------------------

    def _handle(self, method: str) -> None:
        try:
            self._dispatch(method)
        except ValidationError as exc:
            self._send_error_json(400, str(exc))
        except _AuthError as exc:
            self._send_error_json(
                401, str(exc) or "authentication required",
                [("WWW-Authenticate", "Bearer")],
            )
        except _ThrottledError as exc:
            self._send_error_json(
                429, str(exc),
                [("WWW-Authenticate", "Bearer"),
                 ("Retry-After",
                  str(max(1, int(exc.retry_after + 0.999))))],
            )
        except NotFoundError as exc:
            self._send_error_json(404, str(exc))
        except (ConflictError, StateError) as exc:
            self._send_error_json(409, str(exc))
        except GymDeskError as exc:
            self._send_error_json(400, str(exc))
        except UnicodeError:
            # Unencodable client text (lone surrogates) is a client
            # error, never a 500.
            self._send_error_json(
                400, "request text must be valid Unicode")
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:  # never leak a traceback to the client
            print(f"gymdesk web: internal error ({type(exc).__name__})",
                  file=sys.stderr)
            self._send_error_json(500, "internal error")

    def _dispatch(self, method: str) -> None:
        problem = self._header_problem()
        if problem is not None:
            status, message = problem
            self.close_connection = True
            self._send_error_json(status, message)
            return
        if not self._host_ok():
            self.close_connection = True
            self._send_error_json(403, "host not allowed")
            return
        split = urlsplit(self.path)
        path = split.path
        query = parse_qs(split.query, keep_blank_values=True)
        known = path in _GET_ROUTES or path in _POST_ROUTES
        if not known:
            # Authenticate first so route existence is not probed freely.
            if self._auth_kind() is None:
                raise _AuthError("authentication required")
            self._send_error_json(404, "not found")
            return
        if method == "GET" and path not in _GET_ROUTES:
            self._method_not_allowed("POST")
            return
        if method == "POST" and path not in _POST_ROUTES:
            self._method_not_allowed("GET")
            return
        if method not in ("GET", "POST"):
            allowed = "GET" if path in _GET_ROUTES else "POST"
            self._method_not_allowed(allowed)
            return
        if path == "/login" and method == "GET":
            self._send_html(200, _login_page(""))
            return
        if path == "/login":
            self._login()
            return
        auth = self._auth_kind()
        if auth is None:
            if path == "/" and method == "GET":
                self._send_html(401, _login_page(""),
                                [("WWW-Authenticate", "Bearer")])
                return
            raise _AuthError("authentication required")
        if method == "GET":
            self._dispatch_get(path, query, auth)
        else:
            self._dispatch_post(path, auth)

    def _method_not_allowed(self, allowed: str) -> None:
        self._send_error_json(405, "method not allowed",
                              [("Allow", allowed)])

    # -- query helpers -----------------------------------------------------

    @staticmethod
    def _query_one(query: dict[str, list[str]], name: str) -> str | None:
        values = query.get(name)
        if values is None:
            return None
        if len(values) != 1:
            raise ValidationError(f"{name} must be given at most once")
        return values[0]

    def _check_query(self, query: dict[str, list[str]],
                     allowed: set[str]) -> None:
        unknown = sorted(set(query) - allowed)
        if unknown:
            raise ValidationError(
                f"unknown query parameter(s): {', '.join(unknown)}")

    def _as_of_from(self, query: dict[str, list[str]]) -> str:
        self._check_query(query, {"as_of"})
        return _validate_as_of(self._query_one(query, "as_of"))

    def _status_filter(self, query: dict[str, list[str]],
                       allowed: set[str]) -> str | None:
        raw = self._query_one(query, "status")
        if raw is None or raw == "":
            return None
        if raw not in allowed:
            raise ValidationError(
                f"status must be one of {', '.join(sorted(allowed))}")
        return raw

    def _id_filter(self, query: dict[str, list[str]],
                   name: str) -> int | None:
        raw = self._query_one(query, name)
        if raw is None or raw == "":
            return None
        if not _ID_QUERY_RE.match(raw) or int(raw) < 1:
            raise ValidationError(f"{name} must be a positive integer")
        return int(raw)

    def _within_days(self, query: dict[str, list[str]]) -> int:
        raw = self._query_one(query, "within_days")
        if raw is None or raw == "":
            return 30
        if not _ID_QUERY_RE.match(raw) or not 0 <= int(raw) <= 3650:
            raise ValidationError(
                "within_days must be an integer between 0 and 3650")
        return int(raw)

    # -- login / logout ----------------------------------------------------

    def _cookie_header(self, session_id: str | None = None
                       ) -> tuple[str, str]:
        # Secure only when the operator says TLS is in front
        # (GYMDESK_COOKIE_SECURE=1); on plain loopback HTTP a
        # Secure cookie would simply never be sent back.
        secure = ("; Secure"
                  if os.environ.get("GYMDESK_COOKIE_SECURE") == "1"
                  else "")
        if session_id is None:
            value = (f"{_COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; "
                     f"SameSite=Strict{secure}")
        else:
            value = (f"{_COOKIE_NAME}={session_id}; Path=/; "
                     f"Max-Age={SESSION_TTL_SECONDS}; HttpOnly; "
                     f"SameSite=Strict{secure}")
        return ("Set-Cookie", value)

    def _login(self) -> None:
        is_json = self._content_type() == "application/json"
        if is_json:
            body = self._read_json_object()
            unknown = sorted(set(body) - {"token"})
            if unknown:
                raise ValidationError(
                    f"unknown field(s): {', '.join(unknown)}")
            supplied = body.get("token")
            if not isinstance(supplied, str):
                raise ValidationError("token must be a string")
        elif self._content_type() in (
            "application/x-www-form-urlencoded", ""
        ):
            form = self._read_form()
            supplied = form.get("token", "")
        else:
            raise ValidationError("unsupported Content-Type for login")
        client_ip = self.client_address[0] if self.client_address else ""
        retry_after = self.server.login_throttle.retry_after(client_ip)
        if retry_after > 0:
            headers = [("Retry-After", str(max(1, int(retry_after + 0.999))))]
            if is_json:
                self._send_error_json(
                    429,
                    "too many failed login attempts; try again later",
                    headers,
                )
            else:
                self._send_html(
                    429,
                    _login_page(
                        "Too many failed login attempts; "
                        "try again later."),
                    headers,
                )
            return
        if not hmac.compare_digest(
            supplied.encode("utf-8", "replace"),
            self.server.token.encode("utf-8")
        ):
            self.server.login_throttle.record_failure(client_ip)
            if is_json:
                raise _AuthError("invalid token")
            self._send_html(401, _login_page("Invalid token."))
            return
        self.server.login_throttle.record_success(client_ip)
        session_id = self.server.sessions.create()
        headers = [self._cookie_header(session_id),
                   ("X-CSRF-Token", self.server.csrf_token)]
        if is_json:
            self._send_json(
                200, {"ok": True, "csrf_token": self.server.csrf_token},
                headers,
            )
        else:
            self._send(303, b"", "text/html; charset=utf-8",
                       headers + [("Location", "/")])

    def _logout(self, auth: str) -> None:
        is_json = self._content_type() == "application/json"
        supplied = self.headers.get("X-CSRF-Token")
        if is_json:
            raw = self._read_body()
            if raw:
                body = _parse_json_bytes(raw)
                supplied = supplied or body.get("csrf_token")
        elif self._content_type() in (
            "application/x-www-form-urlencoded", ""
        ):
            form = self._read_form()
            supplied = supplied or form.get("csrf_token")
        if auth == "cookie" and not self._csrf_ok(supplied):
            self._send_error_json(403, "CSRF token required or invalid")
            return
        session_id = self._session_id()
        if session_id is not None:
            self.server.sessions.revoke(session_id)
        headers = [self._cookie_header(None)]
        if is_json:
            self._send_json(200, {"ok": True}, headers)
        else:
            self._send(303, b"", "text/html; charset=utf-8",
                       headers + [("Location", "/")])

    # -- GET routes ----------------------------------------------------------

    def _dispatch_get(self, path: str, query: dict[str, list[str]],
                      auth: str) -> None:
        with self.server.service_context() as service:
            store = getattr(service, "store", None)
            if path == "/":
                as_of = self._as_of_from(query)
                page = _dashboard_page(
                    service, as_of,
                    self.server.csrf_token if auth == "cookie" else "",
                )
                self._send_html(200, page)
            elif path == "/api/dashboard":
                as_of = self._as_of_from(query)
                self._send_json(200, service.dashboard(as_of))
            elif path == "/api/arrears":
                as_of = self._as_of_from(query)
                self._send_json(200, {"as_of": as_of,
                                      "arrears": service.arrears(as_of)})
            elif path == "/api/expiring":
                self._check_query(query, {"as_of", "within_days"})
                as_of = _validate_as_of(self._query_one(query, "as_of"))
                within_days = self._within_days(query)
                self._send_json(200, {
                    "as_of": as_of,
                    "within_days": within_days,
                    "expiring": service.expiring(as_of, within_days),
                })
            elif path == "/api/members":
                self._check_query(query, {"status"})
                status = self._status_filter(query, _ACTIVE_STATUSES)
                rows = store.list_members(status=status)
                self._send_json(200, {"members": _to_jsonable(rows)})
            elif path == "/api/plans":
                self._check_query(query, {"status"})
                status = self._status_filter(query, _ACTIVE_STATUSES)
                rows = store.list_plans(status=status)
                self._send_json(200, {"plans": _to_jsonable(rows)})
            elif path == "/api/trainers":
                self._check_query(query, {"status"})
                status = self._status_filter(query, _ACTIVE_STATUSES)
                rows = store.list_trainers(status=status)
                self._send_json(200, {"trainers": _to_jsonable(rows)})
            elif path == "/api/subscriptions":
                self._check_query(query, {"member_id", "status"})
                rows = store.list_subscriptions(
                    member_id=self._id_filter(query, "member_id"),
                    status=self._status_filter(
                        query, _SUBSCRIPTION_STATUSES),
                )
                self._send_json(
                    200, {"subscriptions": _to_jsonable(rows)})
            elif path == "/api/sessions":
                self._check_query(query, {"trainer_id", "session_on"})
                session_on = self._query_one(query, "session_on")
                if session_on == "":
                    session_on = None
                elif session_on is not None:
                    session_on = _validate_as_of(session_on, "session_on")
                rows = store.list_sessions(
                    trainer_id=self._id_filter(query, "trainer_id"),
                    session_on=session_on,
                )
                self._send_json(200, {"sessions": _to_jsonable(rows)})
            else:  # pragma: no cover - dispatch guarantees a known route
                self._send_error_json(404, "not found")

    # -- POST routes ---------------------------------------------------------

    def _dispatch_post(self, path: str, auth: str) -> None:
        if path == "/logout":
            self._logout(auth)
            return
        body = self._read_json_object()
        if auth == "cookie":
            supplied = self.headers.get("X-CSRF-Token") or body.pop(
                "csrf_token", None)
            if not self._csrf_ok(supplied):
                self._send_error_json(
                    403, "CSRF token required or invalid")
                return
        else:
            body.pop("csrf_token", None)
        with self.server.service_context() as service:
            created = self._create(path, service, body)
        self._send_json(201, _to_jsonable(created))

    def _create(self, path: str, service: Any, body: dict[str, Any]) -> Any:
        store = getattr(service, "store", None)
        today = datetime.date.today().isoformat()
        if path == "/api/members":
            fields = _check_fields(body, _MEMBER_FIELDS)
            wanted_status = _wanted_status(
                fields, _ACTIVE_STATUSES, "active")
            fields.setdefault("email", "")
            fields.setdefault("phone", "")
            fields.setdefault("joined_on", today)
            with _atomic_store(store):
                created = _call_adaptive(service.create_member, fields)
                return self._apply_status(
                    store, created, wanted_status,
                    "set_member_status", "get_member")
        if path == "/api/plans":
            fields = _check_fields(body, _PLAN_FIELDS)
            wanted_status = _wanted_status(
                fields, _ACTIVE_STATUSES, "active")
            fields.setdefault("max_checkins", 0)
            with _atomic_store(store):
                created = _call_adaptive(service.create_plan, fields)
                return self._apply_status(
                    store, created, wanted_status,
                    "set_plan_status", "get_plan")
        if path == "/api/trainers":
            fields = _check_fields(body, _TRAINER_FIELDS)
            wanted_status = _wanted_status(
                fields, _ACTIVE_STATUSES, "active")
            fields.setdefault("specialty", "")
            with _atomic_store(store):
                created = _call_adaptive(service.create_trainer, fields)
                return self._apply_status(
                    store, created, wanted_status,
                    "set_trainer_status", "get_trainer")
        if path == "/api/subscriptions":
            fields = _check_fields(body, _SUBSCRIPTION_FIELDS)
            return _call_adaptive(service.create_subscription, fields)
        if path == "/api/sessions":
            fields = _check_fields(body, _SESSION_FIELDS)
            fields.setdefault("room", "")
            return _call_adaptive(service.create_session, fields)
        if path == "/api/bookings":
            fields = _check_fields(body, _BOOKING_FIELDS)
            # booked_on omitted/null -> the service defaults it to
            # the session date.
            fields.setdefault("booked_on", None)
            return _call_adaptive(service.book_class, fields)
        if path == "/api/checkins":
            fields = _check_fields(body, _CHECKIN_FIELDS)
            fields.setdefault("checked_on", today)
            fields.setdefault("method", "manual")
            return _call_adaptive(service.check_in, fields)
        if path == "/api/payments":
            fields = _check_fields(body, _PAYMENT_FIELDS)
            fields.setdefault("method", "card")
            fields.setdefault("reference", "")
            return _call_adaptive(service.record_payment, fields)
        raise NotFoundError("not found")  # pragma: no cover

    @staticmethod
    def _apply_status(store: Any, created: Any, wanted_status: str,
                      setter_name: str, getter_name: str) -> Any:
        if getattr(created, "status", None) == wanted_status:
            return created
        setter = getattr(store, setter_name, None)
        if setter is None:
            raise ValidationError(
                f"cannot apply status {wanted_status!r}: "
                "service has no store")
        updated = setter(created.id, wanted_status)
        if updated is not None:
            return updated
        getter = getattr(store, getter_name, None)
        return getter(created.id) if getter is not None else created


def _atomic_store(store: Any):
    """Store transaction spanning create + status application."""
    transaction = getattr(store, "transaction", None)
    if callable(transaction):
        return transaction()
    return contextlib.nullcontext()


def _wanted_status(fields: dict[str, Any], allowed: set[str],
                   default: str) -> str:
    """Validate a create-time status *before* anything is written.

    Validating only when applying the status after creation would
    leave the created row behind on failure, and a client retry
    would duplicate it.
    """
    wanted = fields.pop("status", default)
    if wanted not in allowed:
        raise ValidationError(
            f"status must be one of {', '.join(sorted(allowed))}")
    return wanted


def _reject_surrogates(value: Any) -> None:
    """Reject lone surrogates anywhere in a parsed JSON value.

    ``json.loads`` happily produces them from ``\\ud800`` escapes;
    they cannot be encoded as UTF-8, so they must fail here with a
    400 instead of exploding at the database or response boundary.
    """
    if isinstance(value, str):
        if any(0xD800 <= ord(ch) <= 0xDFFF for ch in value):
            raise ValidationError(
                "request text must not contain lone surrogate "
                "characters")
    elif isinstance(value, dict):
        for key, item in value.items():
            _reject_surrogates(key)
            _reject_surrogates(item)
    elif isinstance(value, list):
        for item in value:
            _reject_surrogates(item)


def _parse_json_bytes(raw: bytes) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValidationError("request body must be UTF-8")

    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for key, value in pairs:
            if key in obj:
                raise ValidationError(f"duplicate field: {key}")
            obj[key] = value
        return obj

    def no_constants(name: str) -> Any:
        raise ValidationError(f"invalid JSON constant: {name}")

    try:
        parsed = json.loads(
            text,
            object_pairs_hook=no_duplicates,
            parse_constant=no_constants,
        )
    except ValidationError:
        raise
    except (ValueError, RecursionError):
        raise ValidationError("request body is not valid JSON")
    if not isinstance(parsed, dict):
        raise ValidationError("request body must be a JSON object")
    _reject_surrogates(parsed)
    return parsed


# ---------------------------------------------------------------------------
# HTML pages (everything escaped, no JavaScript)
# ---------------------------------------------------------------------------

def _page(title: str, body: str) -> str:
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{_e(title)}</title></head>"
        f"<body>{body}</body></html>\n"
    )


def _login_page(message: str) -> str:
    error = f'<p class="error">{_e(message)}</p>' if message else ""
    return _page(
        "GymDesk Pro - sign in",
        "<h1>GymDesk Pro</h1>"
        "<p>Enter the access token to continue. The token is sent "
        "only to this local server; it is exchanged for a server-side "
        "session held in an HttpOnly cookie.</p>"
        f"{error}"
        '<form method="post" action="/login">'
        '<label>Access token '
        '<input type="password" name="token" autocomplete="off" required>'
        "</label> "
        '<button type="submit">Sign in</button></form>',
    )


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    if not rows:
        return '<p class="muted">None yet.</p>'
    head = "".join(f"<th>{_e(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{_e(cell)}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return (f"<table><thead><tr>{head}</tr></thead>"
            f"<tbody>{body}</tbody></table>")


_MAX_DASHBOARD_ROWS = 100


def _dashboard_page(service: Any, as_of: str, csrf: str) -> str:
    dashboard = service.dashboard(as_of)
    if not isinstance(dashboard, dict):
        dashboard = {"dashboard": dashboard}
    rows: list[list[Any]] = []
    counts = dashboard.get("counts")
    if isinstance(counts, dict):
        for key in sorted(counts):
            rows.append([f"count: {key}", counts[key]])
    for key in sorted(dashboard):
        if key == "counts":
            continue
        value = dashboard[key]
        if isinstance(value, (dict, list)):
            value = json.dumps(_to_jsonable(value), sort_keys=True)
        elif key.endswith("_cents"):
            value = _format_cents(value)
        rows.append([key, value])
    summary = _table(["Metric", "Value"], rows)

    store = getattr(service, "store", None)
    members_html = plans_html = trainers_html = sessions_html = ""
    if store is not None:
        members = store.list_members()[:_MAX_DASHBOARD_ROWS]
        members_html = _table(
            ["ID", "Name", "Email", "Phone", "Status", "Joined"],
            [[m.id, m.name, m.email, m.phone, m.status, m.joined_on]
             for m in members],
        )
        plans = store.list_plans()[:_MAX_DASHBOARD_ROWS]
        plans_html = _table(
            ["ID", "Name", "Days", "Price", "Max check-ins", "Status"],
            [[plan.id, plan.name, plan.duration_days,
              _format_cents(plan.price_cents),
              plan.max_checkins or "unlimited", plan.status]
             for plan in plans],
        )
        trainers = store.list_trainers()[:_MAX_DASHBOARD_ROWS]
        trainers_html = _table(
            ["ID", "Name", "Specialty", "Status"],
            [[trainer.id, trainer.name, trainer.specialty, trainer.status]
             for trainer in trainers],
        )
        sessions = store.list_sessions(session_on=as_of)[
            :_MAX_DASHBOARD_ROWS]
        sessions_html = _table(
            ["ID", "Title", "Time", "Minutes", "Capacity", "Room"],
            [[s.id, s.title, s.start_time, s.duration_min, s.capacity,
              s.room] for s in sessions],
        )

    logout = ""
    if csrf:
        logout = (
            '<form method="post" action="/logout">'
            f'<input type="hidden" name="csrf_token" value="{_e(csrf)}">'
            '<button type="submit">Sign out</button></form>'
        )
    return _page(
        "GymDesk Pro - dashboard",
        "<h1>GymDesk Pro</h1>"
        f'<p class="muted">Dashboard as of {_e(as_of)}. '
        "Generated locally; no data leaves this machine. "
        "Money amounts are shown without a currency symbol.</p>"
        f"<h2>Summary</h2>{summary}"
        f"<h2>Members</h2>{members_html}"
        f"<h2>Plans</h2>{plans_html}"
        f"<h2>Trainers</h2>{trainers_html}"
        f"<h2>Sessions on {_e(as_of)}</h2>{sessions_html}"
        f"{logout}",
    )


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------

def make_server(store_path: Any, host: str = "127.0.0.1", port: int = 8765,
                token: str | None = None,
                login_max_failures: int = LOGIN_MAX_FAILURES,
                login_lockout_seconds: float = LOGIN_LOCKOUT_SECONDS,
                ) -> ThreadingHTTPServer:
    """Create (but do not start) the GymDesk Pro HTTP server.

    ``store_path`` is the SQLite database path (created with its
    schema if needed).  A token is always required for access.
    When ``token`` is None a fresh one is generated and exposed as
    ``server.token`` so the caller can show it to the operator
    exactly once -- but only for a loopback bind: a non-loopback
    bind without an explicit token fails closed with ``ValueError``
    instead of serving with a generated token nobody chose.  The
    token is never printed or logged by this function.
    """
    if not isinstance(host, str) or not host.strip():
        raise ValueError("host must be a non-empty string")
    if isinstance(port, bool) or not isinstance(port, int) \
            or not 0 <= port <= 65535:
        raise ValueError("port must be an integer between 0 and 65535")
    if isinstance(login_max_failures, bool) \
            or not isinstance(login_max_failures, int) \
            or login_max_failures < 1:
        raise ValueError("login_max_failures must be a positive integer")
    if isinstance(login_lockout_seconds, bool) \
            or not isinstance(login_lockout_seconds, (int, float)) \
            or not 0 <= login_lockout_seconds <= 86400:
        raise ValueError(
            "login_lockout_seconds must be between 0 and 86400")
    if token is None and not is_loopback_host(host):
        raise ValueError(
            "a token is required when binding a non-loopback host; "
            "set GYMDESK_TOKEN")
    resolved_token = (secrets.token_urlsafe(32) if token is None
                      else validate_token(token))
    server_class = _Server6 if ":" in host else _Server
    return server_class(
        (host, port), _Handler, store_path, resolved_token, host,
        login_max_failures=login_max_failures,
        login_lockout_seconds=login_lockout_seconds,
    )


def serve(store_path: Any, host: str = "127.0.0.1", port: int = 8765,
          token: str | None = None) -> None:
    """Serve until interrupted (Ctrl+C).

    When ``token`` is None (loopback binds only) a token is
    generated and printed once to stderr so the operator can sign
    in; it is never printed again.
    """
    server = make_server(store_path, host=host, port=port, token=token)
    if token is None:
        print(f"GymDesk Pro access token: {server.token}",
              file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
