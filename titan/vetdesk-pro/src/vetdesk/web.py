"""Local web interface for VetDesk Pro.

Standard-library-only, server-rendered HTML plus a small JSON API.

Security model (see docs/SECURITY.md):
- Every request must carry the access token, via ``Authorization: Bearer``,
  a ``?token=`` query parameter, or the ``vetdesk_token`` cookie that is set
  after a valid ``?token=`` visit. Comparison uses ``hmac.compare_digest``.
- State-changing POSTs additionally require the custom header
  ``X-VetDesk-Request: 1`` on every POST; cookie authentication alone is
  never sufficient (a same-site page on another port could otherwise
  ride the ``SameSite=Strict`` cookie). JSON POSTs must also send
  ``Content-Type: application/json`` (415 otherwise). A token in a POST
  body/form is never accepted as sole authentication.
- The ``Host`` header must name a loopback host (DNS-rebinding defense),
  unless the server was explicitly bound to a non-loopback host.
- Request bodies are capped at 64 KiB; only GET and POST are supported.
- All user-supplied values rendered into HTML are escaped with
  ``html.escape``. No external resources are loaded.

The ``services``, ``reports`` and ``store`` modules are imported lazily
inside handlers so this module imports standalone.
"""

from __future__ import annotations

import datetime as _dt
import hmac
import html
import json
import os
import secrets
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

MAX_BODY_BYTES = 64 * 1024
COOKIE_NAME = "vetdesk_token"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}

_CSS = """
body{font-family:system-ui,-apple-system,'Segoe UI',sans-serif;margin:0;
 background:#f6f8f7;color:#1c2b26}
header{background:#17624a;color:#fff;padding:14px 22px}
header h1{margin:0;font-size:20px}
nav{background:#e3efe9;padding:8px 22px}
nav a{margin-right:16px;color:#17624a;text-decoration:none;font-weight:600}
main{max-width:980px;margin:22px auto;padding:0 18px 40px}
.card{background:#fff;border:1px solid #d7e2dc;border-radius:10px;
 padding:16px 20px;margin-bottom:16px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:14px}
.stat{font-size:28px;font-weight:700;color:#17624a}
.label{color:#5a6d64;font-size:13px;text-transform:uppercase;letter-spacing:.04em}
table{border-collapse:collapse;width:100%}
th,td{text-align:left;padding:7px 10px;border-bottom:1px solid #e3eae6}
th{color:#5a6d64;font-size:13px;text-transform:uppercase;letter-spacing:.03em}
a{color:#17624a}
.muted{color:#5a6d64}
""".strip()


# --------------------------------------------------------------------------
# Small shape-tolerant helpers (services/reports return plain dicts/lists,
# but tolerate attribute objects too).
# --------------------------------------------------------------------------

def _field(obj, *names, default=None):
    for name in names:
        if isinstance(obj, dict) and name in obj and obj[name] is not None:
            return obj[name]
        if obj is not None and not isinstance(obj, dict) and hasattr(obj, name):
            value = getattr(obj, name)
            if value is not None:
                return value
    return default


