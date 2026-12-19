"""Local web interface for PharmacyDesk Pro (standard library only).

Security model:

* Binding a non-localhost host without a token is refused (ValueError),
  and a non-localhost token must be at least 16 characters. Set the
  token through ``PHARMACYDESK_TOKEN`` when serving remotely.
* With a token configured, requests authenticate with an
  ``Authorization: Bearer <token>`` header, the ``pharmacydesk_token``
  cookie (HttpOnly, SameSite=Strict, Max-Age 12 hours), or a one-time
  ``?token=`` link that sets that cookie and immediately redirects
  (303) to the same URL with the token stripped, so the token does not
  linger in the address bar or history. All comparisons are
  constant-time. Money fields print as raw cents plus the formatted
  amount under their ``_cents`` name.
* Every form POST needs a CSRF token; Bearer-authenticated requests are
  exempt because they do not rely on ambient cookie credentials.
* The ``Host`` header must be localhost, a loopback address, or the
  configured bind host (DNS-rebinding guard). An explicit wildcard bind
  (``0.0.0.0``/``::``), which always requires a token, accepts any Host
  because clients reach it under the machine's LAN name or address.
* Responses carry a restrictive Content-Security-Policy, nosniff, and
  frame denial. All dynamic text is HTML-escaped, request bodies are
  capped at 1 MB, and error pages never show stack traces.
"""

import hashlib
import hmac
import html
import ipaddress
import secrets
import socket
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, parse_qsl, quote, unquote, urlencode, urlsplit

from .domain import CATEGORIES, PAYMENT_METHODS, format_cents
from .errors import PharmacyDeskError
from .reports import Reports
from .services import PharmacyService

MAX_BODY_BYTES = 1024 * 1024  # 1 MB
COOKIE_NAME = "pharmacydesk_token"
COOKIE_MAX_AGE = 12 * 60 * 60  # 12 hours
MIN_REMOTE_TOKEN_LENGTH = 16
_LOCAL_NAMES = {"localhost", "127.0.0.1", "::1"}

_CSS = """body { font-family: system-ui, sans-serif; margin: 2rem auto;
  max-width: 72rem; padding: 0 1rem; line-height: 1.45; }
nav a { margin-right: 1rem; }
table { border-collapse: collapse; margin: 1rem 0; }
th, td { border: 1px solid #999; padding: 0.3rem 0.6rem; text-align: left; }
label { display: block; margin: 0.4rem 0; }
fieldset { margin: 1rem 0; }
dl { display: grid; grid-template-columns: max-content auto; gap: 0.2rem 1rem; }
dt { font-weight: bold; }
"""


def _is_loopback_host(host):
    if not isinstance(host, str):
        return False
    name = host.strip().lower().strip("[]")
    if name in _LOCAL_NAMES:
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def make_server(store, host, port, token=None):
    """Create (but do not start) the web server for ``store``.

    Raises ValueError for an invalid port, or for a non-localhost bind
    without a token. Port 0 picks an ephemeral port (used by tests).
    """
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise ValueError("port must be an integer between 0 and 65535")
    if token is not None and not isinstance(token, str):
        raise ValueError("token must be a string or None")
    token = token or None
    if not _is_loopback_host(host) and token is None:
        raise ValueError(
            "Refusing to bind non-localhost host %r without a token; "
            "set PHARMACYDESK_TOKEN first" % (host,)
        )
    if (not _is_loopback_host(host)
            and len(token) < MIN_REMOTE_TOKEN_LENGTH):
        raise ValueError(
            "Refusing to bind non-localhost host %r with a token shorter"
            " than %d characters; set a longer PHARMACYDESK_TOKEN"
            % (host, MIN_REMOTE_TOKEN_LENGTH))

    server_class = ThreadingHTTPServer
    if isinstance(host, str) and ":" in host:
        class _IPv6Server(ThreadingHTTPServer):
            address_family = socket.AF_INET6

        server_class = _IPv6Server

    server = server_class((host, port), _Handler)
    server.daemon_threads = True
    server.store = store
    server.service = PharmacyService(store)
    server.reports = Reports(store)
    server.token = token
    server.configured_host = host.strip().lower().strip("[]") if isinstance(host, str) else ""
    server.allow_any_host = server.configured_host in ("0.0.0.0", "::", "")
    server.csrf_secret = secrets.token_bytes(32)
    return server


