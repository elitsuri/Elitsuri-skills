"""Local web interface for GarageDesk Pro (standard library only).

Security model
--------------
* Token auth: the token comes from ``GARAGEDESK_TOKEN`` or is generated.
  Opening any page with ``?token=...`` sets an ``HttpOnly``,
  ``SameSite=Strict`` cookie; an ``Authorization: Bearer ...`` header is
  also accepted.  All token comparisons are constant-time.
* The ``Host`` header must name a loopback host (or the explicit
  bind host), including on wildcard binds -- DNS-rebinding guard.
  Bypass requires an explicit non-loopback bind plus
  ``GARAGEDESK_ALLOW_ANY_HOST=1``.  Explicit tokens must be at least
  16 characters; handler threads are capped, sockets time out after
  10 seconds, and chunked/duplicate-Content-Length requests are
  rejected.
* Every POST form carries an HMAC CSRF token derived from the access
  token; POSTs without a valid token are rejected.
* Request bodies are capped at 64 KiB.  Responses carry
  ``X-Content-Type-Options: nosniff``, ``X-Frame-Options: DENY``,
  ``Referrer-Policy: no-referrer`` and ``Content-Security-Policy:
  default-src 'self'``.  All rendered values are HTML-escaped and no
  inline CSS/JS is used, so the strict CSP holds.

``make_server(store_path, host, port, token)`` returns an
``http.server.HTTPServer`` (threading subclass) for tests; pass
``port=0`` for an ephemeral port.  The resolved token is available as
``server.garagedesk_token``.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import os
import secrets
import socket
import sqlite3
import threading
from datetime import date
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import domain, reports, services
from .domain import format_money
from .errors import ConflictError, GarageError, NotFoundError, StateError, ValidationError
from .store import Store

__all__ = ["serve", "make_server"]

MAX_BODY_BYTES = 64 * 1024
COOKIE_NAME = "garagedesk_token"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _choices(name: str, fallback: tuple) -> tuple:
    value = getattr(domain, name, fallback)
    return tuple(value)


CUSTOMER_KINDS = _choices("CUSTOMER_KINDS", ("private", "business", "fleet"))
WORK_ORDER_STATUSES = _choices(
    "WORK_ORDER_STATUSES",
    ("open", "diagnosing", "awaiting_approval", "approved", "in_progress",
     "quality_check", "ready", "delivered", "cancelled"))
PAYMENT_METHODS = _choices(
    "PAYMENT_METHODS", ("cash", "card", "transfer", "check", "other"))


# ---------------------------------------------------------------------------
# Rendering helpers (everything escaped; no inline CSS/JS)
# ---------------------------------------------------------------------------

def _esc(value) -> str:
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def _format_value(key: str, value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if key.endswith("_cents") and isinstance(value, int):
        return format_money(value)
    if key == "qty_milli" and isinstance(value, int):
        whole, frac = divmod(value, 1000)
        return str(whole) if frac == 0 else f"{whole}.{frac:03d}".rstrip("0")
    return str(value)


def _visible_keys(rows) -> list:
    keys: list = []
    for row in rows:
        for key, value in row.items():
            if isinstance(value, (dict, list)):
                continue
            if key.endswith("_display") and f"{key[:-8]}_cents" in row:
                continue
            if key not in keys:
                keys.append(key)
    return keys


def _table(rows, columns=None) -> str:
    if not rows:
        return "<p>(none)</p>"
    if columns is None:
        columns = _visible_keys(rows)
    else:
        columns = [c for c in columns if any(c in row for row in rows)]
        if not columns:
            columns = _visible_keys(rows)
    head = "".join(
        f"<th>{_esc(c[:-6] if c.endswith('_cents') else ('qty' if c == 'qty_milli' else c))}</th>"
        for c in columns)
    body_rows = []
    for row in rows:
        cells = "".join(f"<td>{_esc(_format_value(c, row.get(c)))}</td>"
                        for c in columns)
        body_rows.append(f"<tr>{cells}</tr>")
    return (f"<table border=\"1\"><thead><tr>{head}</tr></thead>"
            f"<tbody>{''.join(body_rows)}</tbody></table>")


def _any_html(obj) -> str:
    """Render nested report data (dict/list/scalar) as escaped HTML."""
    if isinstance(obj, dict):
        if not obj:
            return "<p>(empty)</p>"
        items = []
        for key, value in obj.items():
            if key.endswith("_display") and f"{key[:-8]}_cents" in obj:
                continue
            label = (key[: -len("_cents")] if key.endswith("_cents")
                     else "qty" if key == "qty_milli" else key)
            if isinstance(value, (dict, list)):
                items.append(f"<dt>{_esc(label)}</dt><dd>{_any_html(value)}</dd>")
            else:
                items.append(
                    f"<dt>{_esc(label)}</dt><dd>{_esc(_format_value(key, value))}</dd>")
        return f"<dl>{''.join(items)}</dl>"
    if isinstance(obj, list):
        if obj and all(isinstance(row, dict) for row in obj):
            return _table(obj)
        if not obj:
            return "<p>(none)</p>"
        return "<ul>" + "".join(f"<li>{_any_html(item)}</li>" for item in obj) + "</ul>"
    return _esc(obj)


_NAV = (
    ("Dashboard", "/"), ("Customers", "/customers"), ("Vehicles", "/vehicles"),
    ("Work Orders", "/work-orders"), ("Appointments", "/appointments"),
    ("Parts", "/parts"), ("Charges", "/charges"),
    ("Service Due", "/service-due"),
)


def _page(title: str, body: str) -> bytes:
    nav = " | ".join(f"<a href=\"{_esc(path)}\">{_esc(label)}</a>"
                      for label, path in _NAV)
    document = (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        f"<title>{_esc(title)} - GarageDesk Pro</title>\n</head>\n<body>\n"
        f"<header><h1>GarageDesk Pro</h1><nav>{nav}</nav></header>\n"
        f"<main><h2>{_esc(title)}</h2>\n{body}\n</main>\n</body>\n</html>\n")
    return document.encode("utf-8")


def _csrf_field(csrf: str) -> str:
    return (f"<input type=\"hidden\" name=\"csrf_token\" "
            f"value=\"{_esc(csrf)}\">")


def _options(values, selected=None, labels=None) -> str:
    out = []
    for value in values:
        label = (labels or {}).get(value, value)
        mark = " selected" if selected is not None and str(value) == str(selected) else ""
        out.append(f"<option value=\"{_esc(value)}\"{mark}>{_esc(label)}</option>")
    return "".join(out)


def _text_input(label: str, name: str, value: str = "", input_type: str = "text",
                required: bool = False) -> str:
    req = " required" if required else ""
    return (f"<label>{_esc(label)} <input type=\"{_esc(input_type)}\" "
            f"name=\"{_esc(name)}\" value=\"{_esc(value)}\"{req}></label> ")


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------

MAX_CONCURRENT_REQUESTS = 32


class _GarageHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, address, handler_class, store_path, token):
        self.bind_host = str(address[0])
        self._request_semaphore = threading.BoundedSemaphore(
            MAX_CONCURRENT_REQUESTS)
        self.store_path = store_path
        self.garagedesk_token = token
        self._shared_store = None
        self._shared_lock = threading.Lock()
        # A :memory: database (or a Store passed directly) must be shared
        # across requests; file databases get a fresh connection per request.
        if isinstance(store_path, Store):
            self._shared_store = store_path
        elif store_path == ":memory:":
            self._shared_store = Store(":memory:")
        super().__init__(address, handler_class)

    def process_request(self, request, client_address):
        # Bound concurrent handler threads; excess connections are
        # refused immediately instead of spawning unbounded threads.
        if not self._request_semaphore.acquire(blocking=False):
            try:
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_semaphore.release()

    @property
    def csrf_token(self) -> str:
        return hmac.new(self.garagedesk_token.encode("utf-8"),
                        b"garagedesk-csrf-v1", hashlib.sha256).hexdigest()

    def open_store(self):
        """Return (store, must_close)."""
        if self._shared_store is not None:
            return self._shared_store, False
        return Store(self.store_path), True

    def server_close(self):
        super().server_close()
        if self._shared_store is not None and not isinstance(self.store_path, Store):
            try:
                self._shared_store.close()
            except Exception:
                pass


class _GarageHTTPServerV6(_GarageHTTPServer):
    address_family = socket.AF_INET6


def _resolve_token(token) -> str:
    if token:
        resolved = str(token)
    elif os.environ.get("GARAGEDESK_TOKEN"):
        resolved = os.environ["GARAGEDESK_TOKEN"]
    else:
        return secrets.token_urlsafe(32)
    if len(resolved) < 16:
        raise ValidationError(
            "access token must be at least 16 characters; "
            "omit it to generate a strong token")
    return resolved


def make_server(store_path, host: str = "127.0.0.1", port: int = 8765,
                token=None) -> ThreadingHTTPServer:
    """Create (but do not start) the GarageDesk HTTP server.

    ``store_path`` is a SQLite path (``":memory:"`` shares one in-memory
    database across requests).  ``token`` falls back to the
    ``GARAGEDESK_TOKEN`` environment variable, then to a generated token
    exposed as ``server.garagedesk_token``.
    """
    server_class = _GarageHTTPServerV6 if ":" in str(host) \
        else _GarageHTTPServer
    try:
        return server_class((host, port), _Handler, store_path,
                            _resolve_token(token))
    except (socket.gaierror, OverflowError) as exc:
        raise ValidationError(f"invalid host/port: {exc}") from exc


def serve(store_path, host: str = "127.0.0.1", port: int = 8765,
          token=None) -> None:
    """Run the web interface until interrupted (Ctrl+C)."""
    server = make_server(store_path, host=host, port=port, token=token)
    actual_port = server.server_address[1]
    display_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    if ":" in display_host and not display_host.startswith("["):
        display_host = f"[{display_host}]"
    print(f"GarageDesk Pro web interface: "
          f"http://{display_host}:{actual_port}/?token={server.garagedesk_token}")
    print("Keep this token private. Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    finally:
        server.server_close()


class _Handler(BaseHTTPRequestHandler):
    server_version = "GarageDeskPro/1.0"
    protocol_version = "HTTP/1.1"
    timeout = 10  # seconds; slow/stalled clients cannot pin a thread

    # -- plumbing ------------------------------------------------------
    def log_message(self, format, *args):  # keep test/CLI output clean
        pass

    def _send(self, status: int, body: bytes = b"",
              content_type: str = "text/html; charset=utf-8",
              extra_headers=(), head_only: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'")
        self.send_header("Cache-Control", "no-store")
        for name, value in extra_headers:
            self.send_header(name, value)
        self.end_headers()
        if body and not head_only:
            self.wfile.write(body)

    def _error_page(self, status: int, message: str, head_only=False,
                    extra_headers=()) -> None:
        body = _page("Error", f"<p>{_esc(message)}</p>"
                              "<p><a href=\"/\">Back to dashboard</a></p>")
        self._send(status, body, extra_headers=extra_headers,
                   head_only=head_only)

    # -- auth ----------------------------------------------------------
    def _host_allowed(self) -> bool:
        """DNS-rebinding guard: the Host header must name a loopback
        host (or the explicit bind host).  This applies on wildcard
        binds (0.0.0.0 / :: / "") too.  The only bypass is an
        explicitly non-loopback bind host together with
        GARAGEDESK_ALLOW_ANY_HOST=1."""
        bind_host = str(getattr(self.server, "bind_host",
                                self.server.server_address[0])).lower()
        wildcard = bind_host in ("", "0.0.0.0", "::")
        if (not wildcard and bind_host not in _LOOPBACK_HOSTS
                and os.environ.get("GARAGEDESK_ALLOW_ANY_HOST") == "1"):
            return True
        host_header = self.headers.get("Host", "")
        hostname = host_header.strip().lower()
        if hostname.startswith("["):  # [::1]:8765
            hostname = hostname[1:].split("]", 1)[0]
        elif hostname.count(":") == 1:
            hostname = hostname.split(":", 1)[0]
        allowed = set(_LOOPBACK_HOSTS)
        if not wildcard:
            allowed.add(bind_host)
        return hostname in allowed

    def _authenticated(self, query: dict):
        """Return (ok, set_cookie_value_or_None)."""
        token = self.server.garagedesk_token
        supplied = (query.get("token") or [None])[0]
        if supplied is not None and hmac.compare_digest(
                supplied.encode("utf-8"), token.encode("utf-8")):
            cookie = (f"{COOKIE_NAME}={token}; HttpOnly; SameSite=Strict; "
                      "Path=/")
            return True, cookie
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer ") and hmac.compare_digest(
                auth[7:].encode("utf-8"), token.encode("utf-8")):
            return True, None
        cookie_header = self.headers.get("Cookie", "")
        if cookie_header:
            jar = SimpleCookie()
            try:
                jar.load(cookie_header)
            except Exception:
                jar = SimpleCookie()
            morsel = jar.get(COOKIE_NAME)
            if morsel is not None and hmac.compare_digest(
                    morsel.value.encode("utf-8"), token.encode("utf-8")):
                return True, None
        return False, None

    def _csrf_ok(self, form: dict) -> bool:
        supplied = (form.get("csrf_token") or [None])[0] \
            or self.headers.get("X-CSRF-Token")
        if not supplied:
            return False
        return hmac.compare_digest(supplied.encode("utf-8"),
                                   self.server.csrf_token.encode("utf-8"))

    # -- entry points --------------------------------------------------
    def do_GET(self):
        self._dispatch(head_only=False)

    def do_HEAD(self):
        self._dispatch(head_only=True)

    def do_POST(self):
        self._dispatch(head_only=False)

    def do_PUT(self):
        self._method_not_allowed()

    def do_DELETE(self):
        self._method_not_allowed()

    def do_PATCH(self):
        self._method_not_allowed()

    def _method_not_allowed(self):
        self.close_connection = True  # request body (if any) stays unread
        self._error_page(HTTPStatus.METHOD_NOT_ALLOWED,
                         "Method not allowed.",
                         extra_headers=(("Allow", "GET, HEAD, POST"),))

    def _dispatch(self, head_only: bool) -> None:
        try:
            self._dispatch_inner(head_only)
        except BrokenPipeError:
            pass
        except OverflowError:
            try:
                self._error_page(HTTPStatus.CONFLICT,
                                 "Numeric value is too large.",
                                 head_only=head_only)
            except Exception:
                pass
        except sqlite3.OperationalError:
            try:
                self._error_page(HTTPStatus.INTERNAL_SERVER_ERROR,
                                 "Database error.", head_only=head_only)
            except Exception:
                pass
        except Exception:  # never leak a traceback to the client
            try:
                self._error_page(HTTPStatus.INTERNAL_SERVER_ERROR,
                                 "Internal server error.", head_only=head_only)
            except Exception:
                pass

    def _dispatch_inner(self, head_only: bool) -> None:
        # Reject request-smuggling shapes outright: chunked bodies are
        # not supported and duplicate Content-Length is ambiguous.
        if self.headers.get("Transfer-Encoding") is not None:
            self.close_connection = True
            self._error_page(HTTPStatus.BAD_REQUEST,
                             "Chunked transfer encoding is not supported.",
                             head_only=head_only)
            return
        if len(self.headers.get_all("Content-Length") or []) > 1:
            self.close_connection = True
            self._error_page(HTTPStatus.BAD_REQUEST,
                             "Duplicate Content-Length header.",
                             head_only=head_only)
            return
        if not self._host_allowed():
            self.close_connection = True
            self._error_page(HTTPStatus.FORBIDDEN,
                             "Host not allowed.", head_only=head_only)
            return
        split = urlsplit(self.path)
        path = split.path.rstrip("/") or "/"
        query = parse_qs(split.query)
        ok, set_cookie = self._authenticated(query)
        if not ok:
            self.close_connection = True  # POST body (if any) stays unread
            self._error_page(
                HTTPStatus.UNAUTHORIZED,
                "Unauthorized. Open the printed URL containing ?token=... "
                "or send an Authorization: Bearer header.",
                head_only=head_only,
                extra_headers=(("WWW-Authenticate", "Bearer"),))
            return
        extra = (("Set-Cookie", set_cookie),) if set_cookie else ()
        if self.command in ("GET", "HEAD"):
            self._handle_get(path, extra, head_only)
        elif self.command == "POST":
            self._handle_post(path, extra)
        else:  # pragma: no cover - guarded by do_* methods
            self._method_not_allowed()

    # -- GET pages -----------------------------------------------------
    def _handle_get(self, path: str, extra, head_only: bool) -> None:
        store, must_close = self.server.open_store()
        lock = self.server._shared_lock if not must_close else None
        if lock is not None:
            lock.acquire()
        try:
            page = self._render_get(store, path)
        except GarageError as exc:
            self._error_page(self._status_for(exc), str(exc),
                             head_only=head_only, extra_headers=extra)
            return
        finally:
            if lock is not None:
                lock.release()
            if must_close:
                store.close()
        if page is None:
            self._error_page(HTTPStatus.NOT_FOUND, "Page not found.",
                             head_only=head_only, extra_headers=extra)
            return
        title, body = page
        self._send(HTTPStatus.OK, _page(title, body), extra_headers=extra,
                   head_only=head_only)

    @staticmethod
    def _status_for(exc: GarageError) -> int:
        if isinstance(exc, NotFoundError):
            return HTTPStatus.NOT_FOUND
        if isinstance(exc, (ConflictError, StateError)):
            return HTTPStatus.CONFLICT
        if isinstance(exc, ValidationError):
            return HTTPStatus.BAD_REQUEST
        return HTTPStatus.BAD_REQUEST

    def _render_get(self, store, path: str):
        csrf = self.server.csrf_token
        if path == "/":
            return "Dashboard", _any_html(reports.dashboard(store))
        if path == "/customers":
            rows = services.list_customers(store)
            form = (
                "<h3>Add customer</h3>"
                "<form method=\"post\" action=\"/customers\">"
                + _csrf_field(csrf)
                + _text_input("Full name", "full_name", required=True)
                + f"<label>Kind <select name=\"kind\">{_options(CUSTOMER_KINDS)}</select></label> "
                + _text_input("Email", "email", input_type="email")
                + _text_input("Phone", "phone")
                + _text_input("Address", "address")
                + _text_input("Tax ID", "tax_id")
                + _text_input("Notes", "notes")
                + "<button type=\"submit\">Add customer</button></form>")
            return "Customers", _table(rows, ["id", "full_name", "kind", "email",
                                              "phone", "active"]) + form
        if path == "/vehicles":
            rows = services.list_vehicles(store)
            customers = services.list_customers(store, active_only=True)
            labels = {c["id"]: c.get("full_name", c["id"]) for c in customers}
            form = (
                "<h3>Add vehicle</h3>"
                "<form method=\"post\" action=\"/vehicles\">"
                + _csrf_field(csrf)
                + "<label>Customer <select name=\"customer_id\">"
                + _options([c["id"] for c in customers], labels=labels)
                + "</select></label> "
                + _text_input("Plate", "plate", required=True)
                + _text_input("Make", "make")
                + _text_input("Model", "model")
                + _text_input("Year", "year", input_type="number")
                + _text_input("VIN", "vin")
                + _text_input("Fuel", "fuel")
                + _text_input("Odometer (km)", "odometer_km", "0",
                              input_type="number")
                + _text_input("Notes", "notes")
                + "<button type=\"submit\">Add vehicle</button></form>")
            return "Vehicles", _table(
                rows, ["id", "plate", "make", "model", "year", "customer_id",
                       "odometer_km", "active"]) + form
        if path == "/work-orders":
            rows = services.list_work_orders(store)
            vehicles = services.list_vehicles(store, active_only=True)
            mechanics = services.list_mechanics(store, active_only=True)
            bays = services.list_bays(store, active_only=True)
            vehicle_labels = {
                v["id"]: " ".join(str(x) for x in
                                   (v.get("plate", ""), v.get("make", ""),
                                    v.get("model", "")) if x) or v["id"]
                for v in vehicles}
            mechanic_labels = {m["id"]: m.get("full_name", m["id"])
                               for m in mechanics}
            bay_labels = {b["id"]: b.get("name", b["id"]) for b in bays}
            form = (
                "<h3>Create work order</h3>"
                "<form method=\"post\" action=\"/work-orders\">"
                + _csrf_field(csrf)
                + "<label>Vehicle <select name=\"vehicle_id\">"
                + _options([v["id"] for v in vehicles], labels=vehicle_labels)
                + "</select></label> "
                + _text_input("Complaint", "complaint")
                + "<label>Mechanic <select name=\"mechanic_id\">"
                + "<option value=\"\">(none)</option>"
                + _options([m["id"] for m in mechanics], labels=mechanic_labels)
                + "</select></label> "
                + "<label>Bay <select name=\"bay_id\">"
                + "<option value=\"\">(none)</option>"
                + _options([b["id"] for b in bays], labels=bay_labels)
                + "</select></label> "
                + _text_input("Promised on", "promised_on", input_type="date")
                + _text_input("Notes", "notes")
                + "<button type=\"submit\">Create work order</button></form>")
            status_forms = []
            for row in rows:
                status_forms.append(
                    "<form method=\"post\" action=\"/work-orders/status\">"
                    + _csrf_field(csrf)
                    + f"<input type=\"hidden\" name=\"work_order_id\" "
                      f"value=\"{_esc(row.get('id'))}\">"
                    + f"Work order {_esc(row.get('id'))} "
                      f"({_esc(row.get('status'))}) "
                    + "<label>New status <select name=\"status\">"
                    + _options(WORK_ORDER_STATUSES, selected=row.get("status"))
                    + "</select></label> "
                    + _text_input("Odometer out (km)", "odometer_out_km",
                                  input_type="number")
                    + "<button type=\"submit\">Advance status</button></form>")
            body = (_table(rows, ["id", "vehicle_id", "status", "complaint",
                                  "mechanic_id", "bay_id", "opened_on",
                                  "promised_on"])
                    + form + "<h3>Advance work-order status</h3>"
                    + "".join(status_forms))
            return "Work Orders", body
        if path == "/appointments":
            rows = services.list_appointments(store)
            return "Appointments", _table(
                rows, ["id", "vehicle_id", "mechanic_id", "bay_id", "starts_at",
                       "ends_at", "service_kind", "status", "description"])
        if path == "/parts":
            rows = services.list_parts(store)
            return "Parts", _table(
                rows, ["id", "sku", "name", "category", "stock_qty",
                       "reorder_level", "unit_cost_cents", "unit_price_cents",
                       "supplier", "active"])
        if path == "/charges":
            rows = services.list_charges(store)
            today = date.today().isoformat()
            pay_forms = []
            for row in rows:
                if row.get("status") in ("paid", "void"):
                    continue
                pay_forms.append(
                    "<form method=\"post\" action=\"/payments\">"
                    + _csrf_field(csrf)
                    + f"<input type=\"hidden\" name=\"charge_id\" "
                      f"value=\"{_esc(row.get('id'))}\">"
                    + f"Charge {_esc(row.get('id'))} "
                    + _text_input("Amount", "amount", required=True)
                    + _text_input("Date", "payment_date", today,
                                  input_type="date")
                    + "<label>Method <select name=\"method\">"
                    + _options(PAYMENT_METHODS)
                    + "</select></label> "
                    + _text_input("Reference", "reference")
                    + "<button type=\"submit\">Record payment</button></form>")
            body = (_table(rows, ["id", "customer_id", "work_order_id", "kind",
                                  "description", "total_cents", "paid_cents",
                                  "balance_cents", "due_date", "status"])
                    + "<h3>Record payment</h3>" + "".join(pay_forms))
            return "Charges", body
        if path == "/service-due":
            return "Service Due", _any_html(reports.service_due_report(store))
        return None

    # -- POST actions --------------------------------------------------
    def _read_form(self):
        """Return parsed form dict, or None after sending an error."""
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length) if raw_length is not None else 0
        except ValueError:
            self._error_page(HTTPStatus.BAD_REQUEST, "Invalid Content-Length.")
            return None
        if length < 0:
            self._error_page(HTTPStatus.BAD_REQUEST, "Invalid Content-Length.")
            return None
        if length > MAX_BODY_BYTES:
            self.close_connection = True  # body deliberately not read
            self._error_page(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                             "Request body too large (64 KiB limit).")
            return None
        raw = self.rfile.read(length) if length else b""
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            self._error_page(HTTPStatus.BAD_REQUEST,
                             "Request body must be UTF-8 form data.")
            return None
        return parse_qs(text, keep_blank_values=True)

    def _handle_post(self, path: str, extra) -> None:
        form = self._read_form()
        if form is None:
            return
        if not self._csrf_ok(form):
            self._error_page(HTTPStatus.FORBIDDEN,
                             "Missing or invalid CSRF token.",
                             extra_headers=extra)
            return
        store, must_close = self.server.open_store()
        lock = self.server._shared_lock if not must_close else None
        if lock is not None:
            lock.acquire()
        try:
            redirect = self._apply_post(store, path, form)
        except GarageError as exc:
            self._error_page(self._status_for(exc), str(exc),
                             extra_headers=extra)
            return
        finally:
            if lock is not None:
                lock.release()
            if must_close:
                store.close()
        if redirect is None:
            self._error_page(HTTPStatus.NOT_FOUND, "Page not found.",
                             extra_headers=extra)
            return
        self._send(HTTPStatus.SEE_OTHER, b"",
                   extra_headers=extra + (("Location", redirect),))

    @staticmethod
    def _field(form: dict, name: str, default: str = "") -> str:
        values = form.get(name)
        return values[0].strip() if values else default

    @classmethod
    def _int_field(cls, form: dict, name: str, required: bool = False):
        raw = cls._field(form, name)
        if raw == "":
            if required:
                raise ValidationError(f"{name} is required")
            return None
        if len(raw.lstrip("+-").lstrip("0")) > 19:
            raise ValidationError(f"{name} is too large")
        try:
            return int(raw)
        except ValueError:
            raise ValidationError(f"{name} must be an integer") from None

    def _apply_post(self, store, path: str, form: dict):
        """Perform a POST action; return redirect path or None (404)."""
        field = lambda name, default="": self._field(form, name, default)  # noqa: E731
        if path == "/customers":
            services.create_customer(
                store, field("full_name") or field("name"),
                kind=field("kind", "private") or "private",
                email=field("email"), phone=field("phone"),
                address=field("address"), tax_id=field("tax_id"),
                notes=field("notes"))
            return "/customers"
        if path == "/vehicles":
            services.create_vehicle(
                store, self._int_field(form, "customer_id", required=True),
                field("plate"), make=field("make"), model=field("model"),
                year=self._int_field(form, "year"), vin=field("vin"),
                fuel=field("fuel"),
                odometer_km=self._int_field(form, "odometer_km") or 0,
                notes=field("notes"))
            return "/vehicles"
        if path == "/work-orders":
            kwargs = {}
            for name in ("mechanic_id", "bay_id"):
                value = self._int_field(form, name)
                if value is not None:
                    kwargs[name] = value
            if field("promised_on"):
                kwargs["promised_on"] = field("promised_on")
            services.create_work_order(
                store, self._int_field(form, "vehicle_id", required=True),
                complaint=field("complaint"), notes=field("notes"), **kwargs)
            return "/work-orders"
        if path in ("/work-orders/status", "/work-order-status"):
            work_order_id = self._int_field(form, "work_order_id",
                                            required=True)
            status = field("status")
            if status == "delivered":
                kwargs = {}
                odometer = self._int_field(form, "odometer_out_km")
                if odometer is not None:
                    kwargs["odometer_out_km"] = odometer
                if field("on_date"):
                    kwargs["on_date"] = field("on_date")
                services.deliver_work_order(store, work_order_id, **kwargs)
            else:
                kwargs = {}
                if field("on_date"):
                    kwargs["on_date"] = field("on_date")
                services.set_work_order_status(store, work_order_id, status,
                                               **kwargs)
            return "/work-orders"
        if path in ("/payments", "/charges/pay", "/pay"):
            charge_id = self._int_field(form, "charge_id", required=True)
            services.record_payment(
                store, charge_id,
                field("payment_date") or field("date")
                or date.today().isoformat(),
                field("amount"), method=field("method", "cash") or "cash",
                reference=field("reference"))
            return "/charges"
        return None