def _rows(value):
    """Normalize a report result into a list of row mappings/objects."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, dict):
        for key in ("items", "rows", "data", "results", "entries"):
            if isinstance(value.get(key), (list, tuple)):
                return list(value[key])
        for item in value.values():
            if isinstance(item, (list, tuple)):
                return list(item)
        return [value]
    return [value]


def _jsonable(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (_dt.date, _dt.datetime)):
        return value.isoformat()
    if hasattr(value, "__dict__"):
        return {k: _jsonable(v) for k, v in vars(value).items()
                if not k.startswith("_")}
    return str(value)


def _esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _money(cents) -> str:
    try:
        from .domain import format_cents
        return format_cents(int(cents))
    except Exception:
        try:
            cents = int(cents)
        except (TypeError, ValueError):
            return _esc(cents)
        sign = "-" if cents < 0 else ""
        cents = abs(cents)
        return f"{sign}{cents // 100}.{cents % 100:02d}"


def _today() -> str:
    return _dt.date.today().isoformat()


def _table(headers, rows_html, empty="Nothing to show."):
    if not rows_html:
        return f'<p class="muted">{_esc(empty)}</p>'
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = "".join(f"<tr>{row}</tr>" for row in rows_html)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _cells(*values):
    return "".join(f"<td>{_esc(v)}</td>" for v in values)


def _page(title, body_html):
    nav = (
        '<nav><a href="/">Dashboard</a><a href="/pets">Pets</a>'
        '<a href="/schedule">Schedule</a>'
        '<a href="/vaccinations/due">Vaccinations due</a>'
        '<a href="/arrears">Arrears</a><a href="/supplies">Supplies</a></nav>'
    )
    return (
        "<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{_esc(title)} - VetDesk Pro</title><style>{_CSS}</style></head>"
        f"<body><header><h1>VetDesk Pro</h1></header>{nav}"
        f"<main>{body_html}</main></body></html>"
    )


# --------------------------------------------------------------------------
# Server construction
# --------------------------------------------------------------------------

def _warn_if_short(supplied):
    if supplied and len(supplied) < 16:
        print("Warning: the configured VetDesk token is shorter than "
              "16 characters; use a long random token instead.",
              file=sys.stderr)


def _resolve_token(token):
    """Explicit arg wins, then $VETDESK_TOKEN, then a fresh random token."""
    if token:
        _warn_if_short(token)
        return token, False
    env_token = os.environ.get("VETDESK_TOKEN", "").strip()
    if env_token:
        _warn_if_short(env_token)
        return env_token, False
    return secrets.token_urlsafe(24), True


def make_server(db_path, host="127.0.0.1", port=8765, token=None):
    """Create (but do not start) the HTTP server. Tests use port 0."""
    resolved, generated = _resolve_token(token)
    handler = _make_handler(str(db_path), host, resolved)
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    server.vetdesk_token = resolved
    server.vetdesk_token_generated = generated
    return server


def serve(db_path, host="127.0.0.1", port=8765, token=None):
    """Run the local web UI until interrupted (Ctrl+C)."""
    server = make_server(db_path, host=host, port=port, token=token)
    actual_port = server.server_address[1]
    display_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    if server.vetdesk_token_generated:
        print(f"VetDesk Pro: http://{display_host}:{actual_port}/"
              f"?token={server.vetdesk_token}", flush=True)
        print("Keep this link private; it grants full access to clinic data.",
              flush=True)
    else:
        print(f"VetDesk Pro: http://{display_host}:{actual_port}/ "
              "(token supplied by configuration)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def _make_handler(db_path, bind_host, token):
    class Handler(BaseHTTPRequestHandler):
        server_version = "VetDeskPro/1.0"
        protocol_version = "HTTP/1.1"
        # Drop slow/idle connections instead of holding a thread forever.
        timeout = 30

        # -- plumbing -----------------------------------------------------
        def log_message(self, format, *args):  # keep stderr quiet
            pass

        def _send(self, status, body, content_type, extra_headers=()):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'unsafe-inline'")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            if status >= 400:
                # Error responses close the connection: the request body
                # may be unread, so keep-alive framing cannot be trusted.
                self.close_connection = True
                self.send_header("Connection", "close")
            for name, value in extra_headers:
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD" and body:
                self.wfile.write(body)

        def _send_html(self, status, title, body_html, extra=()):
            self._send(status, _page(title, body_html),
                       "text/html; charset=utf-8", extra)

        def _send_json(self, status, payload, extra=()):
            self._send(status, json.dumps(_jsonable(payload)),
                       "application/json; charset=utf-8", extra)

        def _send_text(self, status, message, extra=()):
            self._send(status, message, "text/plain; charset=utf-8", extra)

        # -- security checks ----------------------------------------------
        def _host_ok(self):
            host_header = (self.headers.get("Host") or "").strip().lower()
            if not host_header:
                return False
            hostname = host_header
            if hostname.startswith("["):
                end = hostname.find("]")
                hostname = hostname[:end + 1] if end != -1 else hostname
            elif ":" in hostname:
                hostname = hostname.rsplit(":", 1)[0]
            if hostname in _LOOPBACK_HOSTS:
                return True
            # Non-loopback bind (e.g. Docker): allow exactly that host.
            if bind_host not in _LOOPBACK_HOSTS and bind_host not in ("0.0.0.0", "::"):
                return hostname == bind_host.lower()
            if bind_host in ("0.0.0.0", "::"):
                # Explicitly exposed by the operator; token auth still
                # applies. Documented in docs/SECURITY.md.
                return True
            return False

        def _token_matches(self, candidate):
            if not candidate or not isinstance(candidate, str):
                return False
            # Compare encoded bytes: compare_digest on str raises for
            # non-ASCII input, which must be a plain 401, never a 500.
            return hmac.compare_digest(
                candidate.encode("utf-8", "surrogatepass"),
                token.encode("utf-8", "surrogatepass"),
            )

        def _auth(self, query):
            """Return (authenticated, via_cookie, set_cookie_header)."""
            authz = self.headers.get("Authorization") or ""
            if authz.startswith("Bearer ") and self._token_matches(authz[7:].strip()):
                return True, False, None
            cookie_header = self.headers.get("Cookie") or ""
            for part in cookie_header.split(";"):
                name, _, value = part.strip().partition("=")
                if name == COOKIE_NAME and self._token_matches(value.strip()):
                    return True, True, None
            query_token = (query.get("token") or [None])[0]
            if self._token_matches(query_token):
                cookie = (f"{COOKIE_NAME}={token}; HttpOnly; "
                          "SameSite=Strict; Path=/")
                return True, False, ("Set-Cookie", cookie)
            return False, False, None

        # -- request entry points ------------------------------------------
        def do_GET(self):
            self._dispatch()

        def do_POST(self):
            self._dispatch()

        def _method_not_allowed(self):
            self.close_connection = True
            self._send_text(405, "Method not allowed",
                            (("Allow", "GET, POST"),))

        do_PUT = _method_not_allowed
        do_DELETE = _method_not_allowed
        do_PATCH = _method_not_allowed
        do_HEAD = _method_not_allowed
        do_OPTIONS = _method_not_allowed

        def _dispatch(self):
            try:
                self._dispatch_inner()
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            except Exception:
                # Never leak a traceback or internal detail to the client.
                try:
                    self.close_connection = True
                    self._send_text(500, "Internal server error")
                except Exception:
                    pass

        def _dispatch_inner(self):
            # Reject ambiguous framing before anything else: duplicate
            # Content-Length or any Transfer-Encoding (request smuggling).
            lengths = self.headers.get_all("Content-Length") or []
            bad_length = False
            if len(lengths) == 1:
                try:
                    bad_length = int(lengths[0]) < 0
                except ValueError:
                    bad_length = True
            if len(lengths) > 1 or bad_length \
                    or self.headers.get("Transfer-Encoding"):
                self.close_connection = True
                self._send_text(400, "Bad Request: ambiguous body framing")
                return
            if not self._host_ok():
                self.close_connection = True
                self._send_text(403, "Forbidden: unrecognized Host header")
                return
            split = urlsplit(self.path)
            path = split.path.rstrip("/") or "/"
            query = parse_qs(split.query)
            authed, via_cookie, set_cookie = self._auth(query)
            if not authed:
                self.close_connection = True
                self._send_text(401, "Unauthorized")
                return
            extra = (set_cookie,) if set_cookie else ()
            if self.command == "POST":
                # CSRF defense: the custom header is required on EVERY
                # POST. Cookie auth alone is not enough (a same-site
                # page on another port would still send the cookie),
                # Bearer/query token alone is not enough either, and a
                # token inside the POST body is never sole auth.
                if self.headers.get("X-VetDesk-Request") != "1":
                    self.close_connection = True
                    self._send_text(
                        403, "Forbidden: missing X-VetDesk-Request header")
                    return
                content_type = (
                    self.headers.get("Content-Type") or ""
                ).split(";")[0].strip().lower()
                if content_type != "application/json":
                    self.close_connection = True
                    self._send_text(
                        415, "Unsupported Media Type: "
                        "Content-Type must be application/json")
                    return
                body = self._read_body()
                if body is None:
                    return  # error response already sent
                self._handle_post(path, query, body, extra)
            else:
                self._handle_get(path, query, extra)

        def _read_body(self):
            raw_length = self.headers.get("Content-Length")
            if raw_length is None:
                return b""
            try:
                length = int(raw_length)
            except ValueError:
                self.close_connection = True
                self._send_text(400, "Bad Request: invalid Content-Length")
                return None
            if length < 0:
                self.close_connection = True
                self._send_text(400, "Bad Request: invalid Content-Length")
                return None
            if length > MAX_BODY_BYTES:
                self.close_connection = True
                self._send_text(413, "Payload Too Large")
                return None
            return self.rfile.read(length) if length else b""

        # -- error mapping ---------------------------------------------------
        def _map_error(self, exc, extra):
            from .errors import ConflictError, NotFoundError, ValidationError
            if isinstance(exc, ValidationError):
                self._send_json(400, {"error": str(exc)}, extra)
            elif isinstance(exc, NotFoundError):
                self._send_json(404, {"error": str(exc)}, extra)
            elif isinstance(exc, ConflictError):
                self._send_json(409, {"error": str(exc)}, extra)
            else:
                raise exc

        # -- GET routes -------------------------------------------------------
        def _handle_get(self, path, query, extra):
            from . import reports
            from .errors import NotFoundError, ValidationError
            from .store import Store

            today = _today()
            date = (query.get("date") or [today])[0] or today
            try:
                with Store(db_path) as store:
                    if path == "/":
                        data = reports.dashboard(store, today)
                        due = _rows(reports.vaccination_due(store, today))
                        low = _rows(reports.low_stock(store))
                        todays = _rows(reports.schedule(store, today))
                        self._send_html(200, "Dashboard",
                                        _dashboard_html(data, due, low, todays),
                                        extra)
                    elif path == "/pets":
                        pets = store.list_pets()
                        owners = {str(_field(o, "id")): o
                                  for o in store.list_owners(include_archived=True)}
                        self._send_html(200, "Pets",
                                        _pets_html(pets, owners), extra)
                    elif path == "/pet":
                        pet_id = _require_int_id(query)
                        detail = _pet_detail(store, pet_id)
                        self._send_html(200, "Pet", _pet_html(detail), extra)
                    elif path == "/schedule":
                        rows = _rows(reports.schedule(store, date))
                        self._send_html(200, "Schedule",
                                        _schedule_html(rows, date), extra)
                    elif path == "/vaccinations/due":
                        rows = _rows(reports.vaccination_due(store, today))
                        self._send_html(200, "Vaccinations due",
                                        _vaccinations_html(rows), extra)
                    elif path == "/arrears":
                        rows = _rows(reports.arrears(store))
                        self._send_html(200, "Arrears",
                                        _arrears_html(rows), extra)
                    elif path == "/supplies":
                        rows = store.list_supplies()
                        self._send_html(200, "Supplies",
                                        _supplies_html(rows), extra)
                    elif path == "/api/dashboard":
                        self._send_json(200, reports.dashboard(store, today), extra)
                    elif path == "/api/pets":
                        self._send_json(200, {"pets": store.list_pets()}, extra)
                    elif path == "/api/pet":
                        pet_id = _require_int_id(query)
                        self._send_json(200, _pet_detail(store, pet_id), extra)
                    elif path == "/api/schedule":
                        self._send_json(
                            200, {"date": date,
                                  "appointments": _rows(reports.schedule(store, date))},
                            extra)
                    elif path == "/api/vaccinations/due":
                        self._send_json(
                            200, {"vaccinations": _rows(
                                reports.vaccination_due(store, today))}, extra)
                    elif path == "/api/arrears":
                        self._send_json(
                            200, {"arrears": _rows(reports.arrears(store))}, extra)
                    else:
                        self._send_text(404, "Not Found", extra)
            except (ValidationError, NotFoundError) as exc:
                status = 400 if isinstance(exc, ValidationError) else 404
                if path.startswith("/api/"):
                    self._send_json(status, {"error": str(exc)}, extra)
                else:
                    self._send_text(status, str(exc) or "Error", extra)

        # -- POST routes -------------------------------------------------------
        def _handle_post(self, path, query, body, extra):
            from . import services
            from .errors import VetDeskError
            from .store import Store

            if path not in ("/api/appointments", "/api/appointments/status",
                            "/api/payments"):
                self._send_text(404, "Not Found", extra)
                return
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
            except (ValueError, UnicodeDecodeError):
                self._send_json(400, {"error": "Request body must be valid JSON"},
                                extra)
                return
            if not isinstance(payload, dict):
                self._send_json(400, {"error": "Request body must be a JSON object"},
                                extra)
                return
            try:
                with Store(db_path) as store:
                    if path == "/api/appointments":
                        result = services.book_appointment(
                            store,
                            _payload_int(payload, "pet_id"),
                            _payload_int(payload, "vet_id"),
                            payload.get("starts_at"),
                            payload.get("ends_at"),
                            payload.get("reason", ""),
                            payload.get("notes", ""),
                        )
                        self._send_json(201, {"appointment": result}, extra)
                    elif path == "/api/appointments/status":
                        result = services.set_appointment_status(
                            store,
                            _payload_int(payload, "id", "appointment_id"),
                            payload.get("status"),
                        )
                        self._send_json(200, {"appointment": result}, extra)
                    else:  # /api/payments
                        result = services.record_payment(
                            store,
                            _payload_int(payload, "pet_id"),
                            _payload_int(payload, "amount_cents"),
                            payload.get("method", ""),
                            payload.get("paid_date") or _today(),
                            payload.get("note", ""),
                        )
                        self._send_json(201, {"payment": result}, extra)
            except VetDeskError as exc:
                self._map_error(exc, extra)

    return Handler


def _require_int_id(query):
    from .errors import ValidationError
    raw = (query.get("id") or [None])[0]
    if raw is None:
        raise ValidationError("Missing required parameter: id")
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ValidationError("Parameter id must be an integer")


def _payload_int(payload, *names):
    from .errors import ValidationError
    for name in names:
        if name in payload and payload[name] is not None:
            value = payload[name]
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValidationError(f"Field {name} must be an integer")
            return value
    raise ValidationError(f"Missing required field: {names[0]}")


def _pet_detail(store, pet_id):
    from . import services
    return services.pet_detail(store, pet_id)


# --------------------------------------------------------------------------
# HTML rendering (every user value escaped)
# --------------------------------------------------------------------------

def _dashboard_html(data, due, low, todays):
    counts = _field(data, "counts", default={}) or {}
    if not isinstance(counts, dict):
        counts = {}
    def count(*names):
        for name in names:
            if name in counts:
                return counts[name]
            value = _field(data, name)
            if value is not None:
                return value
        return "-"
    arrears_total = _field(
        data, "arrears_total_cents", "total_arrears_cents",
        "arrears_cents", "outstanding_cents")
    overdue = _field(data, "overdue_vaccinations", "vaccinations_overdue",
                     "overdue_vaccination_count")
    if overdue is None:
        overdue = sum(1 for row in due
                      if _field(row, "overdue", "is_overdue"))
    stats = [
        ("Owners", count("owners", "owner_count", "owners_count")),
        ("Pets", count("pets", "pet_count", "pets_count")),
        ("Staff", count("staff", "staff_count")),
        ("Appointments today",
         count("appointments_today", "today_appointments") if
         count("appointments_today", "today_appointments") != "-"
         else len(todays)),
        ("Overdue vaccinations", overdue),
        ("Low-stock supplies", len(low)),
        ("Arrears total",
         _money(arrears_total) if arrears_total is not None else "-"),
    ]
    cards = "".join(
        f'<div class="card"><div class="label">{_esc(label)}</div>'
        f'<div class="stat">{_esc(value)}</div></div>'
        for label, value in stats)
    return (
        f"<h2>Dashboard</h2><div class=\"grid\">{cards}</div>"
        f'<div class="card"><h3>Today\'s schedule</h3>'
        f"{_schedule_table(todays)}</div>"
        f'<div class="card"><h3>Vaccinations due</h3>'
        f"{_vaccinations_table(due)}</div>"
        f'<div class="card"><h3>Low stock</h3>{_supplies_table(low)}</div>'
    )


def _pets_html(pets, owners):
    rows = []
    for pet in pets:
        owner = owners.get(str(_field(pet, "owner_id")), {})
        pet_id = _field(pet, "id")
        name = _esc(_field(pet, "name", default=""))
        rows.append(
            f'<td><a href="/pet?id={_esc(pet_id)}">{name}</a></td>'
            + _cells(_field(pet, "species", default=""),
                     _field(pet, "breed", default=""),
                     _field(owner, "name", default=""),
                     _field(pet, "birth_date", "date_of_birth", default="")))
    table = _table(["Name", "Species", "Breed", "Owner", "Birth date"],
                   rows, "No pets yet.")
    return f"<h2>Pets</h2><div class=\"card\">{table}</div>"


def _pet_html(detail):
    pet = _field(detail, "pet", default=detail)
    owner = _field(detail, "owner", default={}) or {}
    balance = _field(detail, "balance_cents", "balance")
    vaccinations = _rows(_field(detail, "vaccinations", default=[]))
    charges = _rows(_field(detail, "charges", "invoices", default=[]))
    payments = _rows(_field(detail, "payments", default=[]))
    appointments = _rows(_field(detail, "appointments", default=[]))

    vacc_rows = [_cells(_field(v, "vaccine_type", "vaccine", "name", default=""),
                        _field(v, "given_date", "administered_date", "date",
                               default=""),
                        _field(v, "due_date", "next_due_date", "expires_date",
                               default=""))
                 for v in vaccinations]
    charge_rows = [_cells(_field(c, "description", "item", default=""),
                          _field(c, "charge_date", "date", "charged_date", "created_at",
                                 default=""),
                          _money(_field(c, "total_cents", "amount_cents", default=0)))
                   for c in charges]
    payment_rows = [_cells(_field(p, "paid_date", "date", default=""),
                           _field(p, "method", default=""),
                           _money(_field(p, "amount_cents", default=0)),
                           _field(p, "note", default=""))
                    for p in payments]
    appt_rows = [_cells(_field(a, "starts_at", default=""),
                        _field(a, "ends_at", default=""),
                        _field(a, "reason", default=""),
                        _field(a, "status", default=""))
                 for a in appointments]
    balance_html = (f"<p><strong>Balance:</strong> {_esc(_money(balance))}</p>"
                    if balance is not None else "")
    return (
        f"<h2>{_esc(_field(pet, 'name', default='Pet'))}</h2>"
        '<div class="card">'
        f"<p><strong>Species:</strong> {_esc(_field(pet, 'species', default=''))} "
        f"<strong>Breed:</strong> {_esc(_field(pet, 'breed', default=''))}</p>"
        f"<p><strong>Owner:</strong> {_esc(_field(owner, 'name', default=''))} "
        f"{_esc(_field(owner, 'phone', default=''))} "
        f"{_esc(_field(owner, 'email', default=''))}</p>"
        f"{balance_html}</div>"
        f'<div class="card"><h3>Vaccinations</h3>'
        f"{_table(['Vaccine', 'Given', 'Due'], vacc_rows, 'No vaccinations recorded.')}</div>"
        f'<div class="card"><h3>Charges</h3>'
        f"{_table(['Description', 'Date', 'Amount'], charge_rows, 'No charges.')}</div>"
        f'<div class="card"><h3>Payments</h3>'
        f"{_table(['Date', 'Method', 'Amount', 'Note'], payment_rows, 'No payments.')}</div>"
        f'<div class="card"><h3>Appointments</h3>'
        f"{_table(['Starts', 'Ends', 'Reason', 'Status'], appt_rows, 'No appointments.')}</div>"
    )


def _schedule_table(rows):
    rendered = [_cells(_field(a, "starts_at", "start", default=""),
                       _field(a, "ends_at", "end", default=""),
                       _field(a, "pet_name", "pet", default=""),
                       _field(a, "vet_name", "vet", "staff_name", default=""),
                       _field(a, "reason", default=""),
                       _field(a, "status", default=""))
                for a in rows]
    return _table(["Starts", "Ends", "Pet", "Vet", "Reason", "Status"],
                  rendered, "No appointments.")


def _schedule_html(rows, date):
    return (f"<h2>Schedule for {_esc(date)}</h2>"
            f'<div class="card">{_schedule_table(rows)}</div>')


def _vaccinations_table(rows):
    rendered = [_cells(_field(v, "pet_name", "pet", default=""),
                       _field(v, "vaccine_type", "vaccine", "name", default=""),
                       _field(v, "due_date", "next_due_date", default=""),
                       _field(v, "owner_name", "owner", default=""),
                       "Overdue" if _field(v, "overdue", "is_overdue") else "Due soon")
                for v in rows]
    return _table(["Pet", "Vaccine", "Due date", "Owner", "Status"],
                  rendered, "No vaccinations due.")


def _vaccinations_html(rows):
    return ("<h2>Vaccinations due</h2>"
            f'<div class="card">{_vaccinations_table(rows)}</div>')


def _arrears_table(rows):
    rendered = []
    for row in rows:
        pet_id = _field(row, "pet_id", "id")
        name = _esc(_field(row, "pet_name", "pet", "name", default=""))
        name_cell = (f'<td><a href="/pet?id={_esc(pet_id)}">{name}</a></td>'
                     if pet_id is not None else f"<td>{name}</td>")
        rendered.append(
            name_cell
            + _cells(_field(row, "owner_name", "owner", default=""),
                     _money(_field(row, "balance_cents", "amount_cents",
                                   "arrears_cents", default=0))))
    return _table(["Pet", "Owner", "Balance owed"], rendered,
                  "No outstanding balances.")


def _arrears_html(rows):
    return f"<h2>Arrears</h2><div class=\"card\">{_arrears_table(rows)}</div>"


def _supplies_table(rows):
    rendered = [_cells(_field(s, "name", "item", default=""),
                       _field(s, "stock_qty", "quantity", "stock", "on_hand", default=""),
                       _field(s, "reorder_level", "min_level", "threshold",
                              default=""),
                       _field(s, "unit", default=""))
                for s in rows]
    return _table(["Item", "Quantity", "Reorder level", "Unit"],
                  rendered, "No supplies recorded.")


def _supplies_html(rows):
    return f"<h2>Supplies</h2><div class=\"card\">{_supplies_table(rows)}</div>"


__all__ = ["serve", "make_server", "MAX_BODY_BYTES", "COOKIE_NAME"]
