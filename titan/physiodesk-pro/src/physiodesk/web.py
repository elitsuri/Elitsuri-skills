"""Local web dashboard for PhysioDesk Pro (standard library only).

Binds to 127.0.0.1 by default and always requires an access token:
open ``http://127.0.0.1:8766/?token=<token>`` once and a session
cookie is set. All rendered values are HTML-escaped. Read-only pages:
dashboard, patients, today's appointments, treatment plans, arrears.

Every response carries ``Cache-Control: no-store``, a restrictive
``Content-Security-Policy`` (only the page's own inline style is
allowed) and ``X-Frame-Options: DENY``. Binding a non-loopback host
prints a warning and requires a token of at least 16 characters; a
shorter token on loopback also prints a warning. Prefer the
generated token and keep the dashboard on localhost: it shows
patient data and plain HTTP has no transport encryption.
"""

from __future__ import annotations

import html
import ipaddress
import re
import secrets
import socket
import sys
from datetime import date, timedelta
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import reports
from .cli import fmt_agorot
from .errors import PhysioError, ValidationError
from .services import PhysioService

MIN_TOKEN_LENGTH = 16

_NAV = (
    ("Dashboard", "/"),
    ("Patients", "/patients"),
    ("Appointments today", "/appointments"),
    ("Treatment plans", "/plans"),
    ("Arrears", "/arrears"),
)


def _esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _fmt_cell(key, value) -> str:
    if value is None:
        return "-"
    if key.endswith("_agorot") and isinstance(value, int):
        return _esc(fmt_agorot(value))
    return _esc(value)


def _table(rows, columns) -> str:
    if not rows:
        return "<p>No records.</p>"
    head = "".join(f"<th>{_esc(label)}</th>" for _key, label in columns)
    body = []
    for row in rows:
        cells = "".join(
            f"<td>{_fmt_cell(key, row.get(key))}</td>" for key, _label in columns)
        body.append(f"<tr>{cells}</tr>")
    return (f"<table><thead><tr>{head}</tr></thead>"
            f"<tbody>{''.join(body)}</tbody></table>")


def _page(title: str, body: str) -> bytes:
    nav = " | ".join(
        f'<a href="{_esc(path)}">{_esc(label)}</a>' for label, path in _NAV)
    document = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} - PhysioDesk Pro</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 2rem; color: #1c2733; }}
nav {{ margin-bottom: 1.5rem; }}
table {{ border-collapse: collapse; margin: 1rem 0; }}
th, td {{ border: 1px solid #c9d4de; padding: 0.35rem 0.6rem;
  text-align: left; font-size: 0.92rem; }}
