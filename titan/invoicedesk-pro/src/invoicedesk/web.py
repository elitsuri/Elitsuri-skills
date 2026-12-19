"""Web interface for InvoiceDesk Pro (standard library only).

Security rules implemented here, all mandatory per the SPEC:

* a token of at least 16 characters is required or the server refuses
  to start; authentication is ``Authorization: Bearer <token>`` or a
  login form that sets a random session cookie (``HttpOnly``,
  ``SameSite=Strict``, rotated on login, 12 hour expiry).  All token
  and CSRF comparisons are constant-time.  The token never appears in
  URLs, links, pages, or logs (request logging is disabled).
* per-IP throttling with an exponential delay after failures, for
  both the login form and failed ``Bearer`` tokens (separate buckets;
  the throttle check, credential comparison, and failure recording
  happen atomically under one lock);
* a capped number of handler threads (excess connections get 503) and
  a read timeout on every connection, so a slowloris client that
  trickles a partial request is dropped instead of holding a thread;
* separate caps for anonymous and authenticated sessions, so flooding
  the login page can never evict an authenticated session;
* any response sent before the request body has been fully read
  closes the connection (``Connection: close``), so unread body bytes
  can never be parsed as the next request on a keep-alive connection
  (request desync / smuggling);
* a CSRF token on every POST form, including the login form (a
  pre-login anonymous session carries it, and login rotates it);
* a ``Host`` header allowlist in every mode: ``127.0.0.1``,
  ``localhost``, ``[::1]``, plus the bound host when it is not a
  wildcard address; anything else is 403;
* a 256 KiB request-body cap, strict ``Content-Length`` handling
  (missing on POST -> 411, invalid/negative -> 400), GET/POST only
  (405 otherwise);
* HTML escaping of every dynamic value and security headers on every
  response; errors are friendly English pages with no tracebacks.

Pages: ``/`` dashboard, ``/clients``, ``/items``, ``/documents``
(filter by kind), ``/documents/<id>``, ``/reports``, ``/login``,
``/logout``.  Mutations are POST + CSRF + redirect-after-POST.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import re
import secrets
import socket
import threading
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .domain import CatalogItem, Client, LineInput
from .errors import (
    ConflictError,
    InvalidTransitionError,
    InvoiceDeskError,
    NotFoundError,
    ValidationError,
)
from .services import InvoiceService

try:  # reports is a sibling module; fall back to a local formatter.
    from .reports import aging_report, dunning_report, format_money
except Exception:  # pragma: no cover - only during parallel builds
    aging_report = None  # type: ignore[assignment]
    dunning_report = None  # type: ignore[assignment]

    def format_money(cents: int, currency: str) -> str:  # type: ignore[no-redef]
        sign = "-" if cents < 0 else ""
        cents = abs(cents)
        return f"{sign}{currency} {cents // 100:,}.{cents % 100:02d}"


__all__ = ["make_server", "serve", "MIN_TOKEN_LENGTH", "MAX_BODY_BYTES"]

MIN_TOKEN_LENGTH = 16
MAX_BODY_BYTES = 256 * 1024  # 256 KiB
SESSION_COOKIE = "invoicedesk_session"
SESSION_TTL_SECONDS = 12 * 60 * 60
DEFAULT_MAX_THREADS = 32
#: Seconds a connection may stall while sending its request.
DEFAULT_REQUEST_TIMEOUT = 10.0
#: Session caps, kept separate so anonymous flooding cannot evict
#: authenticated sessions.
DEFAULT_MAX_ANONYMOUS_SESSIONS = 1000
DEFAULT_MAX_AUTHENTICATED_SESSIONS = 10000
_MAX_ID = 2**63 - 1
_WILDCARD_HOSTS = frozenset({"", "0.0.0.0", "::", "[::]", "*"})
_ALWAYS_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_INT_RE = re.compile(r"^-?\d+$")
_DOCUMENT_KINDS = ("quote", "invoice", "credit_note")
_PAYMENT_METHODS = ("cash", "card", "bank_transfer", "check", "other")

_SECURITY_HEADERS = (
    ("Content-Security-Policy", "default-src 'self'"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Cache-Control", "no-store"),
)


def _esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _today() -> str:
    return date.today().isoformat()


class _Session:
    __slots__ = ("csrf_token", "authenticated", "expires_at")

    def __init__(self, authenticated: bool) -> None:
        self.csrf_token = secrets.token_urlsafe(32)
        self.authenticated = authenticated
        self.expires_at = time.time() + SESSION_TTL_SECONDS


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address,
        handler_class,
        *,
        store,
        token,
        max_threads,
        request_timeout=DEFAULT_REQUEST_TIMEOUT,
        max_anonymous_sessions=DEFAULT_MAX_ANONYMOUS_SESSIONS,
        max_authenticated_sessions=DEFAULT_MAX_AUTHENTICATED_SESSIONS,
        secure_cookies=False,
    ):
        self.store = store
        self.service = InvoiceService(store)
        self.token = token
        self.request_timeout = request_timeout
        self.max_anonymous_sessions = max_anonymous_sessions
        self.max_authenticated_sessions = max_authenticated_sessions
        self.secure_cookies = secure_cookies
        self.sessions: dict[str, _Session] = {}
        self.sessions_lock = threading.Lock()
        # ip -> [failure_count, next_allowed_monotonic]; login-form
        # and Bearer failures are throttled in separate buckets so
        # one channel cannot lock out the other.
        self.login_attempts: dict[str, list] = {}
        self.bearer_attempts: dict[str, list] = {}
        self.login_lock = threading.Lock()
        self._thread_slots = threading.BoundedSemaphore(max_threads)
        bound_host = str(address[0]).strip().lower()
        allowed = set(_ALWAYS_ALLOWED_HOSTS)
        if bound_host not in _WILDCARD_HOSTS:
            allowed.add(bound_host.strip("[]"))
        self.allowed_hosts = frozenset(allowed)
        super().__init__(address, handler_class)

    def handle_error(self, request, client_address):
        # A stalled/timed-out or reset connection is routine (see the
        # read timeout); never print a traceback for it.
        pass

    # -- capped handler threads -------------------------------------------
    def process_request(self, request, client_address):
        if not self._thread_slots.acquire(blocking=False):
            try:
                body = b"Service busy. Please try again shortly."
                lines = [
                    "HTTP/1.1 503 Service Unavailable",
                    "Content-Type: text/plain; charset=utf-8",
                    f"Content-Length: {len(body)}",
                    "Retry-After: 1",
                    "Connection: close",
                ]
                lines += [f"{name}: {value}" for name, value in _SECURITY_HEADERS]
                request.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body)
            except OSError:
                pass
            finally:
                try:
                    request.shutdown(2)
                except OSError:
                    pass
                request.close()
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._thread_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._thread_slots.release()

    # -- sessions ----------------------------------------------------------
    def create_session(self, authenticated: bool) -> tuple[str, _Session]:
        session_id = secrets.token_urlsafe(32)
        session = _Session(authenticated)
        with self.sessions_lock:
            self._prune_sessions_locked(authenticated)
            self.sessions[session_id] = session
        return session_id, session

    def get_session(self, session_id: str | None) -> _Session | None:
        if not session_id:
            return None
        with self.sessions_lock:
            session = self.sessions.get(session_id)
            if session is None:
                return None
            if session.expires_at <= time.time():
                del self.sessions[session_id]
                return None
            return session

    def drop_session(self, session_id: str | None) -> None:
        if session_id:
            with self.sessions_lock:
                self.sessions.pop(session_id, None)

    def _prune_sessions_locked(self, authenticated: bool) -> None:
        now = time.time()
        expired = [sid for sid, s in self.sessions.items() if s.expires_at <= now]
        for sid in expired:
            del self.sessions[sid]
        # Separate hard caps per session class: creating anonymous
        # sessions can only evict other anonymous sessions, never an
        # authenticated one (and vice versa), while total memory
        # stays bounded.
        cap = (
            self.max_authenticated_sessions
            if authenticated
            else self.max_anonymous_sessions
        )
        same_class = [
            sid
            for sid, s in self.sessions.items()
            if s.authenticated == authenticated
        ]
        while len(same_class) >= cap:
            del self.sessions[same_class.pop(0)]

    # -- credential throttling ----------------------------------------------
    def _verify_credential(self, attempts: dict, ip: str, presented: str):
        """Atomically check the throttle, verify, and record the outcome.

        Returns ``(outcome, retry_after)`` where outcome is ``"ok"``,
        ``"bad"`` (wrong credential; retry_after is the delay now in
        force), or ``"throttled"`` (still inside a previous delay --
        the credential is not even compared).  Holding the lock across
        check + compare + record means concurrent guesses cannot all
        slip past the check before any failure is recorded.
        """
        with self.login_lock:
            now = time.monotonic()
            entry = attempts.get(ip)
            if entry is not None and entry[1] > now:
                return "throttled", entry[1] - now
            if hmac.compare_digest(
                presented.encode("utf-8"), self.token.encode("utf-8")
            ):
                attempts.pop(ip, None)
                return "ok", 0.0
            if len(attempts) >= 10000:
                stale = [k for k, v in attempts.items() if v[1] <= now]
                for key in stale:
                    del attempts[key]
                while len(attempts) >= 10000:
                    attempts.pop(next(iter(attempts)))
            failures = (entry[0] if entry else 0) + 1
            # 0.5s, 1s, 2s, 4s, ... capped at 60s.
            delay = min(0.5 * (2 ** (failures - 1)), 60.0)
            attempts[ip] = [failures, now + delay]
            return "bad", delay

    def verify_login(self, ip: str, presented: str):
        """Verify a login-form token under the login throttle."""
        return self._verify_credential(self.login_attempts, ip, presented)

    def verify_bearer(self, ip: str, presented: str):
        """Verify a Bearer token under the Bearer throttle."""
        return self._verify_credential(self.bearer_attempts, ip, presented)


class _ServerV6(_Server):
    """IPv6 variant: ``ThreadingHTTPServer`` defaults to AF_INET."""

    address_family = socket.AF_INET6


def make_server(
    store,
    host: str,
    port: int,
    token: str,
    *,
    max_threads: int = DEFAULT_MAX_THREADS,
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
    max_anonymous_sessions: int = DEFAULT_MAX_ANONYMOUS_SESSIONS,
    max_authenticated_sessions: int = DEFAULT_MAX_AUTHENTICATED_SESSIONS,
    secure_cookies: bool = False,
) -> ThreadingHTTPServer:
    """Create (but do not start) the web server.

    Raises ``ValueError`` if the token is missing or shorter than 16
    characters: the server refuses to start unauthenticated.
    ``host`` may be an IPv4 or IPv6 literal (``"127.0.0.1"``,
    ``"::1"``, ``"::"``) or a hostname.  ``request_timeout`` bounds
    how long a connection may stall while sending its request.
    ``secure_cookies`` adds the ``Secure`` attribute to session
    cookies; enable it only behind a TLS reverse proxy, because a
    browser will not send a Secure cookie over plain HTTP (the
    default keeps loopback HTTP login working).  The
    ``X-Forwarded-Proto`` header is deliberately not trusted for
    this: a direct client could spoof it.
    """
    if not isinstance(token, str) or len(token) < MIN_TOKEN_LENGTH:
        raise ValueError(
            f"A token of at least {MIN_TOKEN_LENGTH} characters is required."
        )
    if not isinstance(max_threads, int) or isinstance(max_threads, bool) \
            or max_threads < 1:
        raise ValueError("max_threads must be at least 1.")
    if not isinstance(request_timeout, (int, float)) or isinstance(
        request_timeout, bool
    ) or not 0 < request_timeout < float("inf"):
        raise ValueError("request_timeout must be a positive number.")
    for cap in (max_anonymous_sessions, max_authenticated_sessions):
        if not isinstance(cap, int) or isinstance(cap, bool) or cap < 1:
            raise ValueError("session caps must be at least 1.")
    host_text = str(host).strip()
    bare_host = host_text[1:-1] if host_text.startswith("[") and host_text.endswith("]") else host_text
    server_class = _ServerV6 if ":" in bare_host else _Server
    return server_class(
        (bare_host, port),
        _Handler,
        store=store,
        token=token,
        max_threads=max_threads,
        request_timeout=float(request_timeout),
        max_anonymous_sessions=max_anonymous_sessions,
        max_authenticated_sessions=max_authenticated_sessions,
        secure_cookies=bool(secure_cookies),
    )


def serve(store, host: str, port: int, token: str, **kwargs) -> None:
    """Serve forever (until interrupted).  Extra keyword arguments
    are forwarded to :func:`make_server`."""
    server = make_server(store, host, port, token, **kwargs)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"
    server_version = "InvoiceDeskPro"
    sys_version = ""

    def setup(self):
        super().setup()
        # Slowloris guard: a connection that stalls mid-request is
        # dropped after the server's read timeout instead of holding
        # a handler thread indefinitely.
        self.connection.settimeout(self.server.request_timeout)
        self._body_consumed = False

    # Never log requests: URLs and headers must not leak anywhere.
    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        pass

    def log_error(self, format, *args):  # noqa: A002 - stdlib signature
        pass

    def send_error(self, code, message=None, explain=None):
        # Base-class errors (malformed request line, over-long URI,
        # ...) get the same security headers as every other response,
        # a generic body that echoes nothing from the request, and a
        # closed connection: the request body state is unknown, so
        # unread bytes must never be parsed as a next request.
        self.close_connection = True
        # A one-word request line leaves request_version at HTTP/0.9,
        # which would suppress the status line and all headers.
        if getattr(self, "request_version", "") == "HTTP/0.9":
            self.request_version = "HTTP/1.1"
        body = b"Bad request."
        try:
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            for name, value in _SECURITY_HEADERS:
                self.send_header(name, value)
            self.end_headers()
            if getattr(self, "command", None) != "HEAD":
                self.wfile.write(body)
        except OSError:
            self.close_connection = True

    # -- method dispatch -----------------------------------------------------
    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def _method_not_allowed(self):
        # The body (if any) is never read for a rejected method, so
        # _send_html closes the connection rather than letting the
        # unread bytes be parsed as the next request.
        self._body_consumed = False
        self._send_html(
            405,
            self._page("Method not allowed", "<p>Only GET and POST are supported.</p>", authenticated=False),
            extra_headers=[("Allow", "GET, POST")],
            head_only=(self.command == "HEAD"),
        )

    do_PUT = _method_not_allowed
    do_DELETE = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_HEAD = _method_not_allowed
    do_OPTIONS = _method_not_allowed
    do_TRACE = _method_not_allowed
    do_CONNECT = _method_not_allowed

    def __getattr__(self, name):
        # Any other HTTP method (FOO, PROPFIND, ...) is also 405,
        # never the base class's default 501.
        if name.startswith("do_"):
            return self._method_not_allowed
        raise AttributeError(name)

    # -- plumbing --------------------------------------------------------------
    def _handle(self, method: str) -> None:
        self._body_consumed = False
        try:
            if not self._host_allowed():
                self._send_error_page(403, "This host is not allowed.")
                return
            body = self._read_body(method)
            if body is None:
                return  # an error response was already sent
            split = urlsplit(self.path)
            path = unquote(split.path)
            if len(path) > 1 and path.endswith("/"):
                path = path.rstrip("/") or "/"
            query = parse_qs(split.query, keep_blank_values=True)
            if method == "GET":
                self._route_get(path, query)
            else:
                self._route_post(path, body)
        except OSError:
            # Includes read timeouts (slowloris), resets, broken pipes.
            self.close_connection = True
        except Exception:
            # Friendly page, never a traceback.
            try:
                self._send_error_page(500, "Something went wrong. Please try again.")
            except Exception:
                self.close_connection = True

    def _host_allowed(self) -> bool:
        values = self.headers.get_all("Host") or []
        if len(values) != 1:
            return False
        host = values[0].strip().lower()
        if not host or any(ch in host for ch in " \t\r\n/@\\"):
            return False
        if host.startswith("["):
            closing = host.find("]")
            if closing == -1:
                return False
            name, rest = host[1:closing], host[closing + 1:]
            if rest and not (rest.startswith(":") and rest[1:].isdigit()):
                return False
        elif ":" in host:
            name, _, port = host.rpartition(":")
            if not port.isdigit() or ":" in name:
                return False
        else:
            name = host
        return name in self.server.allowed_hosts

    def _read_body(self, method: str) -> bytes | None:
        if self.headers.get("Transfer-Encoding") is not None:
            self._send_error_page(400, "Unsupported transfer encoding.")
            return None
        lengths = self.headers.get_all("Content-Length") or []
        if method == "POST" and not lengths:
            self._send_error_page(411, "A Content-Length header is required.")
            return None
        if len(lengths) > 1:
            self._send_error_page(400, "Invalid Content-Length header.")
            return None
        if not lengths:
            self._body_consumed = True
            return b""
        raw = lengths[0].strip()
        if not raw.isdigit():
            self._send_error_page(400, "Invalid Content-Length header.")
            return None
        length = int(raw)
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            self._send_error_page(413, "Request body is too large.")
            return None
        if length == 0:
            self._body_consumed = True
            return b""
        data = self.rfile.read(length)
        if len(data) != length:
            self.close_connection = True
            self._send_error_page(400, "Request body was incomplete.")
            return None
        self._body_consumed = True
        return data

    def _send_html(self, status: int, body: str, *, extra_headers=None, head_only: bool = False) -> None:
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        if not getattr(self, "_body_consumed", False):
            # Responding before the request body was fully read
            # (rejected method, bad Host, bad Content-Length, ...):
            # close the connection so the unread bytes cannot be
            # parsed as the next request (request desync).
            self.close_connection = True
            self.send_header("Connection", "close")
        for name, value in _SECURITY_HEADERS:
            self.send_header(name, value)
        for name, value in extra_headers or []:
            self.send_header(name, value)
        self.end_headers()
        if not head_only:
            self.wfile.write(payload)

    def _redirect(self, location: str, *, extra_headers=None) -> None:
        # Locations are always internal paths built by this module;
        # the token is never placed in a URL.
        self._send_html(
            303,
            self._page("Redirecting", f'<p><a href="{_esc(location)}">Continue</a></p>', authenticated=False),
            extra_headers=[("Location", location)] + list(extra_headers or []),
        )

    def _send_error_page(self, status: int, message: str, *, extra_headers=None) -> None:
        titles = {
            400: "Bad request",
            401: "Sign in required",
            403: "Forbidden",
            404: "Not found",
            405: "Method not allowed",
            409: "Conflict",
            411: "Length required",
            413: "Request too large",
            415: "Unsupported media type",
            429: "Too many attempts",
            500: "Server error",
            503: "Service unavailable",
        }
        title = titles.get(status, "Error")
        body = f"<p>{_esc(message)}</p><p><a href=\"/\">Back to dashboard</a></p>"
        self._send_html(status, self._page(title, body, authenticated=False), extra_headers=extra_headers)

    def _domain_error(self, exc: InvoiceDeskError) -> None:
        if isinstance(exc, NotFoundError):
            status = 404
        elif isinstance(exc, (ConflictError, InvalidTransitionError)):
            status = 409
        elif isinstance(exc, ValidationError):
            status = 400
        else:
            status = 400
        self._send_error_page(status, str(exc) or "The request could not be completed.")

    # -- authentication ---------------------------------------------------------
    def _cookie_session_id(self) -> str | None:
        header = self.headers.get("Cookie") or ""
        for part in header.split(";"):
            name, sep, value = part.strip().partition("=")
            if sep and name == SESSION_COOKIE:
                return value.strip().strip('"') or None
        return None

    def _client_ip(self) -> str:
        return self.client_address[0] if self.client_address else "unknown"

    def _auth(self):
        """Return (authenticated, session_id, session, via_bearer, error).

        ``error`` is ``None`` or ``(status, retry_after)`` describing
        a failed/throttled Bearer attempt: 401 for a wrong token, 429
        while the per-IP Bearer throttle delay is in force.  An
        authenticated session takes precedence and a Bearer header
        alongside it is ignored (and not counted).
        """
        session_id = self._cookie_session_id()
        session = self.server.get_session(session_id)
        if session is not None and session.authenticated:
            return True, session_id, session, False, None
        authorization = self.headers.get("Authorization") or ""
        scheme, sep, presented = authorization.partition(" ")
        if sep and scheme.lower() == "bearer" and presented:
            outcome, retry_after = self.server.verify_bearer(
                self._client_ip(), presented
            )
            if outcome == "ok":
                return True, session_id, session, True, None
            status = 429 if outcome == "throttled" else 401
            return False, session_id, session, False, (status, retry_after)
        return False, session_id, session, False, None

    def _send_auth_error(self, error) -> None:
        status, retry_after = error
        message = (
            "Too many failed attempts. Please wait and try again."
            if status == 429
            else "Invalid credentials."
        )
        self._send_error_page(
            status,
            message,
            extra_headers=[
                ("Retry-After", str(max(1, int(retry_after + 0.999))))
            ],
        )

    def _csrf_expected(self, session: _Session | None, via_bearer: bool) -> str:
        if session is not None and session.authenticated:
            return session.csrf_token
        if via_bearer:
            # Deterministic per-token CSRF value for bearer clients;
            # it is an HMAC of the token, never the token itself.
            return hmac.new(
                self.server.token.encode("utf-8"), b"invoicedesk-csrf", hashlib.sha256
            ).hexdigest()
        return session.csrf_token if session is not None else ""

    def _csrf_ok(self, form: dict, session: _Session | None, via_bearer: bool) -> bool:
        expected = self._csrf_expected(session, via_bearer)
        presented = form.get("csrf_token", "")
        return bool(expected) and hmac.compare_digest(
            presented.encode("utf-8"), expected.encode("utf-8")
        )

    def _cookie_flags(self) -> str:
        # Secure only when the operator enabled it (TLS reverse
        # proxy); over plain loopback HTTP a Secure cookie would
        # never be sent back and login would break.
        secure = "; Secure" if self.server.secure_cookies else ""
        return f"Path=/; HttpOnly; SameSite=Strict{secure}"

    def _session_cookie_header(self, session_id: str) -> tuple[str, str]:
        return (
            "Set-Cookie",
            f"{SESSION_COOKIE}={session_id}; {self._cookie_flags()}; "
            f"Max-Age={SESSION_TTL_SECONDS}",
        )

    def _clear_cookie_header(self) -> tuple[str, str]:
        return (
            "Set-Cookie",
            f"{SESSION_COOKIE}=; {self._cookie_flags()}; Max-Age=0",
        )

    # -- rendering ---------------------------------------------------------------
    def _page(self, title: str, content: str, *, authenticated: bool, csrf_token: str = "") -> str:
        nav = ""
        if authenticated:
            nav = (
                "<nav>"
                '<a href="/">Dashboard</a> '
                '<a href="/clients">Clients</a> '
                '<a href="/items">Items</a> '
                '<a href="/documents">Documents</a> '
                '<a href="/reports">Reports</a> '
                '<form method="post" action="/logout" style="display:inline">'
                f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'
                '<button type="submit">Log out</button></form>'
                "</nav>"
            )
        return (
            "<!DOCTYPE html>\n"
            '<html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{_esc(title)} - InvoiceDesk Pro</title></head><body>"
            f"<header><h1>InvoiceDesk Pro</h1>{nav}</header>"
            f"<main><h2>{_esc(title)}</h2>{content}</main>"
            "</body></html>"
        )

    @staticmethod
    def _csrf_field(csrf_token: str) -> str:
        return f'<input type="hidden" name="csrf_token" value="{_esc(csrf_token)}">'

    @staticmethod
    def _money_map(mapping) -> str:
        if not mapping:
            return "none"
        return ", ".join(
            _esc(format_money(int(amount), str(currency)))
            for currency, amount in sorted(mapping.items())
        )

    # -- GET routes ----------------------------------------------------------------
    def _route_get(self, path: str, query: dict) -> None:
        authenticated, session_id, session, via_bearer, auth_error = self._auth()
        if auth_error is not None and auth_error[0] == 429:
            self._send_auth_error(auth_error)
            return
        if path == "/login":
            if authenticated:
                self._redirect("/")
                return
            headers = []
            if session is None:
                session_id, session = self.server.create_session(authenticated=False)
                headers.append(self._session_cookie_header(session_id))
            content = (
                '<form method="post" action="/login">'
                + self._csrf_field(session.csrf_token)
                + '<label>Access token '
                '<input type="password" name="token" autocomplete="current-password" required></label> '
                '<button type="submit">Sign in</button></form>'
            )
            self._send_html(200, self._page("Sign in", content, authenticated=False), extra_headers=headers)
            return
        if not authenticated:
            if auth_error is not None:
                self._send_auth_error(auth_error)
            elif self.headers.get("Authorization"):
                self._send_error_page(401, "Invalid credentials.")
            else:
                self._redirect("/login")
            return
        csrf = self._csrf_expected(session, via_bearer)
        try:
            if path == "/":
                self._page_dashboard(query, csrf)
            elif path == "/clients":
                self._page_clients(csrf)
            elif path == "/items":
                self._page_items(csrf)
            elif path == "/documents":
                self._page_documents(query, csrf)
            elif path.startswith("/documents/"):
                self._page_document_detail(path, csrf)
            elif path == "/reports":
                self._page_reports(csrf)
            elif path == "/logout":
                content = (
                    '<form method="post" action="/logout">'
                    + self._csrf_field(csrf)
                    + '<button type="submit">Log out</button></form>'
                )
                self._send_html(200, self._page("Log out", content, authenticated=True, csrf_token=csrf))
            else:
                self._send_error_page(404, "That page does not exist.")
        except InvoiceDeskError as exc:
            self._domain_error(exc)

    def _page_dashboard(self, query: dict, csrf: str) -> None:
        data = self.server.service.dashboard(_today())
        notice = ""
        generated = (query.get("generated") or [""])[0]
        if generated.isdigit():
            notice = f"<p>Generated {_esc(generated)} recurring draft invoice(s).</p>"
        rows = [
            ("Clients", data.get("clients", 0)),
            ("Catalog items", data.get("items", 0)),
            ("Open quotes", data.get("open_quotes", 0)),
            ("Issued invoices", data.get("issued_invoices", 0)),
            ("Drafts", data.get("draft_count", 0)),
            ("Active recurring templates", data.get("active_templates", 0)),
            ("Overdue invoices", data.get("overdue_count", 0)),
        ]
        table = "".join(
            f"<tr><th>{_esc(label)}</th><td>{_esc(value)}</td></tr>" for label, value in rows
        )
        content = (
            notice
            + f"<table>{table}</table>"
            + f"<p>Outstanding: {self._money_map(data.get('outstanding_by_currency') or {})}</p>"
            + f"<p>Overdue amount: {self._money_map(data.get('overdue_by_currency') or {})}</p>"
            + f"<p>Paid this month: {self._money_map(data.get('paid_this_month_by_currency') or {})}</p>"
            + '<form method="post" action="/generate-recurring">'
            + self._csrf_field(csrf)
            + '<button type="submit">Generate due recurring invoices</button></form>'
        )
        self._send_html(200, self._page("Dashboard", content, authenticated=True, csrf_token=csrf))

    def _page_clients(self, csrf: str) -> None:
        clients = self.server.store.list_clients()
        rows = "".join(
            "<tr>"
            f"<td>{_esc(c.id)}</td><td>{_esc(c.name)}</td><td>{_esc(c.email)}</td>"
            f"<td>{_esc(c.phone)}</td><td>{_esc(c.tax_id)}</td>"
            f"<td>{_esc(c.payment_terms_days)}</td>"
            "</tr>"
            for c in clients
        )
        content = (
            "<table><tr><th>ID</th><th>Name</th><th>Email</th><th>Phone</th>"
            f"<th>Tax ID</th><th>Terms (days)</th></tr>{rows}</table>"
            "<h3>Add client</h3>"
            '<form method="post" action="/clients">'
            + self._csrf_field(csrf)
            + '<label>Name <input name="name" required maxlength="200"></label> '
            '<label>Email <input name="email" type="email" maxlength="254"></label> '
            '<label>Phone <input name="phone" maxlength="40"></label> '
            '<label>Address <input name="address" maxlength="500"></label> '
            '<label>Tax ID <input name="tax_id" maxlength="40"></label> '
            '<label>Payment terms (days) '
            '<input name="payment_terms_days" type="number" min="0" max="365" value="30"></label> '
            '<label>Notes <input name="notes" maxlength="2000"></label> '
            '<button type="submit">Create client</button></form>'
        )
        self._send_html(200, self._page("Clients", content, authenticated=True, csrf_token=csrf))

    def _page_items(self, csrf: str) -> None:
        items = self.server.store.list_items()
        rows = "".join(
            "<tr>"
            f"<td>{_esc(i.id)}</td><td>{_esc(i.sku)}</td><td>{_esc(i.name)}</td>"
            f"<td>{_esc(i.unit_price_cents)}</td><td>{_esc(i.tax_bps)}</td>"
            f"<td>{'yes' if i.active else 'no'}</td>"
            "</tr>"
            for i in items
        )
        content = (
            "<table><tr><th>ID</th><th>SKU</th><th>Name</th>"
            f"<th>Unit price (cents)</th><th>Tax (bps)</th><th>Active</th></tr>{rows}</table>"
            "<h3>Add item</h3>"
            '<form method="post" action="/items">'
            + self._csrf_field(csrf)
            + '<label>SKU <input name="sku" required maxlength="64"></label> '
            '<label>Name <input name="name" required maxlength="200"></label> '
            '<label>Unit price (cents) '
            '<input name="unit_price_cents" type="number" min="0" required></label> '
            '<label>Tax (bps) <input name="tax_bps" type="number" min="0" max="10000" value="0"></label> '
            '<label>Active <input name="active" type="checkbox" checked></label> '
            '<button type="submit">Create item</button></form>'
        )
        self._send_html(200, self._page("Items", content, authenticated=True, csrf_token=csrf))

    def _page_documents(self, query: dict, csrf: str) -> None:
        kind = (query.get("kind") or [""])[0]
        if kind and kind not in _DOCUMENT_KINDS:
            self._send_error_page(400, "Unknown document kind filter.")
            return
        documents = self.server.store.list_documents(kind=kind or None)
        today = _today()
        rows = []
        for doc in documents:
            summary = self.server.service.summary(doc.id, today)
            try:
                client_name = self.server.store.get_client(doc.client_id).name
            except InvoiceDeskError:
                client_name = ""
            rows.append(
                "<tr>"
                f'<td><a href="/documents/{_esc(doc.id)}">{_esc(doc.number or ("Draft #" + str(doc.id)))}</a></td>'
                f"<td>{_esc(doc.kind)}</td><td>{_esc(summary.derived_status)}</td>"
                f"<td>{_esc(client_name)}</td><td>{_esc(doc.issue_date)}</td>"
                f"<td>{_esc(doc.due_date)}</td>"
                f"<td>{_esc(format_money(summary.gross_cents, doc.currency))}</td>"
                f"<td>{_esc(format_money(summary.balance_cents, doc.currency))}</td>"
                "</tr>"
            )
        filter_links = " ".join(
            [f'<a href="/documents">All</a>']
            + [
                f'<a href="/documents?kind={quote(k)}">{_esc(k)}</a>'
                for k in _DOCUMENT_KINDS
            ]
        )
        client_options = "".join(
            f'<option value="{_esc(c.id)}">{_esc(c.name)}</option>'
            for c in self.server.store.list_clients()
        )
        kind_options = "".join(
            f'<option value="{k}"{" selected" if k == kind else ""}>{k}</option>'
            for k in _DOCUMENT_KINDS
        )
        content = (
            f"<p>Filter: {filter_links}</p>"
            "<table><tr><th>Number</th><th>Kind</th><th>Status</th><th>Client</th>"
            f"<th>Issued</th><th>Due</th><th>Gross</th><th>Balance</th></tr>{''.join(rows)}</table>"
            "<h3>Create document (single line)</h3>"
            '<form method="post" action="/documents">'
            + self._csrf_field(csrf)
            + f'<label>Kind <select name="kind">{kind_options}</select></label> '
            f'<label>Client <select name="client_id">{client_options}</select></label> '
            '<label>Currency <input name="currency" value="USD" maxlength="3"></label> '
            '<label>Description <input name="description" required maxlength="200"></label> '
            '<label>Quantity <input name="quantity" type="number" min="1" value="1"></label> '
            '<label>Unit price (cents) '
            '<input name="unit_price_cents" type="number" min="0" required></label> '
            '<label>Discount (bps) '
            '<input name="discount_bps" type="number" min="0" max="10000" value="0"></label> '
            '<label>Tax (bps) <input name="tax_bps" type="number" min="0" max="10000" value="0"></label> '
            '<label>Source document ID (credit notes) '
            '<input name="source_document_id" type="number" min="1"></label> '
            '<label>Notes <input name="notes" maxlength="2000"></label> '
            '<button type="submit">Create document</button></form>'
        )
        self._send_html(200, self._page("Documents", content, authenticated=True, csrf_token=csrf))

    def _page_document_detail(self, path: str, csrf: str) -> None:
        document_id = self._document_id_from_path(path)
        if document_id is None:
            self._send_error_page(404, "That document does not exist.")
            return
        summary = self.server.service.summary(document_id, _today())
        doc = summary.document
        try:
            client_name = self.server.store.get_client(doc.client_id).name
        except InvoiceDeskError:
            client_name = ""
        line_rows = "".join(
            "<tr>"
            f"<td>{_esc(line.description)}</td><td>{_esc(line.quantity)}</td>"
            f"<td>{_esc(format_money(line.unit_price_cents, doc.currency))}</td>"
            f"<td>{_esc(line.discount_bps)}</td><td>{_esc(line.tax_bps)}</td>"
            f"<td>{_esc(format_money(line.net_cents, doc.currency))}</td>"
            f"<td>{_esc(format_money(line.tax_cents, doc.currency))}</td>"
            f"<td>{_esc(format_money(line.gross_cents, doc.currency))}</td>"
            "</tr>"
            for line in summary.lines
        )
        payments = self.server.store.list_payments(document_id)
        payment_rows = "".join(
            "<tr>"
            f"<td>{_esc(p.paid_on)}</td><td>{_esc(p.method)}</td>"
            f"<td>{_esc(format_money(p.amount_cents, doc.currency))}</td>"
            f"<td>{_esc(p.reference)}</td></tr>"
            for p in payments
        )
        base = f"/documents/{document_id}"
        actions = ""
        if doc.kind == "quote" and doc.status == "draft":
            actions += self._action_form(base + "/issue", csrf, "Send quote")
        elif doc.kind == "quote" and doc.status == "sent":
            actions += self._action_form(base + "/accept", csrf, "Accept quote")
            actions += self._action_form(base + "/reject", csrf, "Reject quote")
            actions += self._action_form(base + "/convert", csrf, "Convert to invoice")
            actions += self._action_form(base + "/void", csrf, "Void quote")
        elif doc.kind == "quote" and doc.status == "accepted":
            actions += self._action_form(base + "/convert", csrf, "Convert to invoice")
        elif doc.status == "draft":
            label = "Issue invoice" if doc.kind == "invoice" else "Issue credit note"
            actions += self._action_form(base + "/issue", csrf, label)
        if doc.status == "issued":
            actions += self._action_form(base + "/void", csrf, "Void document")
        payment_form = ""
        if doc.kind == "invoice" and doc.status == "issued":
            method_options = "".join(
                f'<option value="{m}">{m}</option>' for m in _PAYMENT_METHODS
            )
            payment_form = (
                "<h3>Record payment</h3>"
                f'<form method="post" action="{base}/pay">'
                + self._csrf_field(csrf)
                + '<label>Amount (cents) '
                '<input name="amount_cents" type="number" min="1" required></label> '
                f'<label>Method <select name="method">{method_options}</select></label> '
                f'<label>Paid on <input name="paid_on" type="date" value="{_esc(_today())}"></label> '
                '<label>Reference <input name="reference" maxlength="200"></label> '
                '<button type="submit">Record payment</button></form>'
            )
        content = (
            f"<p>Number: {_esc(doc.number or '(draft)')} | Kind: {_esc(doc.kind)} | "
            f"Status: {_esc(summary.derived_status)} | Client: {_esc(client_name)} | "
            f"Currency: {_esc(doc.currency)}</p>"
            f"<p>Issue date: {_esc(doc.issue_date)} | Due date: {_esc(doc.due_date)} | "
            f"Valid until: {_esc(doc.valid_until)}</p>"
            f"<p>Notes: {_esc(doc.notes)}</p>"
            "<table><tr><th>Description</th><th>Qty</th><th>Unit price</th>"
            "<th>Discount (bps)</th><th>Tax (bps)</th><th>Net</th><th>Tax</th>"
            f"<th>Gross</th></tr>{line_rows}</table>"
            f"<p>Net: {_esc(format_money(summary.net_cents, doc.currency))} | "
            f"Tax: {_esc(format_money(summary.tax_cents, doc.currency))} | "
            f"Gross: {_esc(format_money(summary.gross_cents, doc.currency))} | "
            f"Paid: {_esc(format_money(summary.paid_cents, doc.currency))} | "
            f"Credited: {_esc(format_money(summary.credited_cents, doc.currency))} | "
            f"Balance: {_esc(format_money(summary.balance_cents, doc.currency))}</p>"
            f"{actions}{payment_form}"
            "<h3>Payments</h3>"
            "<table><tr><th>Paid on</th><th>Method</th><th>Amount</th>"
            f"<th>Reference</th></tr>{payment_rows}</table>"
        )
        title = doc.number or f"Document #{document_id}"
        self._send_html(200, self._page(title, content, authenticated=True, csrf_token=csrf))

    def _action_form(self, action: str, csrf: str, label: str) -> str:
        return (
            f'<form method="post" action="{_esc(action)}">'
            + self._csrf_field(csrf)
            + f'<button type="submit">{_esc(label)}</button></form>'
        )

    def _page_reports(self, csrf: str) -> None:
        today = _today()
        if aging_report is None or dunning_report is None:
            content = "<p>Reports are unavailable.</p>"
        else:
            content = (
                "<h3>Aging</h3><pre>"
                + _esc(aging_report(self.server.service, today))
                + "</pre><h3>Dunning</h3><pre>"
                + _esc(dunning_report(self.server.service, today))
                + "</pre>"
            )
        self._send_html(200, self._page("Reports", content, authenticated=True, csrf_token=csrf))

    @staticmethod
    def _document_id_from_path(path: str) -> int | None:
        parts = path.split("/")
        # /documents/<id> or /documents/<id>/<action>
        if len(parts) < 3 or parts[1] != "documents" or not parts[2].isdigit():
            return None
        if len(parts[2]) > 19:
            return None  # far beyond any real id; also avoids int limits
        value = int(parts[2])
        return value if 1 <= value <= _MAX_ID else None

    # -- POST routes -----------------------------------------------------------------
    def _route_post(self, path: str, body: bytes) -> None:
        content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if content_type != "application/x-www-form-urlencoded":
            self._send_error_page(415, "Forms must use application/x-www-form-urlencoded.")
            return
        try:
            parsed = parse_qs(body.decode("utf-8"), keep_blank_values=True)
        except UnicodeDecodeError:
            self._send_error_page(400, "Form data must be UTF-8.")
            return
        form: dict[str, str] = {}
        for key, values in parsed.items():
            if len(values) != 1:
                self._send_error_page(400, f"Field {key} was submitted more than once.")
                return
            form[key] = values[0]

        if path == "/login":
            self._post_login(form)
            return

        authenticated, session_id, session, via_bearer, auth_error = self._auth()
        if not authenticated:
            if auth_error is not None:
                self._send_auth_error(auth_error)
            else:
                self._send_error_page(401, "Sign in required.")
            return
        if not self._csrf_ok(form, session, via_bearer):
            self._send_error_page(403, "Invalid or missing CSRF token.")
            return
        try:
            self._dispatch_post(path, form, session_id)
        except InvoiceDeskError as exc:
            self._domain_error(exc)
        except ValueError as exc:
            self._send_error_page(400, str(exc))

    def _post_login(self, form: dict) -> None:
        _authenticated, session_id, session, _via_bearer, _err = self._auth()
        if session is None or not self._csrf_ok(form, session, False):
            self._send_error_page(403, "Invalid or missing CSRF token.")
            return
        # Check + compare + record are atomic under the throttle
        # lock, so parallel guesses cannot race past the check.
        outcome, retry_after = self.server.verify_login(
            self._client_ip(), form.get("token", "")
        )
        if outcome == "throttled":
            self._send_error_page(
                429,
                "Too many failed sign-in attempts. Please wait and try again.",
                extra_headers=[("Retry-After", str(max(1, int(retry_after + 0.999))))],
            )
            return
        if outcome == "bad":
            self._send_error_page(
                401,
                "Invalid token.",
                extra_headers=[("Retry-After", str(max(1, int(retry_after + 0.999))))],
            )
            return
        # Rotate: the pre-login session is destroyed and a fresh
        # authenticated session id + CSRF token are issued.
        self.server.drop_session(session_id)
        new_id, _new_session = self.server.create_session(authenticated=True)
        self._redirect("/", extra_headers=[self._session_cookie_header(new_id)])

    def _dispatch_post(self, path: str, form: dict, session_id: str | None) -> None:
        service = self.server.service
        store = self.server.store
        if path == "/logout":
            self.server.drop_session(session_id)
            self._redirect("/login", extra_headers=[self._clear_cookie_header()])
            return
        if path == "/clients":
            client = store.add_client(
                Client(
                    id=None,
                    name=form.get("name", ""),
                    email=form.get("email", ""),
                    phone=form.get("phone", ""),
                    address=form.get("address", ""),
                    tax_id=form.get("tax_id", ""),
                    payment_terms_days=self._form_int(form, "payment_terms_days", default=30),
                    notes=form.get("notes", ""),
                )
            )
            del client
            self._redirect("/clients")
            return
        if path == "/items":
            store.add_item(
                CatalogItem(
                    id=None,
                    sku=form.get("sku", "").strip(),
                    name=form.get("name", ""),
                    unit_price_cents=self._form_int(form, "unit_price_cents"),
                    tax_bps=self._form_int(form, "tax_bps", default=0),
                    active=form.get("active", "") in ("on", "true", "1", "yes"),
                )
            )
            self._redirect("/items")
            return
        if path == "/documents":
            kind = form.get("kind", "")
            if kind not in _DOCUMENT_KINDS:
                raise ValidationError("Unknown document kind.")
            source_raw = form.get("source_document_id", "").strip()
            document = service.create_document(
                kind,
                self._form_int(form, "client_id"),
                [
                    LineInput(
                        description=form.get("description", ""),
                        quantity=self._form_int(form, "quantity", default=1),
                        unit_price_cents=self._form_int(form, "unit_price_cents"),
                        discount_bps=self._form_int(form, "discount_bps", default=0),
                        tax_bps=self._form_int(form, "tax_bps", default=0),
                    )
                ],
                currency=(form.get("currency", "USD").strip().upper() or "USD"),
                notes=form.get("notes", ""),
                source_document_id=(
                    self._form_int(form, "source_document_id") if source_raw else None
                ),
            )
            self._redirect(f"/documents/{document.id}")
            return
        if path == "/generate-recurring":
            generated = service.generate_due(_today())
            self._redirect(f"/?generated={len(generated)}")
            return
        document_id = self._document_id_from_path(path)
        parts = path.split("/")
        if document_id is not None and len(parts) == 4:
            action = parts[3]
            today = _today()
            if action == "issue":
                document = store.get_document(document_id)
                if document.kind == "invoice":
                    service.issue_invoice(document_id, today)
                elif document.kind == "credit_note":
                    service.issue_credit_note(document_id, today)
                else:
                    service.send_quote(document_id, today)
            elif action == "accept":
                service.accept_quote(document_id)
            elif action == "reject":
                service.reject_quote(document_id)
            elif action == "convert":
                converted = service.convert_quote(document_id, today)
                self._redirect(f"/documents/{converted.id}")
                return
            elif action == "void":
                service.void_document(document_id)
            elif action == "pay":
                service.record_payment(
                    document_id,
                    self._form_int(form, "amount_cents"),
                    form.get("method", ""),
                    form.get("paid_on", "").strip() or today,
                    form.get("reference", ""),
                )
            else:
                self._send_error_page(404, "That action does not exist.")
                return
            self._redirect(f"/documents/{document_id}")
            return
        self._send_error_page(404, "That page does not exist.")

    @staticmethod
    def _form_int(form: dict, field_name: str, *, default: int | None = None) -> int:
        raw = form.get(field_name, "").strip()
        if raw == "" and default is not None:
            return default
        if not _INT_RE.match(raw) or len(raw.lstrip("-")) > 18:
            raise ValidationError(f"{field_name} must be a whole number.")
        return int(raw)
