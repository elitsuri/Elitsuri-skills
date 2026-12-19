"""Local web interface for StockDesk Pro (stdlib ``http.server`` only).

RTL Hebrew, absolutely no JavaScript (neither external nor inline), escaping for all user
data. Security per spec:

- Default bind to 127.0.0.1 only; a non-loopback host without a token
  raises a ``ValueError`` — dashboards are never exposed to the network without a token.
- If a token is configured: requests are authenticated via ``?token=`` (initial login),
  ``X-StockDesk-Token`` header, or ``stockdesk_token`` cookie set after initial
  authentication (``HttpOnly; SameSite=Strict; Path=/``, without ``Secure``
  since it's local http). The token does not appear in links/forms on pages.
  Comparisons are done on UTF-8 encoded bytes (Hebrew tokens work; non-ASCII input
  from an attacker receives a clean 401/403, not a crashing connection).
- Host header check (against DNS rebinding) → 403: on a loopback bind or
  specific address, the bind's host is enforced; on a bind to all interfaces
  (``0.0.0.0``/``::``), the ``allowed_hosts`` list (parameter or
  ``STOCKDESK_ALLOWED_HOSTS``) is enforced if configured — and if not configured, there is
  no Host check and protection relies solely on the token and CSRF (documented in SECURITY).
- POST only with a server-generated CSRF token embedded in forms → otherwise 403.
  Successful POST returns a 303 redirect to ``/`` (PRG) — refreshing doesn't repeat it.
- CSP and ``X-Content-Type-Options: nosniff`` headers on every response,
  including unsupported methods (405) and protocol errors.
- Validation error in POST returns 400 with a Hebrew message, not 500.
"""

from __future__ import annotations

import hmac
import html
import ipaddress
import os
import re
import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

from . import services
from .domain import format_ils
from .errors import NotFoundError, StockDeskError
from .store import Store

__all__ = ["make_server", "serve"]

_CSP = "default-src 'none'; style-src 'unsafe-inline'"
_MAX_BODY_BYTES = 64 * 1024
_INT_RE = re.compile(r"^-?\d+$")
_COOKIE_NAME = "stockdesk_token"
_ALLOWED_HOSTS_ENV = "STOCKDESK_ALLOWED_HOSTS"


def _digest_eq(provided: str, expected: str) -> bool:
    """Secret comparison on bytes — Hebrew token works, foreign input does not crash connection.

    ``hmac.compare_digest`` on non-ASCII strings raises a ``TypeError``,
    so they are always encoded. The value from the HTTP header arrives as latin-1 of the
    original bytes (how http.server decodes headers), and the value from the query/form is already
    decoded as UTF-8 — we compare against both encodings.
    """
    expected_bytes = expected.encode("utf-8")
    if hmac.compare_digest(provided.encode("utf-8"), expected_bytes):
        return True
    try:
        latin1_bytes = provided.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return hmac.compare_digest(latin1_bytes, expected_bytes)


def _normalize_allowed_hosts(
    allowed_hosts: Any,
) -> tuple[tuple[str, int | None], ...]:
    """Normalizes a list of allowed hosts: ``host`` or ``host:port`` per entry.

    Accepts a comma-separated string or an iterable of strings. An entry without
    a port matches any port; with a port — only that specific port.
    """
    if allowed_hosts is None:
        return ()
    if isinstance(allowed_hosts, str):
        entries = allowed_hosts.split(",")
    else:
        entries = list(allowed_hosts)
    normalized: list[tuple[str, int | None]] = []
    for entry in entries:
        text = str(entry).strip().lower()
        if not text:
            continue
        if text.startswith("[") and "]" in text:  # [::1] or [::1]:8000
            end = text.find("]")
            hostname, rest = text[1:end], text[end + 1 :]
            port_text = rest[1:] if rest.startswith(":") else ""
        elif text.count(":") == 1:
            hostname, port_text = text.rsplit(":", 1)
        else:
            hostname, port_text = text, ""
        port = int(port_text) if port_text.isdigit() else None
        if port_text and port is None:
            continue  # Corrupted record — ignored, permission is not expanded
        normalized.append((hostname, port))
    return tuple(normalized)

