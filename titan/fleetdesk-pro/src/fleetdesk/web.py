"""Local token-authenticated web UI and JSON API for FleetDesk Pro.

Routes::

    GET  /                  dashboard HTML
    GET  /api/dashboard     dashboard JSON   (?today=YYYY-MM-DD)
    GET  /api/vehicles      {"vehicles": [...]}
    GET  /api/due           {"today": ..., "due": [...]}  (?today=...)
    POST /api/vehicles      create a vehicle        -> 201 vehicle JSON
    POST /api/fuel          record a fuel log       -> 201 fuel JSON
    POST /api/maintenance   record maintenance      -> 201 record JSON
    POST /api/expenses      record an expense       -> 201 expense JSON
    GET  /reports/due.md    due/overdue Markdown report (?today=...)
    POST /login             exchange the token for a cookie
    POST /logout            clear the cookie

Security model (standard library only):

- A token is always required: 16-512 characters from the
  cookie-safe set ``[A-Za-z0-9._~-]``.  When ``token`` is None one
  is generated with :func:`secrets.token_urlsafe` -- but only for a
  loopback bind; a non-loopback bind without an explicit token
  fails closed.  The master token is accepted only via
  ``Authorization: Bearer <token>`` -- never in the URL query
  string -- compared with :func:`hmac.compare_digest`, and never
  logged (request logging is disabled entirely).
- ``POST /login`` exchanges the master token for a derived,
  expiring session cookie (12 hours): the cookie value is
  ``v1.<expiry>.<HMAC>`` keyed by the master token, never the
  master token itself, so a leaked cookie cannot be replayed as a
  Bearer token and stops working at expiry.  The cookie is
  HttpOnly, SameSite=Strict, and carries ``Secure`` when
  ``FLEETDESK_COOKIE_SECURE=1`` (set that behind TLS).  Logout
  clears the browser cookie only; sessions are stateless, so a
  copied session value remains valid until it expires -- rotate
  the master token to revoke immediately.
- Failed logins are throttled per client IP (in-memory, bounded):
  after 5 failures the IP is locked out for 60 seconds (HTTP 429
  with ``Retry-After``), even for the correct token; a successful
  login resets the counter.
- The ``Host`` header must be ``127.0.0.1``, ``localhost`` or
  ``[::1]`` (optional port), unless the environment variable
  ``FLEETDESK_ALLOW_ANY_HOST=1`` is set.  This blocks DNS-rebinding
  style access from other origins.
- Cookie-authenticated POSTs require a CSRF token equal to the
  HMAC-SHA256 of the master token, sent as the ``X-CSRF-Token``
  header or a ``csrf_token`` form/JSON field.  Bearer-authenticated
  POSTs are exempt (they are not ambient credentials).  The CSRF
  token is returned by ``POST /login`` (JSON field and
  ``X-CSRF-Token`` response header) and embedded in HTML forms.
- Every response carries ``X-Content-Type-Options: nosniff``,
  ``Cache-Control: no-store`` and a restrictive
  ``Content-Security-Policy``.  All HTML output is escaped with
  :func:`html.escape`; there is no JavaScript at all.
- JSON request bodies are bounded to 64 KB, must be a single JSON
  object with no duplicate keys, and fields are type-checked
  strictly (``bool`` is not an ``int``, strings are never coerced to
  numbers, unknown fields are rejected).
- Errors are ``{"error": message}`` with status mapping:
  ValidationError 400, AuthError 401, CSRF/host failures 403,
  NotFoundError 404, ConflictError/StateError 409.

POST bodies for fuel/maintenance/expenses identify the vehicle by
``vehicle_id`` (integer) or ``plate`` (string); if both are given
they must agree.  Creation goes through the service layer so all
domain rules apply.
"""

from __future__ import annotations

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
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from .errors import (
    AuthError,
    ConflictError,
    FleetDeskError,
    NotFoundError,
    StateError,
    ValidationError,
)