th {{ background: #eef3f7; }}
.cards {{ display: flex; flex-wrap: wrap; gap: 1rem; }}
.card {{ border: 1px solid #c9d4de; border-radius: 8px; padding: 1rem;
  min-width: 10rem; background: #f8fbfd; }}
.card .value {{ font-size: 1.5rem; font-weight: 600; }}
</style></head>
<body>
<h1>PhysioDesk Pro</h1>
<nav>{nav}</nav>
<h2>{_esc(title)}</h2>
{body}
</body></html>"""
    return document.encode("utf-8")


class _Handler(BaseHTTPRequestHandler):
    server_version = "PhysioDeskPro/1.0"

    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        pass

    # -- auth ---------------------------------------------------------

    def _authenticated(self, query) -> bool:
        token = self.server.access_token
        supplied = (query.get("token") or [None])[0]
        # Compare as UTF-8 bytes: compare_digest on str raises
        # TypeError for non-ASCII input, which must be a plain 401,
        # never a crashed handler.
        if supplied and secrets.compare_digest(
                supplied.encode("utf-8", "surrogatepass"),
                token.encode("utf-8")):
            return True
        header = self.headers.get("Cookie", "")
        jar = cookies.SimpleCookie()
        try:
            jar.load(header)
        except cookies.CookieError:
            return False
        morsel = jar.get("physiodesk_token")
        return bool(morsel and secrets.compare_digest(
            morsel.value.encode("utf-8", "surrogatepass"),
            token.encode("utf-8")))

    def _send(self, status, body: bytes, extra_headers=()):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; "
            "base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'none'")
        self.send_header("X-Frame-Options", "DENY")
        for name, value in extra_headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    # -- routing --------------------------------------------------------

    def do_GET(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if not self._authenticated(query):
            self._send(401, _page(
                "Access token required",
                "<p>Open this dashboard with the access token printed at "
                "startup: <code>/?token=&lt;token&gt;</code></p>"))
            return
        extra = ()
        if (query.get("token") or [None])[0]:
            extra = (("Set-Cookie",
                      f"physiodesk_token={self.server.access_token}; "
                      "Path=/; HttpOnly; SameSite=Strict"),)
        try:
            body = self._render(parsed.path)
        except PhysioError as exc:
            self._send(500, _page("Error", f"<p>{_esc(exc)}</p>"), extra)
            return
        if body is None:
            self._send(404, _page("Not found", "<p>Unknown page.</p>"), extra)
            return
        self._send(200, body, extra)

    def do_POST(self):
        self._send(405, _page("Method not allowed",
                              "<p>This dashboard is read-only.</p>"))

    def _render(self, path):
        store = self.server.store
        service = PhysioService(store)
        if path == "/":
            data = reports.dashboard(store)
            cards = "".join(
                f'<div class="card"><div>{_esc(label)}</div>'
                f'<div class="value">{_fmt_cell(key, data[key])}</div></div>'
                for key, label in (
                    ("appointments_today", "Appointments today"),
                    ("completed_today", "Completed today"),
                    ("active_patients", "Active patients"),
                    ("active_plans", "Active plans"),
                    ("waiting_waitlist", "On waitlist"),
                    ("open_claims", "Open claims"),
                    ("arrears_agorot", "Arrears"),
                ))
            outcomes = reports.plan_outcomes(store)
            no_show = reports.no_show_report(store)
            body = (
                f'<div class="cards">{cards}</div>'
                f"<p>Plan completion rate: "
                f"{_esc(outcomes['completion_rate_pct'])}% "
                f"({_esc(outcomes['completed_plans'])}/"
                f"{_esc(outcomes['completion_denominator'])} closed plans). "
                f"Average pain improvement: "
                f"{_esc(outcomes['average_pain_improvement'])} "
                f"(n={_esc(outcomes['pain_sample_size'])}).</p>"
                f"<p>No-show rate: {_esc(no_show['no_show_rate_pct'])}% "
                f"({_esc(no_show['no_show'])}/{_esc(no_show['denominator'])} "
                f"outcomes).</p>")
            return _page(f"Dashboard - {data['date']}", body)
        if path == "/patients":
            rows = service.list_patients()
            return _page("Patients", _table(rows, [
                ("id", "ID"), ("name", "Name"), ("phone", "Phone"),
                ("birth_year", "Birth year"),
                ("referring_doctor", "Referring doctor"),
                ("insurer", "Insurer / HMO"),
                ("contraindications", "Contraindications"),
                ("active", "Active"),
            ]))
        if path == "/appointments":
            today = date.today()
            rows = service.list_appointments(
                date_from=today.isoformat(),
                date_to=(today + timedelta(days=1)).isoformat())
            return _page(f"Appointments - {today.isoformat()}",
                         _table(rows, [
                             ("start_at", "Start"), ("end_at", "End"),
                             ("patient_name", "Patient"),
                             ("therapist_name", "Therapist"),
                             ("treatment_name", "Treatment"),
                             ("room_name", "Room"), ("status", "Status"),
                             ("price_agorot", "Price"),
                         ]))
        if path == "/plans":
            rows = service.list_plans()
            return _page("Treatment plans", _table(rows, [
                ("id", "ID"), ("patient_id", "Patient ID"),
                ("diagnosis", "Diagnosis"), ("status", "Status"),
                ("used_sessions", "Used"),
                ("prescribed_sessions", "Prescribed"),
                ("remaining_sessions", "Remaining"),
                ("intake_pain", "Pain at intake"),
                ("latest_pain", "Latest pain"),
                ("progress_pct", "Progress %"),
                ("expires_on", "Expires"),
            ]))
        if path == "/arrears":
            data = reports.arrears(store)
            buckets = data["buckets_agorot"]
            summary = (
                f"<p>Total arrears: {_esc(fmt_agorot(data['total_agorot']))} "
                f"as of {_esc(data['as_of'])}. "
                f"0-30 days: {_esc(fmt_agorot(buckets['0_30']))}; "
                f"31-60: {_esc(fmt_agorot(buckets['31_60']))}; "
                f"61-90: {_esc(fmt_agorot(buckets['61_90']))}; "
                f"over 90: {_esc(fmt_agorot(buckets['over_90']))}.</p>")
            return _page("Arrears", summary + _table(data["items"], [
                ("charge_id", "Charge"), ("patient_name", "Patient"),
                ("description", "Description"),
                ("balance_agorot", "Balance"), ("due_on", "Due"),
                ("age_days", "Age (days)"), ("bucket", "Bucket"),
            ]))
        return None


def _is_loopback(host: str) -> bool:
    if host.lower() in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _validate_server_args(host, port, token, *, allow_ephemeral_port):
    """Validate host/port/token before binding; warn when risky.

    Returns the token to use (generated when not supplied). A
    supplied token must be printable ASCII without spaces or cookie
    separators, so it can be carried in a URL and a Set-Cookie header
    safely. Non-loopback hosts require a token of at least
    ``MIN_TOKEN_LENGTH`` characters and print a warning; a short
    token on loopback prints a warning too.
    """
    if not isinstance(host, str) or not host.strip():
        raise ValidationError(f"Invalid host: {host!r}.")
    host = host.strip()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", host):
            raise ValidationError(f"Invalid host: {host!r}.") from None
    minimum_port = 0 if allow_ephemeral_port else 1
    if isinstance(port, bool) or not isinstance(port, int) \
            or not minimum_port <= port <= 65535:
        raise ValidationError(
            f"port must be an integer between {minimum_port} and 65535 "
            f"(got {port!r}).")
    if token is None:
        token = secrets.token_urlsafe(24)
    elif not isinstance(token, str) or not token \
            or len(token) > 256 or any(
                ord(char) < 33 or ord(char) > 126 or char in ";," 
                for char in token):
        raise ValidationError(
            "token must be 1-256 printable ASCII characters without "
            "spaces, semicolons or commas.")
    if not _is_loopback(host):
        if len(token) < MIN_TOKEN_LENGTH:
            raise ValidationError(
                f"Refusing to bind non-loopback host {host!r} with a "
                f"token shorter than {MIN_TOKEN_LENGTH} characters. "
                "Use a longer --token (or omit it to generate one), "
                "and only expose the dashboard on a trusted network: "
                "it shows patient data over plain HTTP.")
        print(f"Warning: binding non-loopback host {host!r}; the "
              "dashboard shows patient data over plain HTTP. Only do "
              "this on a trusted network.", file=sys.stderr)
    elif len(token) < MIN_TOKEN_LENGTH:
        print(f"Warning: access token is shorter than "
              f"{MIN_TOKEN_LENGTH} characters; use a longer --token "
              "(or omit it to generate one).", file=sys.stderr)
    return host, port, token


def make_server(store, host: str = "127.0.0.1", port: int = 8766,
                token: str = None,
                _already_validated: bool = False) -> ThreadingHTTPServer:
    """Create (but do not start) the dashboard server.

    ``port=0`` asks the OS for an ephemeral port (used by tests).
    """
    if not _already_validated:
        host, port, token = _validate_server_args(
            host, port, token, allow_ephemeral_port=True)
    server_class = ThreadingHTTPServer
    try:
        if ipaddress.ip_address(host).version == 6:
            class _ServerV6(ThreadingHTTPServer):
                address_family = socket.AF_INET6
            server_class = _ServerV6
    except ValueError:
        pass
    server = server_class((host, port), _Handler)
    server.store = store
    server.access_token = token
    return server


def serve(store, host: str = "127.0.0.1", port: int = 8766,
          token: str = None) -> None:
    """Serve the dashboard until interrupted (Ctrl+C).

    The port must be in 1-65535; invalid host/port/token values
    raise :class:`ValidationError` before anything is bound.
    """
    host, port, token = _validate_server_args(
        host, port, token, allow_ephemeral_port=False)
    server = make_server(store, host=host, port=port, token=token,
                         _already_validated=True)
    actual_port = server.server_address[1]
    print(f"PhysioDesk Pro dashboard: http://{host}:{actual_port}/"
          f"?token={server.access_token}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopped.")
    finally:
        server.server_close()
