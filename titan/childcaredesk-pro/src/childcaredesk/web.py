"""Local web interface for ChildcareDesk Pro.

Standard-library ``http.server`` only; no external resources.  Access
requires a token, supplied once as ``?token=...`` (which sets an
HttpOnly, SameSite=Strict cookie), afterwards via that cookie or an
``Authorization: Bearer`` header.  Every POST form carries a CSRF token
derived from the auth token with HMAC-SHA256.  All user data is
HTML-escaped and every response carries strict security headers.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

from . import reports, services
from .domain import format_cents
from .errors import ConflictError, NotFoundError, ValidationError

COOKIE_NAME = "childcaredesk_token"
MAX_BODY_BYTES = 64 * 1024
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")

_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)

_STYLE = (
    "body{font-family:system-ui,sans-serif;margin:2rem auto;max-width:64rem;"
    "padding:0 1rem;color:#1c2733;background:#f7f9fb}"
    "h1{font-size:1.5rem}h2{font-size:1.15rem;margin-top:1.6rem}"
    "nav a{margin-right:1rem;color:#14508c}"
    "table{border-collapse:collapse;background:#fff;margin:.6rem 0}"
    "th,td{border:1px solid #cfd8e0;padding:.35rem .6rem;text-align:left;"
    "font-size:.92rem}"
    "th{background:#e9eff5}"
    "form{background:#fff;border:1px solid #cfd8e0;padding:.8rem 1rem;"
    "margin:.8rem 0}"
    "label{display:block;margin:.35rem 0;font-size:.92rem}"
    "input,select{margin-left:.4rem;padding:.25rem}"
    "button{margin-top:.5rem;padding:.4rem 1rem}"
    ".error{color:#8c1d1d}"
)


def _esc(value) -> str:
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def _csrf_token(token: str) -> str:
    return hmac.new(
        token.encode("utf-8"), b"childcaredesk-csrf", hashlib.sha256
    ).hexdigest()


def _tokens_match(supplied, expected: str) -> bool:
    if not supplied:
        return False
    return secrets.compare_digest(
        str(supplied).encode("utf-8"), expected.encode("utf-8"))


def _host_header_ok(host_header, bound_host: str) -> bool:
    """Reject DNS-rebinding style Host headers on loopback binds."""
    if bound_host not in LOOPBACK_HOSTS:
        return True
    if not host_header:
        return False
    host = host_header.strip()
    if host.startswith("["):
        end = host.find("]")
        if end == -1:
            return False
        hostname = host[1:end]
        rest = host[end + 1:]
        if rest and not (rest.startswith(":") and rest[1:].isdigit()):
            return False
    else:
        hostname, sep, port = host.rpartition(":")
        if sep:
            if not port.isdigit():
                return False
        else:
            hostname = host
    return hostname.lower() in LOOPBACK_HOSTS


def _format_cell(key, value) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if key.endswith("_cents") and isinstance(value, int):
        return format_cents(value)
    if isinstance(value, dict):
        return ", ".join(f"{k}={_format_cell(k, v)}" for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return ", ".join(_format_cell(key, v) for v in value)
    return str(value)


def _table(rows) -> str:
    if not rows:
        return "<p>(none)</p>"
    columns = []
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    head = "".join(f"<th>{_esc(c)}</th>" for c in columns)
    body_rows = []
    for row in rows:
        cells = "".join(
            f"<td>{_esc(_format_cell(c, row.get(c)))}</td>" for c in columns)
        body_rows.append(f"<tr>{cells}</tr>")
    return (f"<table><thead><tr>{head}</tr></thead>"
            f"<tbody>{''.join(body_rows)}</tbody></table>")


def _key_value_table(mapping) -> str:
    rows = [
        {"field": key, "value": _format_cell(key, value)}
        for key, value in mapping.items()
        if not isinstance(value, (dict, list))
    ]
    return _table(rows)


def _page(title, body) -> str:
    nav = "".join(
        f'<a href="{href}">{label}</a>'
        for href, label in (
            ("/", "Dashboard"), ("/groups", "Groups"),
            ("/children", "Children"), ("/attendance", "Attendance"),
            ("/charges", "Charges"), ("/waitlist", "Waitlist"),
            ("/reports", "Reports"),
        )
    )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        f"<title>{_esc(title)} - ChildcareDesk Pro</title>"
        f"<style>{_STYLE}</style></head><body>"
        f"<h1>ChildcareDesk Pro</h1><nav>{nav}</nav>{body}"
        "</body></html>\n"
    )


def _csrf_field(token) -> str:
    return (f'<input type="hidden" name="csrf_token" '
            f'value="{_esc(_csrf_token(token))}">')


def _check_out_form(token) -> str:
    return (
        "<h2>Check out</h2>"
        '<form method="post" action="/attendance/check-out">'
        + _csrf_field(token)
        + '<label>Attendance ID <input name="attendance_id" required></label>'
        '<label>Check-out time (HH:MM) '
        '<input name="check_out_time" required></label>'
        '<label>Guardian ID <input name="guardian_id" required></label>'
        '<button type="submit">Check out</button></form>'
    )


def _payment_form(token) -> str:
    methods = "".join(
        f'<option value="{m}">{m}</option>'
        for m in ("cash", "card", "transfer", "check", "other"))
    return (
        "<h2>Record payment</h2>"
        '<form method="post" action="/charges/pay">'
        + _csrf_field(token)
        + '<label>Charge ID <input name="charge_id" required></label>'
        '<label>Payment date <input name="payment_date" required '
        'placeholder="YYYY-MM-DD"></label>'
        '<label>Amount <input name="amount" required '
        'placeholder="100.00"></label>'
        f'<label>Method <select name="method">{methods}</select></label>'
        '<label>Reference <input name="reference"></label>'
        '<button type="submit">Record payment</button></form>'
    )


def _bill_month_form(token) -> str:
    return (
        "<h2>Generate monthly tuition</h2>"
        '<form method="post" action="/charges/bill-month">'
        + _csrf_field(token)
        + '<label>Period <input name="period" required '
        'placeholder="YYYY-MM"></label>'
        '<label>Due date <input name="due_date" required '
        'placeholder="YYYY-MM-DD"></label>'
        '<button type="submit">Generate tuition charges</button></form>'
    )


class _Handler(BaseHTTPRequestHandler):
    """Request handler; store/token/bound host live on the server."""

    server_version = "ChildcareDeskPro/1.0"
    protocol_version = "HTTP/1.1"
    timeout = 30  # socket timeout (seconds) for slow/stalled clients

    # -- plumbing --------------------------------------------------------
    def log_message(self, format, *args):  # keep the console quiet
        pass

    def _send(self, status, body, extra_headers=()):
        payload = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cache-Control", "no-store")
        for name, value in extra_headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _error_page(self, status, message, extra_headers=()):
        body = _page(
            "Error",
            f'<h2 class="error">Error</h2><p>{_esc(message)}</p>')
        self._send(status, body, extra_headers)

    def _redirect(self, location):
        self._send(303, _page("Done", f'<p>Done. <a href="{_esc(location)}">'
                                      "Continue</a></p>"),
                   (("Location", location),))

    # -- auth ------------------------------------------------------------
    def _authenticate(self, query):
        """Return (ok, set_cookie_header_or_None, via_query_token).

        A correct ``?token=`` authenticates and sets the cookie; the
        caller then redirects to the same path without the token so it
        does not linger in the URL/history. A wrong or empty
        ``?token=`` never overrides a valid cookie/Bearer header.
        """
        token = self.server.auth_token
        supplied = query.get("token", [None])[0]
        if supplied is not None and _tokens_match(supplied, token):
            cookie = (
                f"{COOKIE_NAME}={quote(token, safe='')}; HttpOnly; "
                "SameSite=Strict; Path=/"
            )
            return True, cookie, True
        auth = self.headers.get("Authorization", "")
        scheme, sep, credentials = auth.partition(" ")
        if sep and scheme.lower() == "bearer":
            if _tokens_match(credentials.strip(), token):
                return True, None, False
        for part in self.headers.get("Cookie", "").split(";"):
            name, sep, value = part.strip().partition("=")
            if sep and name == COOKIE_NAME:
                if _tokens_match(unquote(value), token):
                    return True, None, False
        return False, None, False

    # -- pages -----------------------------------------------------------
    def _dashboard_page(self):
        data = reports.dashboard(self.server.store)
        parts = ["<h2>Dashboard</h2>", _key_value_table(data)]
        for key in ("children_by_status", "attendance_today"):
            value = data.get(key)
            if isinstance(value, dict):
                parts.append(f"<h2>{_esc(key)}</h2>")
                parts.append(_key_value_table(value))
        groups = data.get("groups")
        if isinstance(groups, list):
            parts.append("<h2>Groups</h2>")
            parts.append(_table(groups))
        return _page("Dashboard", "".join(parts))

    def _reports_page(self, query):
        store = self.server.store
        parts = ["<h2>Reports</h2>"]
        sections = (
            ("Occupancy", reports.occupancy_report(store)),
            ("Staff ratio", reports.ratio_report(store)),
            ("Arrears", reports.arrears_report(store)),
            ("Waitlist", reports.waitlist_report(store)),
            ("Expiring documents and certifications",
             reports.expiry_report(store)),
            ("Enrolled children", reports.children_report(store)),
        )
        for title, data in sections:
            parts.append(f"<h2>{_esc(title)}</h2>")
            parts.append(self._render_report(data))
        period = query.get("period", [""])[0]
        parts.append("<h2>Billing by period</h2>")
        parts.append(
            '<form method="get" action="/reports">'
            '<label>Period <input name="period" placeholder="YYYY-MM" '
            f'value="{_esc(period)}"></label>'
            '<button type="submit">Show billing</button></form>')
        if period:
            parts.append(self._render_report(
                reports.billing_report(store, period)))
        return _page("Reports", "".join(parts))

    @staticmethod
    def _render_report(data) -> str:
        if isinstance(data, list):
            return _table(data)
        if isinstance(data, dict):
            parts = [_key_value_table(data)]
            for key, value in data.items():
                if isinstance(value, list) and value and isinstance(
                        value[0], dict):
                    parts.append(f"<h3>{_esc(key)}</h3>")
                    parts.append(_table(value))
                elif isinstance(value, dict):
                    parts.append(f"<h3>{_esc(key)}</h3>")
                    parts.append(_key_value_table(value))
            return "".join(parts)
        return f"<p>{_esc(data)}</p>"

    def _get_page(self, path, query):
        store = self.server.store
        token = self.server.auth_token
        if path == "/":
            return self._dashboard_page()
        if path == "/groups":
            body = "<h2>Groups</h2>" + _table(services.list_groups(store))
            return _page("Groups", body)
        if path == "/children":
            body = ("<h2>Children</h2>"
                    + _table(services.list_children(store)))
            return _page("Children", body)
        if path == "/attendance":
            body = ("<h2>Attendance</h2>"
                    + _table(services.list_attendance(store))
                    + _check_out_form(token))
            return _page("Attendance", body)
        if path == "/charges":
            body = ("<h2>Charges</h2>"
                    + _table(services.list_charges(store))
                    + _payment_form(token) + _bill_month_form(token))
            return _page("Charges", body)
        if path == "/waitlist":
            body = ("<h2>Waitlist</h2>"
                    + _table(services.list_waitlist(store)))
            return _page("Waitlist", body)
        if path == "/reports":
            return self._reports_page(query)
        return None

    # -- POST actions ----------------------------------------------------
    @staticmethod
    def _field(form, *names):
        for name in names:
            values = form.get(name)
            if values and values[0] != "":
                return values[0]
        return ""

    @staticmethod
    def _id_field(form, name):
        raw = _Handler._field(form, name)
        # ASCII digits only, bounded length before int(): non-ASCII
        # digits and huge inputs are a 400, never a crash.
        if (not raw or len(raw) > 18
                or not all("0" <= char <= "9" for char in raw)
                or int(raw) <= 0):
            raise ValidationError(f"{name} must be a positive integer")
        return int(raw)

    def _post_action(self, path, form):
        """Run one POST action; returns the redirect location."""
        store = self.server.store
        if path in ("/attendance/check-out", "/attendance/checkout"):
            attendance_id = self._id_field(form, "attendance_id")
            check_out_time = self._field(
                form, "check_out_time", "check_out", "time")
            guardian_id = self._id_field(form, "guardian_id")
            if not check_out_time:
                raise ValidationError(
                    "attendance_id, check_out_time and guardian_id "
                    "are required")
            services.check_out(store, attendance_id, check_out_time,
                               guardian_id)
            return "/attendance"
        if path in ("/charges/pay", "/charges/payment"):
            charge_id = self._id_field(form, "charge_id")
            payment_date = self._field(form, "payment_date", "date")
            amount = self._field(form, "amount")
            if not (payment_date and amount):
                raise ValidationError(
                    "charge_id, payment_date and amount are required")
            services.record_payment(
                store, charge_id, payment_date, amount,
                method=self._field(form, "method") or "cash",
                reference=self._field(form, "reference"),
                notes=self._field(form, "notes"))
            return "/charges"
        if path in ("/charges/bill-month", "/charges/generate-tuition",
                    "/billing/generate"):
            period = self._field(form, "period")
            due_date = self._field(form, "due_date", "due")
            if not (period and due_date):
                raise ValidationError("period and due_date are required")
            services.generate_monthly_tuition(store, period, due_date)
            return "/charges"
        return None

    # -- request entry points --------------------------------------------
    def _handle(self):
        """Dispatch one request; unexpected errors return 500.

        The connection is never dropped silently: any unhandled
        exception becomes a generic 500 page (no internals leaked).
        """
        try:
            self._dispatch()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:  # noqa: BLE001 - last-resort guard
            self.close_connection = True
            try:
                self._error_page(500, "Internal server error.")
            except Exception:  # noqa: BLE001 - socket already broken
                pass

    def _dispatch(self):
        parsed = urlparse(self.path)
        path = parsed.path or "/"
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/") or "/"
        query = parse_qs(parsed.query, keep_blank_values=True)

        if not _host_header_ok(self.headers.get("Host"),
                               self.server.bound_host):
            self.close_connection = True
            self._error_page(403, "Unrecognized Host header.")
            return

        ok, set_cookie, via_query_token = self._authenticate(query)
        extra = (("Set-Cookie", set_cookie),) if set_cookie else ()
        if ok and via_query_token and self.command in ("GET", "HEAD"):
            # Move the token out of the URL: set the cookie and
            # redirect to the same path (other query params kept).
            remaining = [
                (key, value)
                for key, values in query.items() if key != "token"
                for value in values
            ]
            location = path
            if remaining:
                location += "?" + urlencode(remaining)
            self._send(
                303,
                _page("Done", f'<p>Done. <a href="{_esc(location)}">'
                              "Continue</a></p>"),
                extra + (("Location", location),))
            return
        if not ok:
            self._error_page(
                401, "Authentication required. Open the link with your "
                "token once, or send an Authorization: Bearer header.",
                extra + (("WWW-Authenticate", "Bearer"),))
            return

        if self.command == "GET":
            try:
                page = self._get_page(path, query)
            except (ValidationError, NotFoundError, ConflictError) as exc:
                self._error_page(self._status_for(exc), str(exc), extra)
                return
            if page is None:
                self._error_page(404, "Page not found.", extra)
                return
            self._send(200, page, extra)
            return

        if self.command == "POST":
            self._handle_post(path, extra)
            return

        self._error_page(405, "Method not allowed.",
                         extra + (("Allow", "GET, POST"),))

    @staticmethod
    def _status_for(exc) -> int:
        if isinstance(exc, NotFoundError):
            return 404
        if isinstance(exc, ConflictError):
            return 409
        return 400

    def _handle_post(self, path, extra):
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            length = 0
        else:
            try:
                length = int(raw_length)
            except ValueError:
                self.close_connection = True
                self._error_page(400, "Invalid Content-Length.", extra)
                return
        if length < 0:
            self.close_connection = True
            self._error_page(400, "Invalid Content-Length.", extra)
            return
        if length > MAX_BODY_BYTES:
            # Reject without reading the oversized body.
            self.close_connection = True
            self._error_page(413, "Request body too large.", extra)
            return
        body = self.rfile.read(length) if length else b""
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            self._error_page(400, "Request body must be UTF-8.", extra)
            return
        form = parse_qs(text, keep_blank_values=True)

        supplied_csrf = form.get("csrf_token", [""])[0]
        if not _tokens_match(supplied_csrf,
                             _csrf_token(self.server.auth_token)):
            self._error_page(403, "Missing or invalid CSRF token.", extra)
            return

        try:
            location = self._post_action(path, form)
        except (ValidationError, NotFoundError, ConflictError) as exc:
            self._error_page(self._status_for(exc), str(exc), extra)
            return
        if location is None:
            self._error_page(404, "Page not found.", extra)
            return
        headers = extra + (("Location", location),)
        self._send(303, _page("Done", f'<p>Done. <a href="{_esc(location)}">'
                                      "Continue</a></p>"), headers)

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle
    do_PATCH = _handle
    do_DELETE = _handle
    do_HEAD = _handle
    do_OPTIONS = _handle


def make_server(store, host, port, token):
    """Create (but do not start) the ThreadingHTTPServer."""
    if not token or not isinstance(token, str):
        raise ValueError("a non-empty auth token is required")
    server = ThreadingHTTPServer((host, port), _Handler)
    server.daemon_threads = True
    server.store = store
    server.auth_token = token
    server.bound_host = host
    return server


def serve(store, host, port, token):
    """Serve the web interface until interrupted (Ctrl+C)."""
    server = make_server(store, host, port, token)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