def serve(store, host, port, token=None):
    """Serve the web interface until interrupted (Ctrl+C)."""
    server = make_server(store, host, port, token=token)
    actual_port = server.server_address[1]
    print("PharmacyDesk Pro serving on http://%s:%d" % (host, actual_port),
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


class _FormError(Exception):
    """A form problem that should be shown to the user as a 400."""


def _esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def _format_value(key, value):
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value is None:
        return ""
    if isinstance(value, int) and isinstance(key, str) and key.endswith("_cents"):
        return "%d (%s)" % (value, format_cents(value))
    return str(value)


class _Handler(BaseHTTPRequestHandler):
    server_version = "PharmacyDeskPro"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # -- plumbing ---------------------------------------------------------
    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        pass  # Never log request lines: they may carry ?token= values.

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def do_HEAD(self):
        self._method_not_allowed(head_only=True)

    def do_PUT(self):
        self._method_not_allowed()

    def do_PATCH(self):
        self._method_not_allowed()

    def do_DELETE(self):
        self._method_not_allowed()

    def do_OPTIONS(self):
        self._method_not_allowed()

    def _method_not_allowed(self, head_only=False):
        self._set_cookie = None
        self._send(405, "Method not allowed.", "text/plain; charset=utf-8",
                   extra_headers=[("Allow", "GET, POST")], head_only=head_only)

    def _send(self, status, body, content_type, extra_headers=None,
              head_only=False):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", "default-src 'self'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        if getattr(self, "_set_cookie", None):
            self.send_header("Set-Cookie", self._set_cookie)
        for name, value in extra_headers or []:
            self.send_header(name, value)
        self.end_headers()
        if not head_only and body:
            self.wfile.write(body)
        self.close_connection = True

    def _send_html(self, status, body, extra_headers=None):
        self._send(status, body, "text/html; charset=utf-8",
                   extra_headers=extra_headers)

    def _redirect(self, location):
        self._send(303, "See %s" % location, "text/plain; charset=utf-8",
                   extra_headers=[("Location", location)])

    def _error_page(self, status, message, extra_headers=None):
        body = self._page("Error", "<p>%s</p>" % _esc(message))
        self._send_html(status, body, extra_headers=extra_headers)

    # -- security checks ----------------------------------------------------
    def _host_allowed(self):
        raw = self.headers.get("Host")
        if not raw:
            return False
        host = raw.strip()
        if host.startswith("["):
            end = host.find("]")
            if end == -1:
                return False
            host = host[1:end]
        elif ":" in host:
            host = host.split(":", 1)[0]
        host = host.strip().lower().rstrip(".")
        if not host:
            return False
        if getattr(self.server, "allow_any_host", False):
            return True
        if host in _LOCAL_NAMES or host == self.server.configured_host:
            return True
        return _is_loopback_host(host)

    @staticmethod
    def _tokens_match(expected, supplied):
        if expected is None or supplied is None:
            return False
        return hmac.compare_digest(
            expected.encode("utf-8"),
            supplied.encode("utf-8", "surrogateescape"),
        )

    def _authenticate(self, query):
        """Return (ok, method). Sets self._set_cookie for ?token= logins."""
        token = self.server.token
        if token is None:
            return True, "none"
        auth = self.headers.get("Authorization", "")
        scheme, _, credentials = auth.partition(" ")
        if scheme.lower() == "bearer" and self._tokens_match(
            token, credentials.strip()
        ):
            return True, "bearer"
        cookie_header = self.headers.get("Cookie", "")
        if cookie_header:
            jar = SimpleCookie()
            try:
                jar.load(cookie_header)
            except Exception:
                jar = SimpleCookie()
            morsel = jar.get(COOKIE_NAME)
            if morsel is not None and self._tokens_match(
                token, unquote(morsel.value)
            ):
                return True, "cookie"
        supplied = (query.get("token") or [None])[0]
        if supplied is not None and self._tokens_match(token, supplied):
            self._set_cookie = (
                "%s=%s; HttpOnly; SameSite=Strict; Path=/; Max-Age=%d"
                % (COOKIE_NAME, quote(token, safe=""), COOKIE_MAX_AGE)
            )
            return True, "query"
        return False, None

    def _csrf_token(self):
        identity = self.server.token or "anonymous"
        return hmac.new(
            self.server.csrf_secret,
            ("csrf:" + identity).encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def _csrf_valid(self, form):
        supplied = form.get("csrf_token", "")
        return hmac.compare_digest(
            self._csrf_token().encode("ascii"),
            supplied.encode("utf-8", "surrogateescape"),
        )

    # -- request handling ---------------------------------------------------
    def _handle(self):
        self._set_cookie = None
        try:
            self._dispatch()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            try:
                self._error_page(500, "Internal server error.")
            except Exception:
                pass

    def _dispatch(self):
        if not self._host_allowed():
            self._error_page(403, "Forbidden host.")
            return
        split = urlsplit(self.path)
        path = split.path
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/")
        query = parse_qs(split.query, keep_blank_values=True)
        ok, method = self._authenticate(query)
        if not ok:
            self._error_page(
                401, "Unauthorized. A valid token is required.",
                extra_headers=[("WWW-Authenticate", 'Bearer realm="PharmacyDesk Pro"')],
            )
            return
        if self.command == "GET":
            if "token" in query:
                remaining = [(key, value) for key, value
                             in parse_qsl(split.query, keep_blank_values=True)
                             if key != "token"]
                location = path
                if remaining:
                    location += "?" + urlencode(remaining)
                self._redirect(location)
                return
            self._handle_get(path)
        else:
            self._handle_post(path, method)

    def _handle_get(self, path):
        service = self.server.service
        reports = self.server.reports
        if path == "/style.css":
            self._send(200, _CSS, "text/css; charset=utf-8")
        elif path == "/":
            body = "<h2>Dashboard</h2>" + self._metrics(reports.dashboard())
            body += (
                "<p>Manage <a href=\"/products\">products</a>, "
                "<a href=\"/batches\">batches</a>, "
                "<a href=\"/prescriptions\">prescriptions and customers</a>, "
                "<a href=\"/sales\">sales</a>, or view "
                "<a href=\"/reports\">reports</a>.</p>"
            )
            self._send_html(200, self._page("Dashboard", body))
        elif path == "/products":
            body = "<h2>Products</h2>" + self._table(service.list_products())
            body += "<h3>Add product</h3>" + self._form("/products", [
                self._input("sku", "SKU", required=True),
                self._input("name", "Name", required=True),
                self._input("price", "Price", required=True),
                self._select("category", "Category", CATEGORIES),
                self._input("manufacturer", "Manufacturer"),
                self._input("unit", "Unit", value="unit"),
                self._input("cost", "Cost", value="0"),
                self._input("reorder_point", "Reorder point", type_="number",
                            value="0"),
                self._checkbox("taxable", "Taxable", checked=True),
                self._checkbox("requires_prescription",
                               "Requires prescription"),
                self._checkbox("controlled", "Controlled"),
            ], "Add product")
            self._send_html(200, self._page("Products", body))
        elif path == "/batches":
            body = "<h2>Batches</h2>" + self._table(
                service.list_batches(),
                extra_header="Quarantine",
                extra_cell=self._quarantine_cell,
            )
            body += "<h3>Receive batch</h3>" + self._form("/batches", [
                self._input("product_id", "Product ID", type_="number",
                            required=True),
                self._input("lot", "Lot", required=True),
                self._input("expiry_date", "Expiry date", type_="date",
                            required=True),
                self._input("quantity", "Quantity", type_="number",
                            required=True),
                self._input("supplier_id", "Supplier ID", type_="number"),
                self._input("cost", "Unit cost"),
                self._input("received_date", "Received date", type_="date"),
            ], "Receive batch")
            self._send_html(200, self._page("Batches", body))
        elif path == "/prescriptions":
            body = "<h2>Prescriptions</h2>" + self._table(
                service.list_prescriptions())
            body += "<h2>Customers</h2>" + self._table(service.list_customers())
            body += "<h3>Add customer</h3>" + self._form("/customers", [
                self._input("full_name", "Full name", required=True),
                self._input("email", "Email", type_="email"),
                self._input("phone", "Phone"),
                self._input("date_of_birth", "Date of birth", type_="date"),
                self._input("allergies", "Allergies"),
                self._input("notes", "Notes"),
            ], "Add customer")
            self._send_html(200, self._page("Prescriptions", body))
        elif path == "/sales":
            body = "<h2>Sales</h2>" + self._table(service.list_sales())
            body += "<h3>Create sale (single item)</h3>" + self._form("/sales", [
                self._input("product_id", "Product ID", type_="number",
                            required=True),
                self._input("quantity", "Quantity", type_="number",
                            required=True),
                self._input("customer_id", "Customer ID", type_="number"),
                self._input("prescription_id", "Prescription ID",
                            type_="number"),
                self._input("sale_date", "Sale date", type_="date"),
                self._input("payment_amount", "Payment amount (optional)"),
                self._select("payment_method", "Payment method",
                             PAYMENT_METHODS),
                self._input("notes", "Notes"),
            ], "Create sale")
            body += "<h3>Add payment</h3>" + self._form("/payments", [
                self._input("sale_id", "Sale ID", type_="number",
                            required=True),
                self._input("amount", "Amount", required=True),
                self._select("method", "Method", PAYMENT_METHODS),
                self._input("paid_date", "Paid date", type_="date"),
                self._input("reference", "Reference"),
            ], "Add payment")
            self._send_html(200, self._page("Sales", body))
        elif path == "/reports":
            body = "<h2>Reports</h2>"
            body += "<h3>Dashboard</h3>" + self._metrics(reports.dashboard())
            body += "<h3>Low stock</h3>" + self._table(reports.low_stock())
            body += "<h3>Expiry</h3>" + self._table(reports.expiry_report())
            body += "<h3>Arrears</h3>" + self._table(reports.arrears())
            body += "<h3>Prescriptions</h3>" + self._report_value(
                reports.prescription_report())
            body += "<h3>Suppliers</h3>" + self._table(reports.supplier_report())
            self._send_html(200, self._page("Reports", body))
        else:
            self._error_page(404, "Not found.")

    def _handle_post(self, path, auth_method):
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self._error_page(400, "Missing Content-Length.")
            return
        try:
            length = int(raw_length)
        except ValueError:
            self._error_page(400, "Invalid Content-Length.")
            return
        if length < 0:
            self._error_page(400, "Invalid Content-Length.")
            return
        if length > MAX_BODY_BYTES:
            self._error_page(413, "Request body too large.")
            return
        content_type = self.headers.get("Content-Type", "")
        if content_type and not content_type.lower().startswith(
            "application/x-www-form-urlencoded"
        ):
            self._error_page(415, "Unsupported content type.")
            return
        raw_body = self.rfile.read(length) if length else b""
        if len(raw_body) != length:
            self._error_page(400, "Incomplete request body.")
            return
        try:
            parsed = parse_qs(raw_body.decode("utf-8"), keep_blank_values=True)
        except (UnicodeDecodeError, ValueError):
            self._error_page(400, "Request body is not valid form data.")
            return
        form = {key: values[0] for key, values in parsed.items()}
        if auth_method != "bearer" and not self._csrf_valid(form):
            self._error_page(403, "Invalid or missing CSRF token.")
            return
        try:
            location = self._process_form(path, form)
        except _FormError as exc:
            self._error_page(400, str(exc))
            return
        except PharmacyDeskError as exc:
            self._error_page(400, str(exc))
            return
        except ValueError as exc:
            self._error_page(400, str(exc))
            return
        if location is None:
            self._error_page(404, "Not found.")
            return
        self._redirect(location)

    # -- form processing ------------------------------------------------------
    @staticmethod
    def _field(form, name):
        return (form.get(name) or "").strip()

    def _required(self, form, name, label):
        value = self._field(form, name)
        if not value:
            raise _FormError("%s is required." % label)
        return value

    def _int_field(self, form, name, label, required=False, default=None,
                   minimum=None):
        value = self._field(form, name)
        if not value:
            if required:
                raise _FormError("%s is required." % label)
            return default
        digits = value[1:] if value.startswith("-") else value
        if (not digits or len(digits) > 18
                or any(char not in "0123456789" for char in digits)):
            raise _FormError("%s must be an integer." % label)
        number = int(value)
        if minimum is not None and number < minimum:
            raise _FormError("%s must be at least %d." % (label, minimum))
        return number

    @staticmethod
    def _checkbox_value(form, name):
        return (form.get(name) or "").strip().lower() in ("on", "true", "1", "yes")

    def _process_form(self, path, form):
        """Run one form action; return the redirect path or None for 404."""
        service = self.server.service
        if path == "/products":
            service.add_product(
                self._required(form, "sku", "SKU"),
                self._required(form, "name", "Name"),
                self._required(form, "price", "Price"),
                category=self._field(form, "category") or "otc",
                manufacturer=self._field(form, "manufacturer"),
                unit=self._field(form, "unit") or "unit",
                cost=self._field(form, "cost") or "0",
                taxable=self._checkbox_value(form, "taxable"),
                requires_prescription=self._checkbox_value(
                    form, "requires_prescription"),
                controlled=self._checkbox_value(form, "controlled"),
                reorder_point=self._int_field(
                    form, "reorder_point", "Reorder point", default=0,
                    minimum=0),
            )
            return "/products"
        if path == "/batches":
            service.receive_batch(
                self._int_field(form, "product_id", "Product ID",
                                required=True, minimum=1),
                self._required(form, "lot", "Lot"),
                self._required(form, "expiry_date", "Expiry date"),
                self._int_field(form, "quantity", "Quantity", required=True,
                                minimum=1),
                supplier_id=self._int_field(form, "supplier_id", "Supplier ID",
                                            minimum=1),
                cost=self._field(form, "cost") or None,
                received_date=self._field(form, "received_date") or None,
            )
            return "/batches"
        if path == "/batches/quarantine":
            service.quarantine_batch(
                self._int_field(form, "batch_id", "Batch ID", required=True,
                                minimum=1),
                reason=self._field(form, "reason"),
            )
            return "/batches"
        if path == "/customers":
            service.add_customer(
                self._required(form, "full_name", "Full name"),
                email=self._field(form, "email"),
                phone=self._field(form, "phone"),
                date_of_birth=self._field(form, "date_of_birth"),
                allergies=self._field(form, "allergies"),
                notes=self._field(form, "notes"),
            )
            return "/prescriptions"
        if path == "/sales":
            payment = None
            amount = self._field(form, "payment_amount")
            if amount:
                payment = {
                    "amount": amount,
                    "method": self._field(form, "payment_method") or "cash",
                    "reference": "",
                }
            service.create_sale(
                [{
                    "product_id": self._int_field(
                        form, "product_id", "Product ID", required=True,
                        minimum=1),
                    "quantity": self._int_field(
                        form, "quantity", "Quantity", required=True, minimum=1),
                }],
                customer_id=self._int_field(form, "customer_id", "Customer ID",
                                            minimum=1),
                prescription_id=self._int_field(
                    form, "prescription_id", "Prescription ID", minimum=1),
                sale_date=self._field(form, "sale_date") or None,
                payment=payment,
                notes=self._field(form, "notes"),
            )
            return "/sales"
        if path == "/payments":
            service.add_payment(
                self._int_field(form, "sale_id", "Sale ID", required=True,
                                minimum=1),
                self._required(form, "amount", "Amount"),
                method=self._field(form, "method") or "cash",
                paid_date=self._field(form, "paid_date") or None,
                reference=self._field(form, "reference"),
            )
            return "/sales"
        return None

    # -- rendering --------------------------------------------------------------
    def _page(self, title, body):
        return (
            "<!DOCTYPE html>\n"
            "<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, "
            "initial-scale=1\">"
            "<title>%s - PharmacyDesk Pro</title>"
            "<link rel=\"stylesheet\" href=\"/style.css\"></head><body>"
            "<header><h1>PharmacyDesk Pro</h1><nav>"
            "<a href=\"/\">Dashboard</a>"
            "<a href=\"/products\">Products</a>"
            "<a href=\"/batches\">Batches</a>"
            "<a href=\"/prescriptions\">Prescriptions</a>"
            "<a href=\"/sales\">Sales</a>"
            "<a href=\"/reports\">Reports</a>"
            "</nav></header><main>%s</main></body></html>"
        ) % (_esc(title), body)

    def _metrics(self, values):
        if not isinstance(values, dict) or not values:
            return "<p>No data.</p>"
        rows = []
        for key, value in values.items():
            if isinstance(value, (list, dict)):
                continue
            rows.append("<dt>%s</dt><dd>%s</dd>"
                        % (_esc(key), _esc(_format_value(key, value))))
        return "<dl>%s</dl>" % "".join(rows)

    def _report_value(self, value):
        if isinstance(value, dict):
            body = self._metrics(value)
            for key, entry in value.items():
                if isinstance(entry, list):
                    body += "<h4>%s</h4>%s" % (_esc(key), self._table(entry))
                elif isinstance(entry, dict):
                    body += "<h4>%s</h4>%s" % (_esc(key), self._metrics(entry))
            return body
        if isinstance(value, list):
            return self._table(value)
        return "<p>%s</p>" % _esc(value)

    def _table(self, records, extra_header=None, extra_cell=None):
        records = [r for r in (records or []) if isinstance(r, dict)]
        if not records:
            return "<p>No records.</p>"
        columns = []
        for record in records:
            for key, value in record.items():
                if not isinstance(value, (list, dict)) and key not in columns:
                    columns.append(key)
        head = "".join("<th>%s</th>" % _esc(column) for column in columns)
        if extra_header:
            head += "<th>%s</th>" % _esc(extra_header)
        rows = []
        for record in records:
            cells = "".join(
                "<td>%s</td>" % _esc(_format_value(column, record.get(column)))
                for column in columns
            )
            if extra_cell is not None:
                cells += "<td>%s</td>" % extra_cell(record)
            rows.append("<tr>%s</tr>" % cells)
        return ("<table><thead><tr>%s</tr></thead><tbody>%s</tbody></table>"
                % (head, "".join(rows)))

    def _quarantine_cell(self, record):
        if record.get("status") != "active" or record.get("id") is None:
            return ""
        return (
            "<form method=\"post\" action=\"/batches/quarantine\">"
            "<input type=\"hidden\" name=\"csrf_token\" value=\"%s\">"
            "<input type=\"hidden\" name=\"batch_id\" value=\"%s\">"
            "<input type=\"text\" name=\"reason\" aria-label=\"Reason\">"
            "<button type=\"submit\">Quarantine</button></form>"
        ) % (_esc(self._csrf_token()), _esc(record["id"]))

    def _form(self, action, fields, submit_label):
        return (
            "<form method=\"post\" action=\"%s\">"
            "<input type=\"hidden\" name=\"csrf_token\" value=\"%s\">"
            "%s<button type=\"submit\">%s</button></form>"
        ) % (_esc(action), _esc(self._csrf_token()), "".join(fields),
             _esc(submit_label))

    @staticmethod
    def _input(name, label, type_="text", required=False, value=""):
        return (
            "<label>%s <input type=\"%s\" name=\"%s\" value=\"%s\"%s></label>"
        ) % (_esc(label), _esc(type_), _esc(name), _esc(value),
             " required" if required else "")

    @staticmethod
    def _select(name, label, options):
        rendered = "".join(
            "<option value=\"%s\">%s</option>" % (_esc(option), _esc(option))
            for option in options
        )
        return "<label>%s <select name=\"%s\">%s</select></label>" % (
            _esc(label), _esc(name), rendered)

    @staticmethod
    def _checkbox(name, label, checked=False):
        return (
            "<label><input type=\"checkbox\" name=\"%s\"%s> %s</label>"
        ) % (_esc(name), " checked" if checked else "", _esc(label))