__all__ = [
    "make_server", "serve", "csrf_token_for", "validate_token",
    "is_loopback_host", "MAX_BODY_BYTES", "SESSION_TTL_SECONDS",
]

MAX_BODY_BYTES = 64 * 1024
#: Session-cookie lifetime: 12 hours from login.
SESSION_TTL_SECONDS = 12 * 60 * 60
#: Failed logins per IP before lockout, and the lockout length.
LOGIN_MAX_FAILURES = 5
LOGIN_LOCKOUT_SECONDS = 60
_COOKIE_NAME = "fleetdesk_token"
_CSRF_CONTEXT = b"fleetdesk-csrf-v1"
_SESSION_CONTEXT = b"fleetdesk-session-v1."
_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}
_CSP = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'"
_TOKEN_RE = re.compile(r"^[A-Za-z0-9._~-]{16,512}$")

_GET_ROUTES = {"/", "/api/dashboard", "/api/vehicles", "/api/due",
               "/reports/due.md"}
_POST_ROUTES = {"/api/vehicles", "/api/fuel", "/api/maintenance",
                "/api/expenses", "/login", "/logout"}


def csrf_token_for(token: str) -> str:
    """Return the CSRF token bound to the master token (HMAC-SHA256).

    Derived from the master token, not from any one session value,
    so it is stable across logins and the dashboard form can embed
    it for any cookie session; knowing it reveals neither the
    master token nor a session value.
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


def _session_value(token: str, expiry: int) -> str:
    """Derived session-cookie value for ``expiry`` (unix seconds).

    ``v1.<expiry>.<hex HMAC>`` keyed by the master token: the
    cookie never contains the master token, and tampering with the
    expiry invalidates the signature.
    """
    signature = hmac.new(
        token.encode("utf-8"),
        _SESSION_CONTEXT + str(expiry).encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    return f"v1.{expiry}.{signature}"


def _session_valid(token: str, value: str, now: float | None = None) -> bool:
    """Verify a session-cookie value against the master token."""
    parts = value.split(".")
    if len(parts) != 3 or parts[0] != "v1":
        return False
    expiry_text, signature = parts[1], parts[2]
    if not expiry_text.isdigit() or len(expiry_text) > 12:
        return False
    expiry = int(expiry_text)
    if expiry <= (time.time() if now is None else now):
        return False
    expected = _session_value(token, expiry).rpartition(".")[2]
    return hmac.compare_digest(
        signature.encode("utf-8"), expected.encode("utf-8"))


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


def _validate_today(raw: str | None) -> str:
    if raw is None or raw == "":
        return datetime.date.today().isoformat()
    try:
        parsed = datetime.date.fromisoformat(raw)
    except ValueError:
        raise ValidationError(
            f"today must be YYYY-MM-DD, got {raw[:80]!r}")
    if parsed.isoformat() != raw or not 2000 <= parsed.year <= 2100:
        raise ValidationError(
            f"today must be YYYY-MM-DD, got {raw[:80]!r}")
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


# ---------------------------------------------------------------------------
# Strict JSON field validation
# ---------------------------------------------------------------------------

# field name -> (kind, required); kind in {"str", "int", "bool", "int|null"}
_VEHICLE_FIELDS = {
    "plate": ("str", True), "make": ("str", True), "model": ("str", True),
    "year": ("int", True), "fuel_type": ("str", False),
    "status": ("str", False), "odometer_km": ("int", False),
    "purchase_date": ("str", False), "purchase_cents": ("int", False),
    "notes": ("str", False),
}
_FUEL_FIELDS = {
    "vehicle_id": ("int", False), "plate": ("str", False),
    "date": ("str", True), "odometer_km": ("int", True),
    "volume_ml": ("int", True), "cost_cents": ("int", True),
    "driver_id": ("int|null", False), "full_tank": ("bool", False),
    "notes": ("str", False),
}
_MAINTENANCE_FIELDS = {
    "vehicle_id": ("int", False), "plate": ("str", False),
    "date": ("str", True), "odometer_km": ("int", True),
    "kind": ("str", True), "cost_cents": ("int", True),
    "plan_id": ("int|null", False), "vendor": ("str", False),
    "notes": ("str", False),
}
_EXPENSE_FIELDS = {
    "vehicle_id": ("int", False), "plate": ("str", False),
    "date": ("str", True), "category": ("str", True),
    "amount_cents": ("int", True), "vendor": ("str", False),
    "notes": ("str", False),
}


def _check_fields(body: dict[str, Any], spec: dict[str, tuple[str, bool]]) -> dict[str, Any]:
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
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValidationError(f"{name} must be an integer")
        elif kind == "bool":
            if not isinstance(value, bool):
                raise ValidationError(f"{name} must be a boolean")
        elif kind == "int|null":
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int)
            ):
                raise ValidationError(f"{name} must be an integer or null")
        out[name] = value
    return out


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------

class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, service, token: str,
                 login_max_failures: int = LOGIN_MAX_FAILURES,
                 login_lockout_seconds: float = LOGIN_LOCKOUT_SECONDS):
        super().__init__(address, handler)
        self.service = service
        self.token = token
        self.fleetdesk_token = token
        self.csrf_token = csrf_token_for(token)
        self.login_throttle = _LoginThrottle(
            max_failures=login_max_failures,
            lockout_seconds=login_lockout_seconds,
        )


class _Server6(_Server):
    address_family = socket.AF_INET6


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"
    # Never advertise the server/Python version in the Server header.
    server_version = ""
    sys_version = ""

    def version_string(self) -> str:
        return ""

    # -- plumbing ------------------------------------------------------

    def log_message(self, format: str, *args: Any) -> None:
        # Never log requests: URLs/headers may carry credentials.
        return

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

    def _send(self, status: int, body: bytes, content_type: str,
              extra: list[tuple[str, str]] | None = None) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", _CSP)
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            for name, value in extra or []:
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD" and body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _send_json(self, status: int, payload: Any,
                   extra: list[tuple[str, str]] | None = None) -> None:
        body = json.dumps(_to_jsonable(payload)).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", extra)

    def _send_error_json(self, status: int, message: str,
                         extra: list[tuple[str, str]] | None = None) -> None:
        self._send_json(status, {"error": message}, extra)

    def _send_html(self, status: int, page: str,
                   extra: list[tuple[str, str]] | None = None) -> None:
        self._send(status, page.encode("utf-8"),
                   "text/html; charset=utf-8", extra)

    # -- request inspection ---------------------------------------------

    def _host_ok(self) -> bool:
        if os.environ.get("FLEETDESK_ALLOW_ANY_HOST") == "1":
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
        return name in _ALLOWED_HOSTS

    def _auth_kind(self) -> str | None:
        """Return "bearer", "cookie", or None.  Query tokens never count.

        Bearer carries the master token; the cookie carries only a
        derived, expiring session value (the raw master token in a
        cookie is rejected).
        """
        expected = self.server.token.encode("utf-8")
        header = self.headers.get("Authorization", "")
        scheme, _, value = header.partition(" ")
        if scheme.lower() == "bearer" and value:
            if hmac.compare_digest(value.strip().encode("utf-8"), expected):
                return "bearer"
            return None
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == _COOKIE_NAME and value:
                if _session_valid(self.server.token, value):
                    return "cookie"
                return None
        return None

    def _csrf_ok(self, supplied: str | None) -> bool:
        if not supplied or not isinstance(supplied, str):
            return False
        return hmac.compare_digest(
            supplied.encode("utf-8"),
            self.server.csrf_token.encode("utf-8"),
        )

    def _read_body(self) -> bytes:
        if self.headers.get("Transfer-Encoding"):
            raise ValidationError("chunked request bodies are not supported")
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return b""
        if not raw_length.strip().isdigit():
            raise ValidationError("invalid Content-Length")
        length = int(raw_length)
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            raise ValidationError(
                f"request body exceeds {MAX_BODY_BYTES} bytes"
            )
        body = self.rfile.read(length) if length else b""
        if len(body) != length:
            raise ValidationError("request body was truncated")
        return body

    def _content_type(self) -> str:
        return self.headers.get("Content-Type", "").split(";")[0].strip().lower()

    def _read_json_object(self) -> dict[str, Any]:
        if self._content_type() != "application/json":
            raise ValidationError("Content-Type must be application/json")
        raw = self._read_body()
        if not raw:
            raise ValidationError("request body must be a JSON object")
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
        return parsed

    def _read_form(self) -> dict[str, str]:
        raw = self._read_body()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ValidationError("form body must be UTF-8")
        parsed = parse_qs(text, keep_blank_values=True, max_num_fields=50)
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
        except AuthError as exc:
            self._send_error_json(
                401, str(exc) or "authentication required",
                [("WWW-Authenticate", "Bearer")],
            )
        except NotFoundError as exc:
            self._send_error_json(404, str(exc))
        except (ConflictError, StateError) as exc:
            self._send_error_json(409, str(exc))
        except FleetDeskError as exc:
            self._send_error_json(400, str(exc))
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:  # never leak a traceback to the client
            print(f"fleetdesk web: internal error ({type(exc).__name__})",
                  file=sys.stderr)
            self._send_error_json(500, "internal error")

    def _dispatch(self, method: str) -> None:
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
                raise AuthError("authentication required")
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
        if path == "/login":
            self._login()
            return
        auth = self._auth_kind()
        if auth is None:
            if path == "/" and method == "GET":
                self._send_html(401, _login_page(""),
                                [("WWW-Authenticate", "Bearer")])
                return
            raise AuthError("authentication required")
        if method == "GET":
            self._dispatch_get(path, query, auth)
        else:
            self._dispatch_post(path, auth)

    def _method_not_allowed(self, allowed: str) -> None:
        self._send_error_json(405, "method not allowed",
                              [("Allow", allowed)])

    def _today_from(self, query: dict[str, list[str]]) -> str:
        values = query.get("today")
        if values is not None and len(values) != 1:
            raise ValidationError("today must be given at most once")
        return _validate_today(values[0] if values else None)

    # -- login / logout ----------------------------------------------------

    def _cookie_header(self, clear: bool = False) -> tuple[str, str]:
        # Secure only when the operator says TLS is in front
        # (FLEETDESK_COOKIE_SECURE=1); on plain loopback HTTP a
        # Secure cookie would simply never be sent back.
        secure = ("; Secure"
                  if os.environ.get("FLEETDESK_COOKIE_SECURE") == "1"
                  else "")
        if clear:
            # Logout clears the browser cookie only; the stateless
            # session value itself stays valid until expiry.
            value = (f"{_COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; "
                     f"SameSite=Strict{secure}")
        else:
            expiry = int(time.time()) + SESSION_TTL_SECONDS
            session = _session_value(self.server.token, expiry)
            value = (f"{_COOKIE_NAME}={session}; Path=/; "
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
            supplied.encode("utf-8"), self.server.token.encode("utf-8")
        ):
            self.server.login_throttle.record_failure(client_ip)
            if is_json:
                raise AuthError("invalid token")
            self._send_html(401, _login_page("Invalid token."))
            return
        self.server.login_throttle.record_success(client_ip)
        headers = [self._cookie_header(),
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
        headers = [self._cookie_header(clear=True)]
        if is_json:
            self._send_json(200, {"ok": True}, headers)
        else:
            self._send(303, b"", "text/html; charset=utf-8",
                       headers + [("Location", "/")])

    # -- GET routes ----------------------------------------------------------

    def _dispatch_get(self, path: str, query: dict[str, list[str]],
                      auth: str) -> None:
        service = self.server.service
        if path == "/api/vehicles":
            store = getattr(service, "store", None)
            if store is None:
                raise FleetDeskError("vehicle listing is unavailable")
            vehicles = [_to_jsonable(v) for v in store.list_vehicles()]
            self._send_json(200, {"vehicles": vehicles})
            return
        today = self._today_from(query)
        if path == "/":
            self._send_html(200, _dashboard_page(
                service, today,
                self.server.csrf_token if auth == "cookie" else "",
            ))
        elif path == "/api/dashboard":
            self._send_json(200, service.dashboard(today))
        elif path == "/api/due":
            self._send_json(200, {"today": today,
                                  "due": service.due_report(today)})
        elif path == "/reports/due.md":
            text = _due_markdown(service, today)
            self._send(
                200, text.encode("utf-8"),
                "text/markdown; charset=utf-8",
                [("Content-Disposition",
                  'inline; filename="due.md"')],
            )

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
        service = self.server.service
        if path == "/api/vehicles":
            fields = _check_fields(body, _VEHICLE_FIELDS)
            created = self._create_vehicle(service, fields)
        elif path == "/api/fuel":
            fields = _check_fields(body, _FUEL_FIELDS)
            fields["vehicle_id"] = self._resolve_vehicle(service, fields)
            created = _call_adaptive(service.record_fuel, fields)
        elif path == "/api/maintenance":
            fields = _check_fields(body, _MAINTENANCE_FIELDS)
            fields["vehicle_id"] = self._resolve_vehicle(service, fields)
            created = _call_adaptive(service.record_maintenance, fields)
        elif path == "/api/expenses":
            fields = _check_fields(body, _EXPENSE_FIELDS)
            fields["vehicle_id"] = self._resolve_vehicle(service, fields)
            record = getattr(service, "record_expense", None)
            if record is None:  # pragma: no cover - defensive fallback
                store = getattr(service, "store", None)
                if store is None:
                    raise FleetDeskError("expenses are unavailable")
                record = store.add_expense
            created = _call_adaptive(record, fields)
        else:  # pragma: no cover - dispatch guarantees a known route
            self._send_error_json(404, "not found")
            return
        self._send_json(201, _to_jsonable(created))

    def _create_vehicle(self, service: Any, fields: dict[str, Any]) -> Any:
        wanted_status = fields.get("status")
        create = getattr(service, "create_vehicle", None)
        if create is None:  # pragma: no cover - defensive fallback
            store = getattr(service, "store", None)
            if store is None:
                raise FleetDeskError("vehicle creation is unavailable")
            create = store.add_vehicle
        vehicle = _call_adaptive(create, fields)
        if wanted_status and getattr(vehicle, "status", None) != wanted_status:
            store = getattr(service, "store", None)
            setter = getattr(store, "set_vehicle_status", None)
            if setter is None:
                raise ValidationError(
                    "cannot apply vehicle status: service has no store")
            vehicle = setter(vehicle.id, wanted_status) or vehicle
            # set_vehicle_status may return None; re-read for the reply.
            getter = getattr(store, "get_vehicle", None)
            if getter is not None:
                vehicle = getter(vehicle.id)
        return vehicle

    def _resolve_vehicle(self, service: Any, fields: dict[str, Any]) -> int:
        vehicle_id = fields.pop("vehicle_id", None)
        plate = fields.pop("plate", None)
        if vehicle_id is None and plate is None:
            raise ValidationError("vehicle_id or plate is required")
        if plate is not None:
            store = getattr(service, "store", None)
            getter = getattr(store, "get_vehicle_by_plate", None)
            if getter is None:
                raise ValidationError(
                    "cannot resolve vehicle plate: service has no store")
            found = getter(plate)  # NotFoundError -> 404
            if vehicle_id is not None and vehicle_id != found.id:
                raise ValidationError(
                    "vehicle_id and plate refer to different vehicles")
            vehicle_id = found.id
        return vehicle_id


def _parse_json_bytes(raw: bytes) -> dict[str, Any]:
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ValidationError("request body is not valid JSON")
    if not isinstance(parsed, dict):
        raise ValidationError("request body must be a JSON object")
    return parsed


# ---------------------------------------------------------------------------
# HTML pages (everything escaped, no JavaScript)
# ---------------------------------------------------------------------------

_STYLE = (
    "body{font-family:system-ui,sans-serif;margin:2rem auto;max-width:56rem;"
    "padding:0 1rem;line-height:1.45}table{border-collapse:collapse;"
    "width:100%}th,td{border:1px solid #999;padding:.35rem .5rem;"
    "text-align:left}.muted{color:#555}.error{color:#b00020}"
    "input,button{font:inherit;padding:.4rem}"
)


def _page(title: str, body: str) -> str:
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{_e(title)}</title><style>{_STYLE}</style></head>"
        f"<body>{body}</body></html>\n"
    )


def _login_page(message: str) -> str:
    error = f'<p class="error">{_e(message)}</p>' if message else ""
    return _page(
        "FleetDesk Pro - sign in",
        "<h1>FleetDesk Pro</h1>"
        "<p>Enter the access token to continue. The token is sent "
        "only to this local server; it is exchanged for a derived, "
        "expiring HttpOnly session cookie.</p>"
        f"{error}"
        '<form method="post" action="/login">'
        '<label>Access token '
        '<input type="password" name="token" autocomplete="off" required>'
        "</label> "
        '<button type="submit">Sign in</button></form>',
    )


def _dashboard_page(service: Any, today: str, csrf: str) -> str:
    dashboard = service.dashboard(today)
    if not isinstance(dashboard, dict):
        dashboard = {"dashboard": dashboard}
    counts = dashboard.get("counts")
    rows = []
    if isinstance(counts, dict):
        for key in sorted(counts):
            rows.append(
                f"<tr><th>{_e(key)}</th><td>{_e(counts[key])}</td></tr>")
    for key in sorted(dashboard):
        if key == "counts":
            continue
        value = dashboard[key]
        if isinstance(value, (dict, list)):
            value = json.dumps(_to_jsonable(value), sort_keys=True)
        rows.append(f"<tr><th>{_e(key)}</th><td>{_e(value)}</td></tr>")
    stats = (
        "<table><tbody>" + "".join(rows) + "</tbody></table>"
        if rows else '<p class="muted">No dashboard data yet.</p>'
    )

    store = getattr(service, "store", None)
    vehicle_rows = []
    if store is not None:
        for v in store.list_vehicles():
            vehicle_rows.append(
                "<tr>"
                f"<td>{_e(getattr(v, 'plate', ''))}</td>"
                f"<td>{_e(getattr(v, 'make', ''))} "
                f"{_e(getattr(v, 'model', ''))}</td>"
                f"<td>{_e(getattr(v, 'year', ''))}</td>"
                f"<td>{_e(getattr(v, 'status', ''))}</td>"
                f"<td>{_e(getattr(v, 'odometer_km', ''))}</td>"
                f"<td>{_e(getattr(v, 'notes', ''))}</td>"
                "</tr>"
            )
    vehicles = (
        "<table><thead><tr><th>Plate</th><th>Vehicle</th><th>Year</th>"
        "<th>Status</th><th>Odometer (km)</th><th>Notes</th></tr></thead>"
        "<tbody>" + "".join(vehicle_rows) + "</tbody></table>"
        if vehicle_rows
        else '<p class="muted">No vehicles yet.</p>'
    )

    due_rows = []
    for entry in service.due_report(today):
        if not isinstance(entry, dict):
            continue
        due_rows.append(
            "<tr>"
            f"<td>{_e(entry.get('plate', ''))}</td>"
            f"<td>{_e(entry.get('kind', ''))}</td>"
            f"<td>{_e(entry.get('status', ''))}</td>"
            f"<td>{_e(entry.get('due_date', ''))}</td>"
            f"<td>{_e(entry.get('due_km', ''))}</td>"
            "</tr>"
        )
    due = (
        "<table><thead><tr><th>Plate</th><th>Plan</th><th>Status</th>"
        "<th>Due date</th><th>Due km</th></tr></thead><tbody>"
        + "".join(due_rows) + "</tbody></table>"
        if due_rows
        else '<p class="muted">No maintenance plans are due.</p>'
    )

    logout = ""
    if csrf:
        logout = (
            '<form method="post" action="/logout">'
            f'<input type="hidden" name="csrf_token" value="{_e(csrf)}">'
            '<button type="submit">Sign out</button></form>'
        )
    return _page(
        "FleetDesk Pro - dashboard",
        "<h1>FleetDesk Pro</h1>"
        f'<p class="muted">Dashboard for {_e(today)}. '
        "Generated locally; no data leaves this machine.</p>"
        f"<h2>Summary</h2>{stats}"
        f"<h2>Vehicles</h2>{vehicles}"
        f"<h2>Maintenance due</h2>{due}"
        f"{logout}",
    )


def _due_markdown(service: Any, today: str) -> str:
    """Use reports.due_report_md when available; else a safe fallback."""
    try:
        from .reports import due_report_md
    except Exception:
        due_report_md = None
    if due_report_md is not None:
        return due_report_md(service, today)

    def cell(value: Any) -> str:
        text = "" if value is None else str(value)
        return (text.replace("\\", "\\\\").replace("|", "\\|")
                .replace("<", "&lt;").replace(">", "&gt;")
                .replace("\r", " ").replace("\n", " "))

    lines = [
        "# FleetDesk Pro - maintenance due",
        "",
        f"Generated locally on {today}. No data was sent anywhere.",
        "",
        "| Plate | Plan | Status | Due date | Due km |",
        "| --- | --- | --- | --- | --- |",
    ]
    for entry in service.due_report(today):
        if not isinstance(entry, dict):
            continue
        lines.append(
            "| " + " | ".join(cell(entry.get(k, "")) for k in
                              ("plate", "kind", "status", "due_date",
                               "due_km")) + " |"
        )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------

def _validate_token(token: Any) -> str:
    if token is None:
        return secrets.token_urlsafe(24)
    return validate_token(token)


def make_server(service: Any, host: str = "127.0.0.1", port: int = 8765,
                token: str | None = None,
                login_max_failures: int = LOGIN_MAX_FAILURES,
                login_lockout_seconds: float = LOGIN_LOCKOUT_SECONDS,
                ) -> ThreadingHTTPServer:
    """Create (but do not start) the FleetDesk Pro HTTP server.

    A token is always required for access.  When ``token`` is None a
    fresh one is generated and exposed as ``server.token`` so the
    caller can show it to the operator exactly once -- but only for
    a loopback bind: a non-loopback bind without an explicit token
    fails closed with ``ValueError`` instead of serving with a
    generated token nobody chose.  The token is never printed or
    logged by this module.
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
            "set FLEETDESK_TOKEN")
    resolved_token = _validate_token(token)
    server_class = _Server6 if ":" in host else _Server
    return server_class(
        (host, port), _Handler, service, resolved_token,
        login_max_failures=login_max_failures,
        login_lockout_seconds=login_lockout_seconds,
    )


def serve(service: Any, host: str = "127.0.0.1", port: int = 8765,
          token: str | None = None) -> None:
    """Serve until interrupted (Ctrl+C)."""
    server = make_server(service, host=host, port=port, token=token)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