_STATUS_HE = {
    "draft": "טיוטה",
    "sent": "נשלחה",
    "partially_received": "התקבלה חלקית",
    "received": "התקבלה",
    "cancelled": "בוטלה",
}

_STYLE = """
body{font-family:system-ui,sans-serif;margin:2rem auto;max-width:56rem;
padding:0 1rem;line-height:1.5}
table{border-collapse:collapse;width:100%;margin:1rem 0}
th,td{border:1px solid #999;padding:.4rem .6rem;text-align:right}
nav a{margin-inline-end:1rem}
.card{border:1px solid #999;border-radius:.5rem;padding:1rem;margin:1rem 0}
label{display:block;margin:.5rem 0}
input,select{padding:.35rem}
button{padding:.45rem 1.2rem;cursor:pointer}
.error{color:#b00020;font-weight:bold}
.ok{color:#146c2e;font-weight:bold}
""".strip()


def _is_loopback(host: str) -> bool:
    lowered = host.strip().lower()
    if lowered in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(lowered).is_loopback
    except ValueError:
        return False


def _esc(value: Any) -> str:
    """HTML escape for all user data, including inside attributes."""
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def _num(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class _StockDeskServer(ThreadingHTTPServer):
    """Server with StockDesk mode: DB path, token, CSRF token."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        store_path: Any,
        host: str,
        token: str | None,
        allowed_hosts: tuple[tuple[str, int | None], ...] = (),
    ) -> None:
        self.store_path = store_path
        self.bind_host = host
        self.token = token or None
        self.allowed_hosts = allowed_hosts
        self.csrf_token = secrets.token_urlsafe(32)
        self._shared_store: Any = None
        self._store_lock = threading.Lock()
        # Store instance passed directly, or ":memory:" — must be a shared instance
        # One, otherwise every request will see a different empty DB.
        if hasattr(store_path, "list_products") or store_path == ":memory:":
            self._shared_store = (
                store_path if hasattr(store_path, "list_products") else Store(":memory:")
            )
            self._init_store(self._shared_store)
        super().__init__(address, _Handler)

    @staticmethod
    def _init_store(store: Any) -> None:
        init = getattr(store, "init_schema", None)
        if callable(init):
            init()

    def open_store(self) -> tuple[Any, bool]:
        """Returns (store, should_close). A shared instance is closed only with the server."""
        if self._shared_store is not None:
            return self._shared_store, False
        store = Store(self.store_path)
        self._init_store(store)
        return store, True

    def server_close(self) -> None:  # noqa: D102
        try:
            super().server_close()
        finally:
            if self._shared_store is not None and self._shared_store is not self.store_path:
                close = getattr(self._shared_store, "close", None)
                if callable(close):
                    close()


class _IPv6Server(_StockDeskServer):
    address_family = socket.AF_INET6


def make_server(
    store_path: Any,
    host: str = "127.0.0.1",
    port: int = 8000,
    token: str | None = None,
    allowed_hosts: Any = None,
) -> ThreadingHTTPServer:
    """Creates a server (does not loop-listen yet — call ``serve_forever``).

    ``store_path`` is an SQLite file path (or ``":memory:"``, or a
    Store instance; ``":memory:"`` works — a single shared instance under a lock).
    A non-loopback host without a token raises ``ValueError`` before any bind.
    ``allowed_hosts``: List of allowed Hosts (comma-separated string or
    iterable; ``host`` or ``host:port``). When not specified, taken from the
    ``STOCKDESK_ALLOWED_HOSTS`` environment variable. When the list is non-empty, it is enforced
    on every bind; when empty and binding to all interfaces (``0.0.0.0``/``::``)
    there is no Host check — only token and CSRF (see docs/SECURITY.md).
    """
    host = (host or "").strip()
    if not host:
        raise ValueError("חובה לציין host (ברירת מחדל 127.0.0.1)")
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise ValueError(f"פורט לא תקין: {port!r} (מותר 0 עד 65535)")
    if not _is_loopback(host) and not token:
        raise ValueError(
            "סירוב לחשוף את StockDesk לרשת: host שאינו loopback "
            "מחייב token. הגדירו token או הישארו על 127.0.0.1."
        )
    if allowed_hosts is None:
        allowed_hosts = os.environ.get(_ALLOWED_HOSTS_ENV) or None
    server_cls = _IPv6Server if ":" in host else _StockDeskServer
    server = server_cls(
        (host, int(port)),
        store_path,
        host,
        token,
        _normalize_allowed_hosts(allowed_hosts),
    )
    # Ensures the DB exists and is valid already upon startup, not on the first request.
    store, should_close = server.open_store()
    if should_close:
        close = getattr(store, "close", None)
        if callable(close):
            close()
    return server


def serve(
    store_path: Any,
    host: str = "127.0.0.1",
    port: int = 8000,
    token: str | None = None,
    allowed_hosts: Any = None,
) -> None:
    """Runs the server until Ctrl+C."""
    server = make_server(
        store_path, host=host, port=port, token=token,
        allowed_hosts=allowed_hosts,
    )
    actual_port = server.server_address[1]
    print(f"StockDesk Pro מאזין על http://{host}:{actual_port}/ (Ctrl+C לעצירה)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


class _Handler(BaseHTTPRequestHandler):
    server: _StockDeskServer  # type: ignore[assignment]
    protocol_version = "HTTP/1.1"

    # --- Infrastructure ---------------------------------------------------------
    def log_message(self, format: str, *args: Any) -> None:
        # No logs: the URL might contain a token, and it must not be leaked to the log.
        return

    def _send(
        self,
        status: int,
        body_html: str,
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> None:
        payload = body_html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        for name, value in extra_headers or ():
            self.send_header(name, value)
        if getattr(self, "_set_auth_cookie", False) and self.server.token:
            # After initial authentication (query/header), the browser continues with a cookie,
            # and the token does not need to appear in URLs/forms. Without Secure: this is
            # Local http, and Secure would prevent the browser from sending it at all.
            self.send_header(
                "Set-Cookie",
                f"{_COOKIE_NAME}={quote(self.server.token, safe='')}"
                "; HttpOnly; SameSite=Strict; Path=/",
            )
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _redirect_home(self) -> None:
        """PRG: After a successful POST, redirect to / (without token in URL)."""
        body = (
            '<!DOCTYPE html>\n<html lang="he" dir="rtl">\n<head>\n'
            '<meta charset="utf-8">\n<title>StockDesk Pro</title>\n'
            '</head>\n<body>\n<p>הפעולה בוצעה. '
            '<a href="/">חזרה ללוח הבקרה</a></p>\n</body>\n</html>\n'
        )
        self._send(303, body, extra_headers=[("Location", "/")])

    def send_error(self, code, message=None, explain=None) -> None:
        """Protocol errors too (malformed request line, etc.) with security headers."""
        try:
            self._send(
                int(code),
                '<!DOCTYPE html>\n<html lang="he" dir="rtl">\n<head>\n'
                '<meta charset="utf-8">\n<title>שגיאה — StockDesk Pro</title>\n'
                '</head>\n<body>\n<p class="error">הבקשה לא תקינה.</p>\n'
                "</body>\n</html>\n",
            )
        except Exception:
            pass

    def _page(self, title: str, body: str, status: int = 200) -> None:
        nav = (
            "<nav>"
            '<a href="/">לוח בקרה</a>'
            '<a href="/products">מוצרים</a>'
            '<a href="/low-stock">מלאי נמוך</a>'
            '<a href="/pos">הזמנות רכש</a>'
            "</nav>"
        )
        page = (
            "<!DOCTYPE html>\n"
            '<html lang="he" dir="rtl">\n<head>\n<meta charset="utf-8">\n'
            f"<title>{_esc(title)} — StockDesk Pro</title>\n"
            f"<style>{_STYLE}</style>\n</head>\n<body>\n"
            f"<h1>{_esc(title)}</h1>\n{nav}\n{body}\n</body>\n</html>\n"
        )
        self._send(status, page)

    def _error_page(self, status: int, message: str) -> None:
        self._page(
            "שגיאה",
            f'<p class="error">{_esc(message)}</p>',
            status=status,
        )

    # --- Security ----------------------------------------------------------
    def _host_allowed(self) -> bool:
        """Host check against DNS rebinding (see make_server/SECURITY)."""
        raw = (self.headers.get("Host") or "").strip().lower()
        if not raw:
            return False
        if raw.startswith("["):  # IPv6: [::1]:8000
            end = raw.find("]")
            if end == -1:
                return False
            hostname = raw[1:end]
            rest = raw[end + 1 :]
            port_text = rest[1:] if rest.startswith(":") else ""
            if rest and not rest.startswith(":"):
                return False
        elif raw.count(":") == 1:
            hostname, port_text = raw.rsplit(":", 1)
        elif ":" in raw:  # IPv6 without brackets and without port
            hostname, port_text = raw, ""
        else:
            hostname, port_text = raw, ""

        actual_port = int(self.server.server_address[1])
        if port_text and not port_text.isdigit():
            return False
        host_port = int(port_text) if port_text else None

        # Explicit hosts list is enforced on every bind, including 0.0.0.0/::.
        if self.server.allowed_hosts:
            return any(
                hostname == allowed_name
                and (allowed_port is None or host_port == allowed_port)
                for allowed_name, allowed_port in self.server.allowed_hosts
            )

        bind_host = self.server.bind_host.strip().lower()
        if bind_host in ("0.0.0.0", "::", "*"):
            # Binding to all interfaces without allowed_hosts: The external host name
            # is unknown in advance, so there is no real Host check here — the protection
            # is a mandatory token + CSRF. This is thoroughly documented in SECURITY.md;
            # for full DNS-rebinding protection, set STOCKDESK_ALLOWED_HOSTS.
            return True
        if host_port is not None and host_port != actual_port:
            return False
        allowed = {bind_host}
        if _is_loopback(bind_host):
            allowed.update({"127.0.0.1", "::1", "localhost"})
        return hostname in allowed

    def _cookie_token(self) -> str:
        """Auth cookie value from header, or "" — tolerant manual decoding."""
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            name, sep, value = part.strip().partition("=")
            if sep and name == _COOKIE_NAME:
                return unquote(value.strip().strip('"'))
        return ""

    def _authorized(self, query: dict[str, list[str]]) -> bool:
        token = self.server.token
        if not token:
            return True
        # Valid cookie = browser is already authenticated; no need to set it again.
        if _digest_eq(self._cookie_token(), token):
            return True
        provided = self.headers.get("X-StockDesk-Token") or ""
        if not provided:
            values = query.get("token") or [""]
            provided = values[0]
        if _digest_eq(str(provided), token):
            # Initial authentication via query/header: setting a cookie in the response,
            # and from here on the browser doesn't need the token in the URL.
            self._set_auth_cookie = True
            return True
        return False

    def _gate(self, query: dict[str, list[str]]) -> bool:
        """Host and then token. Returns True if processing may continue."""
        self._set_auth_cookie = False
        if not self._host_allowed():
            self._error_page(403, "כותרת Host אינה מורשית לשרת זה.")
            return False
        if not self._authorized(query):
            self._error_page(401, "נדרש טוקן גישה תקין.")
            return False
        return True

    # --- Routing ----------------------------------------------------------
    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if not self._gate(query):
            return
        routes = {
            "/": self._dashboard,
            "/products": self._products_page,
            "/low-stock": self._low_stock_page,
            "/pos": self._pos_page,
        }
        handler = routes.get(parsed.path)
        if handler is None:
            self._error_page(404, "הדף המבוקש לא נמצא.")
            return
        self._with_store(handler)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if not self._gate(query):
            return
        if parsed.path not in ("/sale", "/adjust"):
            self._error_page(404, "הדף המבוקש לא נמצא.")
            return
        form = self._read_form()
        if form is None:
            return  # Error already sent
        csrf = form.get("csrf_token", [""])[0]
        if not _digest_eq(str(csrf), self.server.csrf_token):
            self._error_page(403, "טוקן CSRF חסר או שגוי. רעננו את הדף ונסו שוב.")
            return
        if parsed.path == "/sale":
            self._with_store(lambda store: self._do_sale(store, form))
        else:
            self._with_store(lambda store: self._do_adjust(store, form))

    def _method_not_allowed(self) -> None:
        """Any method other than GET/POST: first Host/token gate, then 405."""
        parsed = urlparse(self.path)
        if not self._gate(parse_qs(parsed.query)):
            return
        body = (
            '<!DOCTYPE html>\n<html lang="he" dir="rtl">\n<head>\n'
            '<meta charset="utf-8">\n<title>שגיאה — StockDesk Pro</title>\n'
            '</head>\n<body>\n<p class="error">השיטה אינה נתמכת.</p>\n'
            "</body>\n</html>\n"
        )
        self._send(405, body, extra_headers=[("Allow", "GET, POST")])

    # HEAD/OPTIONS and any other method pass through the gate and get a 405 with
    # security headers, instead of the exposed 501 of BaseHTTPRequestHandler.
    do_HEAD = _method_not_allowed
    do_OPTIONS = _method_not_allowed
    do_PUT = _method_not_allowed
    do_DELETE = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_TRACE = _method_not_allowed
    do_CONNECT = _method_not_allowed

    def __getattr__(self, name: str) -> Any:
        # BaseHTTPRequestHandler looks for do_<METHOD> for every incoming method;
        # unknown methods (e.g. PROPFIND) receive the same guarded 405 treatment.
        if name.startswith("do_"):
            return self._method_not_allowed
        raise AttributeError(name)

    def _read_form(self) -> dict[str, list[str]] | None:
        content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip()
        if content_type != "application/x-www-form-urlencoded":
            self._error_page(400, "סוג תוכן לא נתמך לטופס.")
            return None
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > _MAX_BODY_BYTES:
            self._error_page(400, "גוף הבקשה גדול מדי או לא תקין.")
            return None
        raw = self.rfile.read(length) if length else b""
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            self._error_page(400, "קידוד הטופס אינו תקין.")
            return None
        return parse_qs(text, keep_blank_values=True)

    def _with_store(self, fn: Any) -> None:
        store, should_close = self.server.open_store()
        try:
            if self.server._shared_store is not None:
                with self.server._store_lock:
                    fn(store)
            else:
                fn(store)
        except NotFoundError as exc:
            self._error_page(404, str(exc) or "הרשומה לא נמצאה.")
        except StockDeskError as exc:
            self._error_page(400, str(exc) or "הקלט אינו תקין.")
        except Exception:
            self._error_page(500, "אירעה שגיאה פנימית. נסו שוב.")
        finally:
            if should_close:
                close = getattr(store, "close", None)
                if callable(close):
                    close()

    # --- View Helpers ------------------------------------------------------
    def _supplier_name(self, store: Any, supplier_id: Any, cache: dict) -> str:
        if supplier_id is None:
            return "ללא ספק"
        if supplier_id not in cache:
            try:
                supplier = store.get_supplier(supplier_id)
            except Exception:
                supplier = None
            cache[supplier_id] = (
                str(supplier.get("name") or "")
                if isinstance(supplier, dict)
                else ""
            )
        return cache[supplier_id] or "ללא ספק"

    def _product_options(self, store: Any) -> str:
        options = []
        for product in store.list_products(active_only=True):
            on_hand = store.on_hand(product.get("id"))
            label = "{} — {} (במלאי: {})".format(
                product.get("sku") or "", product.get("name") or "", on_hand
            )
            options.append(
                f'<option value="{_num(product.get("id"))}">{_esc(label)}</option>'
            )
        return "".join(options)

    def _action_forms(self, store: Any) -> str:
        options = self._product_options(store)
        if not options:
            return '<div class="card"><p>אין מוצרים פעילים עדיין.</p></div>'
        csrf = _esc(self.server.csrf_token)
        return (
            '<div class="card"><h2>רישום מכירה</h2>'
            '<form method="post" action="/sale">'
            f'<input type="hidden" name="csrf_token" value="{csrf}">'
            f'<label>מוצר <select name="product_id">{options}</select></label>'
            '<label>כמות <input type="number" name="qty" min="1" value="1" required></label>'
            '<button type="submit">מכירה</button></form></div>'
            '<div class="card"><h2>עדכון מלאי לספירה</h2>'
            '<form method="post" action="/adjust">'
            f'<input type="hidden" name="csrf_token" value="{csrf}">'
            f'<label>מוצר <select name="product_id">{options}</select></label>'
            '<label>מלאי חדש <input type="number" name="to" min="0" required></label>'
            '<button type="submit">עדכון</button></form></div>'
        )

    def _low_stock_table(self, store: Any, items: list[dict]) -> str:
        if not items:
            return "<p>אין פריטים במלאי נמוך. 🎉</p>"
        cache: dict = {}
        rows = []
        for item in items:
            supplier = item.get("supplier_name") or self._supplier_name(
                store, item.get("supplier_id"), cache
            )
            rows.append(
                "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td>"
                "<td>{}</td><td>{}</td></tr>".format(
                    _esc(item.get("sku")),
                    _esc(item.get("name")),
                    _esc(supplier),
                    _num(item.get("on_hand")),
                    _num(item.get("reorder_point")),
                    _num(item.get("suggested_qty")),
                )
            )
        return (
            "<table><thead><tr><th>מק\"ט</th><th>מוצר</th><th>ספק</th>"
            "<th>במלאי</th><th>נקודת הזמנה</th><th>כמות מוצעת</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>"
        )

    # --- Pages ------------------------------------------------------------
    def _dashboard(self, store: Any) -> None:
        valuation = services.valuation(store)
        low = services.low_stock(store)
        try:
            pos = store.list_pos()
        except Exception:
            pos = []
        open_pos = [
            p
            for p in (pos or [])
            if str(p.get("status")) in ("draft", "sent", "partially_received")
        ]
        body = (
            '<div class="card"><h2>מדדים</h2><ul>'
            f"<li>מוצרים פעילים עם מלאי: {_num(valuation.get('product_count'))}</li>"
            f"<li>סך יחידות במלאי: {_num(valuation.get('units'))}</li>"
            f"<li>שווי מלאי בעלות: {_esc(format_ils(_num(valuation.get('total_cost_agorot'))))}</li>"
            f"<li>שווי מלאי במחיר מכירה: {_esc(format_ils(_num(valuation.get('total_retail_agorot'))))}</li>"
            f"<li>פריטים במלאי נמוך: {len(low)}</li>"
            f"<li>הזמנות רכש פתוחות: {len(open_pos)}</li>"
            "</ul></div>"
            "<h2>מלאי נמוך</h2>"
            + self._low_stock_table(store, low)
            + self._action_forms(store)
        )
        self._page("לוח בקרה", body)

    def _products_page(self, store: Any) -> None:
        products = store.list_products(active_only=False)
        cache: dict = {}
        rows = []
        for product in products:
            supplier = product.get("supplier_name") or self._supplier_name(
                store, product.get("supplier_id"), cache
            )
            rows.append(
                "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td>"
                "<td>{}</td><td>{}</td><td>{}</td></tr>".format(
                    _esc(product.get("sku")),
                    _esc(product.get("name")),
                    _esc(product.get("category")),
                    _esc(supplier),
                    _num(store.on_hand(product.get("id"))),
                    _esc(format_ils(_num(product.get("cost_agorot")))),
                    _esc(format_ils(_num(product.get("price_agorot")))),
                    "פעיל" if _num(product.get("active"), 1) else "לא פעיל",
                )
            )
        table = (
            "<table><thead><tr><th>מק\"ט</th><th>מוצר</th><th>קטגוריה</th>"
            "<th>ספק</th><th>במלאי</th><th>עלות</th><th>מחיר</th><th>סטטוס</th>"
            f"</tr></thead><tbody>{''.join(rows)}</tbody></table>"
            if rows
            else "<p>אין מוצרים עדיין.</p>"
        )
        self._page("מוצרים", table + self._action_forms(store))

    def _low_stock_page(self, store: Any) -> None:
        low = services.low_stock(store)
        plan = services.reorder_plan(store)
        parts = [self._low_stock_table(store, low)]
        if plan:
            parts.append("<h2>תוכנית הזמנה מחדש</h2>")
            for group in plan:
                parts.append(
                    "<h3>ספק: {} (זמן אספקה: {} ימים) — סה\"כ משוער: {}</h3>".format(
                        _esc(group.get("supplier_name") or "ללא ספק"),
                        _num(group.get("lead_time_days")),
                        _esc(format_ils(_num(group.get("est_total_agorot")))),
                    )
                )
                rows = []
                for item in group.get("items") or []:
                    rows.append(
                        "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
                            _esc(item.get("sku")),
                            _esc(item.get("name")),
                            _num(item.get("on_hand")),
                            _num(item.get("suggested_qty")),
                        )
                    )
                parts.append(
                    "<table><thead><tr><th>מק\"ט</th><th>מוצר</th><th>במלאי</th>"
                    f"<th>כמות מוצעת</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"
                )
        self._page("מלאי נמוך", "".join(parts))

    def _pos_page(self, store: Any) -> None:
        pos = store.list_pos()
        if not pos:
            self._page("הזמנות רכש", "<p>אין הזמנות רכש עדיין.</p>")
            return
        cache: dict = {}
        rows = []
        for po in pos:
            total = po.get("total_agorot")
            if total is None:
                try:
                    total = store.get_po(po.get("id")).get("total_agorot")
                except Exception:
                    total = None
            supplier = po.get("supplier_name") or self._supplier_name(
                store, po.get("supplier_id"), cache
            )
            status = _STATUS_HE.get(str(po.get("status")), str(po.get("status") or ""))
            rows.append(
                "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
                    _num(po.get("id")),
                    _esc(supplier),
                    _esc(status),
                    _esc(po.get("expected_date") or "—"),
                    _esc(format_ils(_num(total))) if total is not None else "—",
                )
            )
        table = (
            "<table><thead><tr><th>הזמנה</th><th>ספק</th><th>סטטוס</th>"
            "<th>תאריך צפוי</th><th>סכום</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>"
        )
        self._page("הזמנות רכש", table)

    # --- POST Actions -------------------------------------------------------
    @staticmethod
    def _form_int(form: dict[str, list[str]], *names: str) -> int:
        raw = ""
        for name in names:
            values = form.get(name)
            if values:
                raw = values[0].strip()
                break
        if not _INT_RE.match(raw) or len(raw.lstrip("-").lstrip("0")) > 13:
            raise StockDeskError(f"השדה {names[0]} חייב להיות מספר שלם תקין.")
        return int(raw)

    def _do_sale(self, store: Any, form: dict[str, list[str]]) -> None:
        product_id = self._form_int(form, "product_id")
        qty = self._form_int(form, "qty", "quantity")
        if qty <= 0:
            raise StockDeskError("כמות המכירה חייבת להיות חיובית.")
        services.record_sale(store, product_id, qty)
        # PRG: redirect instead of success page — a refresh won't resubmit.
        self._redirect_home()

    def _do_adjust(self, store: Any, form: dict[str, list[str]]) -> None:
        product_id = self._form_int(form, "product_id")
        new_on_hand = self._form_int(form, "to", "new_on_hand", "to_on_hand")
        if new_on_hand < 0:
            raise StockDeskError("המלאי החדש אינו יכול להיות שלילי.")
        services.adjust_stock(store, product_id, new_on_hand)
        self._redirect_home()
