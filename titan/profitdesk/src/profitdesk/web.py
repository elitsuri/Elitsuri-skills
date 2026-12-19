"""Local Hebrew RTL web UI (standard library only).

Security model (same pattern as sibling TITAN products):
* A token of at least 16 characters is mandatory; the server refuses
  to start without one. The token comes from the environment, never
  from a URL or a command-line argument.
* Auth is ``Authorization: Bearer <token>`` or a session cookie issued
  by ``POST /login``. Comparison uses ``hmac.compare_digest``.
* Every POST requires a CSRF token: an HMAC, under a random per-server
  secret (never the auth token), of the session/anonymous id.
* The ``Host`` header must be on an allowlist (bind host plus
  loopback names by default), blocking DNS-rebinding attacks.
* Bodies are capped, only GET/POST are accepted, all user data is
  HTML-escaped, errors show no tracebacks, request logging is off,
  and responses carry a restrictive CSP and related headers.
* Failed logins are throttled per client IP with a small delay.

User-facing strings are Hebrew with ``dir="rtl"``; that is the
product feature. Code and comments stay English.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .domain import (
    Analysis,
    BusinessType,
    Product,
    Settings,
    analyze,
    format_ils,
    format_percent,
    format_roas,
)
from .errors import ProfitDeskError, ValidationError
from .io_csv import export_csv
from .services import build_dashboard
from .store import Store

__all__ = ["MAX_BODY_BYTES", "MIN_TOKEN_LENGTH", "make_server", "serve"]

MAX_BODY_BYTES = 256 * 1024
MIN_TOKEN_LENGTH = 16
SESSION_TTL_SECONDS = 12 * 60 * 60
MAX_SESSIONS = 1000
MAX_HANDLER_THREADS = 32
LOGIN_FAILURES_BEFORE_DELAY = 10
_SESSION_COOKIE = "pd_session"
_ANON_COOKIE = "pd_anon"

_LIGHT_HE = {"green": "ירוק", "yellow": "צהוב", "red": "אדום"}
_LIGHT_CLASS = {"green": "ok", "yellow": "warn", "red": "bad"}

_FIELDS = [
    ("sku", "מק״ט (SKU)", "text"),
    ("name", "שם המוצר", "text"),
    ("sale_price_incl_vat", "מחיר מכירה כולל מע״מ (₪)", "number"),
    ("product_cost", "עלות מוצר כולל מע״מ (₪)", "number"),
    ("shipping_cost", "עלות משלוח כולל מע״מ (₪)", "number"),
    ("packaging_cost", "עלות אריזה כולל מע״מ (₪)", "number"),
    ("payment_fee_percent", "עמלת סליקה (% מהסכום הכולל)", "number"),
    ("returns_percent", "אחוז החזרות (%)", "number"),
    ("ad_cost_per_sale", "עלות פרסום ממוצעת למכירה (₪)", "number"),
    ("monthly_units", "יחידות צפויות בחודש", "number"),
]


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _money(value: Any) -> str:
    return f'<span dir="ltr">{_e(format_ils(value))}</span>'


_CSS = """
body{font-family:system-ui,Arial,sans-serif;margin:2rem auto;max-width:1100px;
padding:0 1rem;background:#f7f7f5;color:#1c1c1c}
h1{font-size:1.6rem} table{border-collapse:collapse;width:100%;background:#fff}
th,td{border:1px solid #ddd;padding:.5rem;text-align:right}
.ok{background:#dff3e2}.warn{background:#fdf0d0}.bad{background:#fbe0e0}
.card{background:#fff;border:1px solid #ddd;border-radius:10px;padding:1rem;margin:1rem 0}
label{display:block;margin:.6rem 0 .2rem} input,select{padding:.45rem;width:100%;
box-sizing:border-box} button{padding:.55rem 1.1rem;margin:.6rem 0 0 .4rem;cursor:pointer}
.err{background:#fbe0e0;border:1px solid #d99;padding:.7rem;border-radius:8px}
.note{color:#555;font-size:.9rem} a{color:#1458a6}
"""


def _page(title: str, body: str) -> bytes:
    document = (
        "<!DOCTYPE html><html lang=\"he\" dir=\"rtl\"><head>"
        "<meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{_e(title)} - ProfitDesk</title><style>{_CSS}</style></head>"
        f"<body>{body}</body></html>"
    )
    return document.encode("utf-8")


def _normalize_host(raw: str) -> Optional[str]:
    host = raw.strip().lower()
    if not host or any(ch in host for ch in " /\\@"):
        return None
    if host.startswith("["):
        end = host.find("]")
        if end == -1:
            return None
        return host[1:end]
    return host.split(":", 1)[0]


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, *, store, token, allowed_hosts,
                 secure_cookies):
        super().__init__(address, handler)
        self.store = store
        self.token_bytes = token.encode("utf-8")
        self.allowed_hosts = allowed_hosts
        self.secure_cookies = secure_cookies
        self.secret = secrets.token_bytes(32)
        self.sessions: dict[str, float] = {}
        self.lock = threading.RLock()
        self.semaphore = threading.BoundedSemaphore(MAX_HANDLER_THREADS)
        self.login_failures: dict[str, int] = {}

    def csrf_for(self, label: str) -> str:
        return hmac.new(
            self.secret, label.encode("utf-8"), hashlib.sha256
        ).hexdigest()

    def new_session(self) -> str:
        session_id = secrets.token_urlsafe(32)
        now = time.time()
        with self.lock:
            expired = [k for k, exp in self.sessions.items() if exp < now]
            for key in expired:
                del self.sessions[key]
            while len(self.sessions) >= MAX_SESSIONS:
                self.sessions.pop(next(iter(self.sessions)))
            self.sessions[session_id] = now + SESSION_TTL_SECONDS
        return session_id

    def session_valid(self, session_id: Optional[str]) -> bool:
        if not session_id:
            return False
        with self.lock:
            expiry = self.sessions.get(session_id)
            if expiry is None:
                return False
            if expiry < time.time():
                del self.sessions[session_id]
                return False
            return True

    def drop_session(self, session_id: Optional[str]) -> None:
        if session_id:
            with self.lock:
                self.sessions.pop(session_id, None)


class _Handler(BaseHTTPRequestHandler):
    server: _Server  # type: ignore[assignment]
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:  # never log requests
        pass

    # -- plumbing -----------------------------------------------------
    def _send(self, status: int, body: bytes, content_type: str,
              extra: Optional[dict[str, str]] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; "
            "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _html(self, status: int, title: str, body: str,
              extra: Optional[dict[str, str]] = None) -> None:
        self._send(status, _page(title, body),
                   "text/html; charset=utf-8", extra)

    def _redirect(self, location: str,
                  extra: Optional[dict[str, str]] = None) -> None:
        headers = {"Location": location}
        headers.update(extra or {})
        self._send(303, b"", "text/html; charset=utf-8", headers)

    def _cookie(self, name: str, value: str, max_age: int) -> str:
        cookie = (
            f"{name}={value}; Path=/; HttpOnly; SameSite=Strict; "
            f"Max-Age={max_age}"
        )
        if self.server.secure_cookies:
            cookie += "; Secure"
        return cookie

    def _cookies(self) -> dict[str, str]:
        result = {}
        for part in (self.headers.get("Cookie") or "").split(";"):
            if "=" in part:
                key, value = part.strip().split("=", 1)
                result[key] = value
        return result

    def _host_ok(self) -> bool:
        host = _normalize_host(self.headers.get("Host") or "")
        return host is not None and host in self.server.allowed_hosts

    def _auth(self) -> tuple[bool, str]:
        """Return (authenticated, csrf_label)."""
        cookies = self._cookies()
        session_id = cookies.get(_SESSION_COOKIE)
        if self.server.session_valid(session_id):
            return True, f"session:{session_id}"
        header = self.headers.get("Authorization") or ""
        if header.startswith("Bearer "):
            supplied = header[len("Bearer "):].encode("utf-8")
            if hmac.compare_digest(supplied, self.server.token_bytes):
                return True, "bearer"
        return False, ""

    def _read_form(self) -> dict[str, str]:
        length = self.headers.get("Content-Length")
        try:
            size = int(length) if length is not None else 0
        except ValueError:
            raise ValidationError("bad Content-Length") from None
        if size < 0 or size > MAX_BODY_BYTES:
            raise ValidationError("request body too large")
        raw = self.rfile.read(size) if size else b""
        parsed = parse_qs(raw.decode("utf-8", "replace"),
                          keep_blank_values=True)
        return {key: values[0] if values else ""
                for key, values in parsed.items()}

    def _check_csrf(self, form: dict[str, str], label: str) -> bool:
        expected = self.server.csrf_for(label)
        supplied = form.get("csrf_token", "")
        return bool(supplied) and hmac.compare_digest(supplied, expected)

    def _error_page(self, status: int, message: str) -> None:
        self._html(status, "שגיאה",
                   f"<h1>שגיאה</h1><p class=\"err\">{_e(message)}</p>"
                   "<p><a href=\"/\">חזרה ללוח הבקרה</a></p>")

    # -- entry points -------------------------------------------------
    def do_GET(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def do_PUT(self) -> None:
        self._dispatch()

    def do_DELETE(self) -> None:
        self._dispatch()

    def do_PATCH(self) -> None:
        self._dispatch()

    def _dispatch(self) -> None:
        if not self.server.semaphore.acquire(timeout=5):
            self._error_page(503, "השרת עמוס, נסו שוב בעוד רגע.")
            return
        try:
            if not self._host_ok():
                self._error_page(400, "מארח לא מורשה.")
                return
            path = urlsplit(self.path).path
            if self.command == "GET":
                self._get(path)
            elif self.command == "POST":
                self._post(path)
            else:
                self._error_page(405, "שיטה לא נתמכת.")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except ProfitDeskError as exc:
            self._error_page(400, f"שגיאה: {exc}")
        except Exception:  # never leak tracebacks to the browser
            self._error_page(500, "שגיאה פנימית.")
        finally:
            self.server.semaphore.release()

    # -- GET ----------------------------------------------------------
    def _get(self, path: str) -> None:
        if path == "/login":
            self._login_page()
            return
        authenticated, label = self._auth()
        if not authenticated:
            self._redirect("/login")
            return
        csrf = self.server.csrf_for(label)
        if path == "/":
            self._dashboard_page(csrf)
        elif path == "/products/new":
            self._product_form_page(csrf, {}, None, action="/products",
                                    title="מוצר חדש")
        elif path.startswith("/products/") and path.endswith("/edit"):
            sku = unquote(path[len("/products/"):-len("/edit")])
            product = self.server.store.get_product(sku)
            assert product is not None
            self._product_form_page(
                csrf, product.to_dict(), product, action=None,
                title="עריכת מוצר",
            )
        elif path == "/settings":
            self._settings_page(csrf)
        elif path == "/export.csv":
            body = export_csv(self.server.store).encode("utf-8")
            self._send(200, body, "text/csv; charset=utf-8", {
                "Content-Disposition":
                    'attachment; filename="profitdesk-backup.csv"',
            })
        else:
            self._error_page(404, "הדף לא נמצא.")

    def _login_page(self, error: str = "") -> None:
        anon = secrets.token_urlsafe(24)
        csrf = self.server.csrf_for(f"anon:{anon}")
        error_html = f"<p class=\"err\">{_e(error)}</p>" if error else ""
        body = (
            "<h1>ProfitDesk - מחשבון רווחיות לחנות</h1>"
            f"{error_html}"
            "<form method=\"post\" action=\"/login\">"
            f"<input type=\"hidden\" name=\"csrf_token\" value=\"{_e(csrf)}\">"
            "<label for=\"token\">אסימון גישה (Token)</label>"
            "<input id=\"token\" name=\"token\" type=\"password\" "
            "autocomplete=\"current-password\" required>"
            "<button type=\"submit\">כניסה</button></form>"
            "<p class=\"note\">הממשק מקומי בלבד. האסימון מוגדר במשתנה "
            "הסביבה PROFITDESK_TOKEN.</p>"
        )
        self._html(200, "כניסה", body, {
            "Set-Cookie": self._cookie(_ANON_COOKIE, anon, 3600),
        })

    def _nav(self, csrf: str) -> str:
        return (
            "<p><a href=\"/\">לוח בקרה</a> | "
            "<a href=\"/products/new\">מוצר חדש</a> | "
            "<a href=\"/settings\">הגדרות עסק</a> | "
            "<a href=\"/export.csv\">ייצוא גיבוי CSV</a></p>"
            "<form method=\"post\" action=\"/logout\">"
            f"<input type=\"hidden\" name=\"csrf_token\" value=\"{_e(csrf)}\">"
            "<button type=\"submit\">יציאה</button></form>"
        )

    def _dashboard_page(self, csrf: str) -> None:
        dashboard = build_dashboard(self.server.store)
        settings = dashboard.settings
        business = (
            "עוסק מורשה" if settings.business_type is BusinessType.AUTHORIZED
            else "עוסק פטור"
        )
        rows = []
        for a in dashboard.analyses:
            light = a.traffic_light.value
            sku = quote(a.product.sku, safe="")
            rows.append(
                f"<tr class=\"{_LIGHT_CLASS[light]}\">"
                f"<td>{_e(a.product.sku)}</td><td>{_e(a.product.name)}</td>"
                f"<td>{_e(_LIGHT_HE[light])}</td>"
                f"<td>{_money(a.profit_per_order)}</td>"
                f"<td><span dir=\"ltr\">{_e(format_percent(a.margin_percent))}</span></td>"
                f"<td>{_money(a.max_ad_spend)}</td>"
                f"<td><span dir=\"ltr\">{_e(format_roas(a.min_roas))}</span></td>"
                f"<td>{_money(a.projected_monthly_profit)}</td>"
                f"<td><a href=\"/products/{sku}/edit\">עריכה / מה אם</a></td></tr>"
            )
        table = (
            "<table><thead><tr><th>מק״ט</th><th>מוצר</th><th>רמזור</th>"
            "<th>רווח להזמנה</th><th>שולי רווח</th><th>פרסום מרבי למכירה</th>"
            "<th>ROAS מינימלי</th><th>רווח חודשי צפוי</th><th></th></tr>"
            "</thead><tbody>" + "".join(rows) + "</tbody></table>"
            if rows else "<p>אין מוצרים עדיין. הוסיפו מוצר ראשון.</p>"
        )
        body = (
            "<h1>לוח בקרה - רווחיות מוצרים</h1>"
            + self._nav(csrf)
            + f"<p>סוג עסק: {_e(business)} | עמלת פלטפורמה חודשית: "
              f"{_money(settings.platform_monthly_fee)} על "
              f"{settings.platform_monthly_orders} הזמנות</p>"
            + "<p class=\"note\">ממוין מהרווחי ביותר. רמזור: ירוק מעל "
              "20% שולי רווח, צהוב 5%-20%, אדום מתחת ל-5%.</p>"
            + table
            + f"<div class=\"card\"><p>הכנסה חודשית צפויה: "
              f"{_money(dashboard.total_monthly_revenue)}</p>"
              f"<p>רווח חודשי צפוי: {_money(dashboard.total_monthly_profit)}</p></div>"
            + "<p class=\"note\">הערכה לתכנון בלבד, לא ייעוץ מס. במצב "
              "עוסק מורשה מונח שמע״מ התשומות על העלויות ניתן לקיזוז.</p>"
        )
        self._html(200, "לוח בקרה", body)

    def _analysis_card(self, analysis: Analysis, heading: str) -> str:
        light = analysis.traffic_light.value
        return (
            f"<div class=\"card {_LIGHT_CLASS[light]}\"><h2>{_e(heading)}</h2>"
            f"<p>רווח נקי להזמנה: {_money(analysis.profit_per_order)} | "
            f"שולי רווח: <span dir=\"ltr\">"
            f"{_e(format_percent(analysis.margin_percent))}</span> | "
            f"רמזור: {_e(_LIGHT_HE[light])}</p>"
            f"<p>הכנסה צפויה להזמנה: {_money(analysis.expected_revenue)} | "
            f"סך עלויות: {_money(analysis.total_costs)}</p>"
            f"<p>פרסום מרבי למכירה לפני הפסד: {_money(analysis.max_ad_spend)} | "
            f"ROAS מינימלי: <span dir=\"ltr\">"
            f"{_e(format_roas(analysis.min_roas))}</span> | "
            f"ROAS נוכחי: <span dir=\"ltr\">"
            f"{_e(format_roas(analysis.actual_roas))}</span></p></div>"
        )

    def _product_form_page(self, csrf: str, values: dict[str, str],
                           product: Optional[Product], *,
                           action: Optional[str], title: str,
                           preview: Optional[Analysis] = None,
                           error: str = "") -> None:
        inputs = []
        for field_name, label, input_type in _FIELDS:
            value = values.get(field_name, "")
            readonly = " readonly" if field_name == "sku" and product else ""
            step = ' step="any" min="0"' if input_type == "number" else ""
            inputs.append(
                f"<label for=\"{field_name}\">{_e(label)}</label>"
                f"<input id=\"{field_name}\" name=\"{field_name}\" "
                f"type=\"{input_type}\"{step} value=\"{_e(value)}\"{readonly} required>"
            )
        error_html = f"<p class=\"err\">{_e(error)}</p>" if error else ""
        preview_html = (
            self._analysis_card(preview, "תוצאת מה-אם (לא נשמר)")
            if preview is not None else ""
        )
        if product is None:
            form_action = action or "/products"
            buttons = "<button type=\"submit\">שמירת מוצר</button>"
            current_html = ""
        else:
            sku = quote(product.sku, safe="")
            form_action = f"/products/{sku}/update"
            buttons = (
                "<button type=\"submit\">שמירה</button>"
                f"<button type=\"submit\" formaction=\"/products/{sku}/preview\">"
                "חישוב מה-אם בלי לשמור</button>"
            )
            current = analyze(product, self.server.store.get_settings())
            current_html = self._analysis_card(current, "מצב נוכחי")
        delete_html = ""
        if product is not None:
            sku = quote(product.sku, safe="")
            delete_html = (
                f"<form method=\"post\" action=\"/products/{sku}/delete\">"
                f"<input type=\"hidden\" name=\"csrf_token\" value=\"{_e(csrf)}\">"
                "<button type=\"submit\">מחיקת מוצר</button></form>"
            )
        body = (
            f"<h1>{_e(title)}</h1>" + self._nav(csrf) + error_html
            + current_html + preview_html
            + f"<form method=\"post\" action=\"{_e(form_action)}\">"
            + f"<input type=\"hidden\" name=\"csrf_token\" value=\"{_e(csrf)}\">"
            + "".join(inputs) + buttons + "</form>" + delete_html
            + "<p class=\"note\">שנו מספר אחד ולחצו \"חישוב מה-אם\" כדי "
              "לראות מיד איך הרווח משתנה, בלי לשמור.</p>"
        )
        self._html(200, title, body)

    def _settings_page(self, csrf: str, error: str = "") -> None:
        settings = self.server.store.get_settings()
        authorized = settings.business_type is BusinessType.AUTHORIZED
        error_html = f"<p class=\"err\">{_e(error)}</p>" if error else ""
        body = (
            "<h1>הגדרות עסק</h1>" + self._nav(csrf) + error_html
            + "<form method=\"post\" action=\"/settings\">"
            + f"<input type=\"hidden\" name=\"csrf_token\" value=\"{_e(csrf)}\">"
            + "<label for=\"business_type\">סוג עסק</label>"
            + "<select id=\"business_type\" name=\"business_type\">"
            + f"<option value=\"authorized\"{' selected' if authorized else ''}>"
              "עוסק מורשה (מחלץ מע״מ 18%)</option>"
            + f"<option value=\"exempt\"{'' if authorized else ' selected'}>"
              "עוסק פטור (בלי חילוץ מע״מ)</option></select>"
            + "<label for=\"vat_rate_percent\">שיעור מע״מ (%)</label>"
            + f"<input id=\"vat_rate_percent\" name=\"vat_rate_percent\" "
              f"type=\"number\" step=\"any\" min=\"0\" "
              f"value=\"{_e(settings.vat_rate_percent)}\" required>"
            + "<label for=\"platform_monthly_fee\">עמלת פלטפורמה חודשית כולל מע״מ (₪)</label>"
            + f"<input id=\"platform_monthly_fee\" name=\"platform_monthly_fee\" "
              f"type=\"number\" step=\"any\" min=\"0\" "
              f"value=\"{_e(settings.platform_monthly_fee)}\" required>"
            + "<label for=\"platform_monthly_orders\">הזמנות בחודש בחנות (לחלוקת העמלה)</label>"
            + f"<input id=\"platform_monthly_orders\" "
              f"name=\"platform_monthly_orders\" type=\"number\" min=\"0\" "
              f"value=\"{settings.platform_monthly_orders}\" required>"
            + "<button type=\"submit\">שמירת הגדרות</button></form>"
        )
        self._html(200, "הגדרות עסק", body)

    # -- POST ---------------------------------------------------------
    def _post(self, path: str) -> None:
        form = self._read_form()
        if path == "/login":
            self._login(form)
            return
        authenticated, label = self._auth()
        if not authenticated:
            self._error_page(401, "נדרשת כניסה.")
            return
        if not self._check_csrf(form, label):
            self._error_page(403, "אסימון CSRF חסר או שגוי.")
            return
        csrf = self.server.csrf_for(label)
        store = self.server.store
        if path == "/logout":
            self.server.drop_session(
                self._cookies().get(_SESSION_COOKIE)
            )
            self._redirect("/login", {
                "Set-Cookie": self._cookie(_SESSION_COOKIE, "", 0),
            })
        elif path == "/products":
            try:
                product = Product.from_dict(form)
                store.add_product(product)
            except ProfitDeskError as exc:
                self._product_form_page(
                    csrf, form, None, action="/products",
                    title="מוצר חדש", error=f"שגיאה: {exc}",
                )
                return
            self._redirect("/")
        elif path == "/settings":
            try:
                store.save_settings(Settings.from_dict(form))
            except ProfitDeskError as exc:
                self._settings_page(csrf, error=f"שגיאה: {exc}")
                return
            self._redirect("/")
        elif path.startswith("/products/"):
            rest = path[len("/products/"):]
            sku_part, _, action = rest.rpartition("/")
            sku = unquote(sku_part)
            product = store.get_product(sku)
            assert product is not None
            if action == "delete":
                store.delete_product(sku)
                self._redirect("/")
            elif action in ("update", "preview"):
                data = dict(form)
                data["sku"] = sku
                try:
                    changed = Product.from_dict(data)
                except ProfitDeskError as exc:
                    self._product_form_page(
                        csrf, data, product, action=None,
                        title="עריכת מוצר", error=f"שגיאה: {exc}",
                    )
                    return
                if action == "preview":
                    preview = analyze(changed, store.get_settings())
                    self._product_form_page(
                        csrf, data, product, action=None,
                        title="עריכת מוצר", preview=preview,
                    )
                else:
                    store.update_product(changed)
                    self._redirect("/")
            else:
                self._error_page(404, "הדף לא נמצא.")
        else:
            self._error_page(404, "הדף לא נמצא.")

    def _login(self, form: dict[str, str]) -> None:
        anon = self._cookies().get(_ANON_COOKIE, "")
        if not anon or not self._check_csrf(form, f"anon:{anon}"):
            self._error_page(403, "אסימון CSRF חסר או שגוי.")
            return
        client = self.client_address[0] if self.client_address else "?"
        with self.server.lock:
            failures = self.server.login_failures.get(client, 0)
        if failures >= LOGIN_FAILURES_BEFORE_DELAY:
            time.sleep(min(0.05 * (failures - LOGIN_FAILURES_BEFORE_DELAY + 1),
                           1.0))
        supplied = form.get("token", "").encode("utf-8")
        if not hmac.compare_digest(supplied, self.server.token_bytes):
            with self.server.lock:
                self.server.login_failures[client] = failures + 1
            self._login_page(error="אסימון שגוי.")
            return
        with self.server.lock:
            self.server.login_failures.pop(client, None)
        session_id = self.server.new_session()
        self._redirect("/", {
            "Set-Cookie": self._cookie(
                _SESSION_COOKIE, session_id, SESSION_TTL_SECONDS
            ),
        })


def make_server(
    store: Store,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    token: str = "",
    allowed_hosts: Optional[list[str]] = None,
    secure_cookies: bool = False,
) -> _Server:
    if not isinstance(token, str) or len(token) < MIN_TOKEN_LENGTH:
        raise ValidationError(
            f"a token of at least {MIN_TOKEN_LENGTH} characters is required "
            "(set PROFITDESK_TOKEN)"
        )
    if allowed_hosts is None:
        hosts = {"localhost", "127.0.0.1", "::1"}
        normalized = _normalize_host(host)
        if normalized and normalized not in ("0.0.0.0", "::"):
            hosts.add(normalized)
    else:
        hosts = set()
        for entry in allowed_hosts:
            normalized = _normalize_host(entry)
            if normalized is None:
                raise ValidationError(f"invalid allowed host: {entry!r}")
            hosts.add(normalized)
        if not hosts:
            raise ValidationError("allowed_hosts must not be empty")
    return _Server(
        (host, port), _Handler, store=store, token=token,
        allowed_hosts=hosts, secure_cookies=secure_cookies,
    )


def serve(
    store: Store,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    token: str = "",
    allowed_hosts: Optional[list[str]] = None,
    secure_cookies: bool = False,
) -> None:
    server = make_server(
        store, host=host, port=port, token=token,
        allowed_hosts=allowed_hosts, secure_cookies=secure_cookies,
    )
    print(f"ProfitDesk web UI on http://{host}:{port}/ (Ctrl+C to stop)")
    try:
        server.serve_forever()
    finally:
        server.server_close()
