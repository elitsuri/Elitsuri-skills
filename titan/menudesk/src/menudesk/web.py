"""Local web UI (Hebrew, RTL) for MenuDesk.

Security model, same spirit as the other TITAN desk products:

* The server refuses to start without a token in the
  ``MENUDESK_TOKEN`` environment variable (never a CLI argument, so
  it cannot leak via process listings).
* Login compares tokens with :func:`hmac.compare_digest` and sets an
  HttpOnly, SameSite=Strict cookie holding an HMAC of the token --
  the token itself never travels back to the browser.
* Every state-changing POST needs a CSRF token derived from the
  session cookie value.
* The ``Host`` header must be loopback (or explicitly allowed),
  which blocks DNS-rebinding attacks against the local server.
* All user text is HTML-escaped; responses carry a restrictive CSP.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import os
import secrets
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .domain import Dish, Ingredient, money, percent1
from .errors import MenuDeskError
from .reports import alerts, dashboard, menu_report
from .services import change_ingredient_price
from .store import Store

COOKIE_NAME = "menudesk_session"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _hmac_hex(key: str, message: str) -> str:
    return hmac.new(key.encode(), message.encode(), hashlib.sha256).hexdigest()


def session_cookie_value(token: str) -> str:
    return _hmac_hex(token, "menudesk-session-v1")


def csrf_token(token: str) -> str:
    return _hmac_hex(token, "menudesk-csrf-v1")


def token_from_env() -> str:
    token = os.environ.get("MENUDESK_TOKEN", "")
    if len(token) < 8:
        raise MenuDeskError(
            "MENUDESK_TOKEN environment variable must be set (at least 8 characters) "
            "before starting the web server"
        )
    return token


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def _pct(value) -> str:
    return f"{percent1(value)}%" if value is not None else "—"


CSS = """
body{font-family:system-ui,Arial,sans-serif;margin:0;background:#f6f7f9;color:#17202a}
header{background:#14532d;color:#fff;padding:14px 20px;display:flex;gap:16px;align-items:center;flex-wrap:wrap}
header b{font-size:20px} header a{color:#d1fae5;text-decoration:none}
main{max-width:1080px;margin:20px auto;padding:0 16px 40px}
.card{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:16px;margin:14px 0}
table{width:100%;border-collapse:collapse} th,td{padding:8px;border-bottom:1px solid #e5e7eb;text-align:right}
tr.over{background:#fef2f2} .flag{color:#b91c1c;font-weight:700}
.ok{color:#15803d;font-weight:600} input,select,button{padding:8px;margin:4px;border:1px solid #cbd5e1;border-radius:6px}
button{background:#14532d;color:#fff;cursor:pointer;border:0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}
.num{font-size:26px;font-weight:700} .err{background:#fef2f2;border:1px solid #fecaca;padding:10px;border-radius:8px}
"""


def page(title: str, body: str, *, authed: bool = True) -> bytes:
    nav = ""
    if authed:
        nav = ('<a href="/">לוח בקרה</a><a href="/ingredients">מרכיבים</a>'
               '<a href="/dishes">מנות</a><a href="/report">דוח תפריט</a>'
               '<a href="/alerts">התראות</a><a href="/logout">יציאה</a>')
    doc = f"""<!DOCTYPE html>
<html lang="he" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} — MenuDesk</title><style>{CSS}</style></head>
<body><header><b>MenuDesk</b>{nav}</header><main>{body}</main></body></html>"""
    return doc.encode("utf-8")


class MenuDeskHandler(BaseHTTPRequestHandler):
    server_version = "MenuDesk/1.0"
    # Injected by make_server:
    db_path = "menudesk.db"
    token = ""
    allowed_hosts = LOOPBACK_HOSTS

    # -- plumbing ----------------------------------------------------
    def log_message(self, *args):  # keep the console quiet
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        if host.startswith("["):
            name = host[1:].split("]")[0]
        else:
            name = host.split(":")[0]
        return name in self.allowed_hosts

    def _authed(self) -> bool:
        cookie = self.headers.get("Cookie") or ""
        expected = session_cookie_value(self.token)
        for part in cookie.split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE_NAME:
                return hmac.compare_digest(value, expected)
        return False

    def _send(self, status: int, body: bytes, extra_headers=()):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'unsafe-inline'; "
                         "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in extra_headers:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str, extra_headers=()):
        self._send(303, b"", [("Location", location), *extra_headers])

    def _form(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > 65536:
            raise MenuDeskError("request too large")
        raw = self.rfile.read(length).decode("utf-8")
        return {k: v[0] for k, v in parse_qs(raw).items()}

    def _check_csrf(self, form: dict):
        if not hmac.compare_digest(form.get("csrf", ""), csrf_token(self.token)):
            raise MenuDeskError("invalid CSRF token")

    def _csrf_field(self) -> str:
        return f'<input type="hidden" name="csrf" value="{csrf_token(self.token)}">'

    def _store(self) -> Store:
        store = Store(self.db_path)
        store.init()
        return store

    # -- routing -----------------------------------------------------
    def do_GET(self):
        try:
            self._route_get()
        except MenuDeskError as exc:
            self._send(400, page("שגיאה", f'<div class="err">{esc(exc)}</div>'))

    def do_POST(self):
        try:
            self._route_post()
        except MenuDeskError as exc:
            self._send(400, page("שגיאה", f'<div class="err">{esc(exc)}</div>'))

    def _route_get(self):
        if not self._host_ok():
            self._send(403, page("אסור", "<p>Host לא מורשה.</p>", authed=False))
            return
        path = urlparse(self.path).path
        if path == "/login":
            body = ('<div class="card"><h1>כניסה</h1>'
                    '<form method="post" action="/login">'
                    '<label>אסימון גישה <input type="password" name="token" required></label>'
                    '<button type="submit">כניסה</button></form></div>')
            self._send(200, page("כניסה", body, authed=False))
            return
        if path == "/logout":
            self._redirect("/login", [(
                "Set-Cookie", f"{COOKIE_NAME}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")])
            return
        if not self._authed():
            self._redirect("/login")
            return
        with self._store() as store:
            if path == "/":
                self._send(200, page("לוח בקרה", self._dashboard_html(store)))
            elif path == "/ingredients":
                self._send(200, page("מרכיבים", self._ingredients_html(store)))
            elif path == "/dishes":
                self._send(200, page("מנות", self._dishes_html(store)))
            elif path == "/report":
                self._send(200, page("דוח תפריט", self._report_html(store)))
            elif path == "/alerts":
                self._send(200, page("התראות", self._alerts_html(store)))
            else:
                self._send(404, page("לא נמצא", "<p>הדף לא נמצא.</p>"))

    def _route_post(self):
        if not self._host_ok():
            self._send(403, page("אסור", "<p>Host לא מורשה.</p>", authed=False))
            return
        path = urlparse(self.path).path
        form = self._form()
        if path == "/login":
            if hmac.compare_digest(form.get("token", ""), self.token):
                cookie = (f"{COOKIE_NAME}={session_cookie_value(self.token)}; "
                          "HttpOnly; SameSite=Strict; Path=/")
                self._redirect("/", [("Set-Cookie", cookie)])
            else:
                self._send(401, page("כניסה",
                                     '<div class="err">אסימון שגוי.</div>',
                                     authed=False))
            return
        if not self._authed():
            self._redirect("/login")
            return
        self._check_csrf(form)
        with self._store() as store:
            if path == "/ingredients/add":
                store.add_ingredient(Ingredient(
                    name=form.get("name", ""), unit=form.get("unit", "kg"),
                    price_per_unit=form.get("price", ""),
                    waste_percent=form.get("waste", "0") or "0"))
                self._redirect("/ingredients")
            elif path == "/ingredients/price":
                change_ingredient_price(store, form.get("ref", ""), form.get("price", ""))
                self._redirect("/ingredients")
            elif path == "/dishes/add":
                target = form.get("target", "").strip()
                store.add_dish(Dish(
                    name=form.get("name", ""),
                    category=form.get("category", "") or "General",
                    sale_price=form.get("price", ""),
                    target_percent=target or None))
                self._redirect("/dishes")
            elif path == "/dishes/line":
                store.set_recipe_line(form.get("dish", ""), form.get("ingredient", ""),
                                      form.get("quantity", ""))
                self._redirect("/dishes")
            elif path == "/settings/target":
                store.set_target(form.get("target", ""))
                self._redirect("/")
            else:
                self._send(404, page("לא נמצא", "<p>הדף לא נמצא.</p>"))

    # -- views -------------------------------------------------------
    def _dashboard_html(self, store: Store) -> str:
        d = dashboard(store)
        most = d["most_profitable"]
        cards = [
            ("מרכיבים", d["ingredient_count"]),
            ("מנות", d["dish_count"]),
            ("יעד עלות מזון", _pct(d["target_percent"])),
            ("מנות מעל היעד", d["alert_count"]),
            ("עלות מזון ממוצעת", _pct(d["average_food_cost_percent"])),
            ("המנה הרווחית ביותר",
             f"{esc(most['name'])} ({money(most['gross_profit'])} ₪)" if most else "—"),
        ]
        grid = "".join(
            f'<div class="card"><div>{esc(label)}</div><div class="num">{value}</div></div>'
            for label, value in cards)
        alert_html = ""
        if d["alerts"]:
            items = "".join(f"<li>{esc(name)}</li>" for name in d["alerts"])
            alert_html = (f'<div class="card"><h2 class="flag">התראות: מנות מעל היעד</h2>'
                          f"<ul>{items}</ul></div>")
        settings = (
            '<div class="card"><h2>הגדרות</h2>'
            '<form method="post" action="/settings/target">'
            f'{self._csrf_field()}<label>יעד עלות מזון % '
            f'<input name="target" value="{esc(d["target_percent"])}" size="5"></label>'
            '<button type="submit">שמירה</button></form></div>')
        return f"<h1>לוח בקרה</h1><div class='grid'>{grid}</div>{alert_html}{settings}"

    def _ingredients_html(self, store: Store) -> str:
        rows = []
        for ing in store.list_ingredients():
            used = ", ".join(store.ingredient_usage(ing.id)) or "—"
            rows.append(
                f"<tr><td>{esc(ing.name)}</td><td>{esc(ing.unit)}</td>"
                f"<td>{money(ing.price_per_unit)} ₪</td>"
                f"<td>{percent1(ing.waste_percent)}%</td>"
                f"<td>{money(ing.effective_unit_cost)} ₪</td><td>{esc(used)}</td>"
                f'<td><form method="post" action="/ingredients/price">{self._csrf_field()}'
                f'<input type="hidden" name="ref" value="{ing.id}">'
                f'<input name="price" size="7" placeholder="מחיר חדש">'
                f"<button type='submit'>עדכון מחיר</button></form></td></tr>")
        table = ("<table><tr><th>מרכיב</th><th>יחידה</th><th>מחיר ליחידה</th>"
                 "<th>פחת</th><th>עלות אפקטיבית</th><th>בשימוש במנות</th><th></th></tr>"
                 + "".join(rows) + "</table>") if rows else "<p>אין מרכיבים עדיין.</p>"
        form = (
            '<div class="card"><h2>מרכיב חדש</h2>'
            '<form method="post" action="/ingredients/add">' + self._csrf_field() +
            '<input name="name" placeholder="שם" required>'
            '<select name="unit"><option value="kg">ק״ג</option>'
            '<option value="liter">ליטר</option><option value="unit">יחידה</option></select>'
            '<input name="price" placeholder="מחיר ליחידה" required>'
            '<input name="waste" placeholder="פחת %" size="6">'
            '<button type="submit">הוספה</button></form></div>')
        return f"<h1>מרכיבים</h1><div class='card'>{table}</div>{form}"

    def _dishes_html(self, store: Store) -> str:
        target = store.get_target()
        blocks = []
        for dish in store.list_dishes():
            over = dish.is_over_target(target)
            flag = '<span class="flag">מעל היעד!</span>' if over else '<span class="ok">תקין</span>'
            lines = "".join(
                f"<tr><td>{esc(l.ingredient.name)}</td><td>{esc(l.quantity)} "
                f"{esc(l.ingredient.unit)}</td><td>{money(l.cost)} ₪</td></tr>"
                for l in dish.lines) or '<tr><td colspan="3">אין מרכיבים במתכון</td></tr>'
            blocks.append(
                f'<div class="card"><h2>{esc(dish.name)} '
                f"<small>({esc(dish.category)})</small> {flag}</h2>"
                f"<p>עלות מנה: <b>{money(dish.cost)} ₪</b> · מחיר לפני מע״מ: "
                f"{money(dish.sale_price)} ₪ · כולל מע״מ: {money(dish.sale_price_incl_vat)} ₪ · "
                f"עלות מזון: {_pct(dish.food_cost_percent)} · מחיר מומלץ כולל מע״מ: "
                f"<b>{money(dish.recommended_price_incl_vat(target))} ₪</b></p>"
                f"<table><tr><th>מרכיב</th><th>כמות</th><th>עלות</th></tr>{lines}</table>"
                f'<form method="post" action="/dishes/line">{self._csrf_field()}'
                f'<input type="hidden" name="dish" value="{dish.id}">'
                f'<input name="ingredient" placeholder="שם מרכיב" required>'
                f'<input name="quantity" placeholder="כמות" size="7" required>'
                f"<button type='submit'>הוספת מרכיב למתכון</button></form></div>")
        form = (
            '<div class="card"><h2>מנה חדשה</h2>'
            '<form method="post" action="/dishes/add">' + self._csrf_field() +
            '<input name="name" placeholder="שם המנה" required>'
            '<input name="category" placeholder="קטגוריה">'
            '<input name="price" placeholder="מחיר לפני מע״מ" required>'
            '<input name="target" placeholder="יעד % (ריק=כללי)" size="10">'
            '<button type="submit">הוספה</button></form></div>')
        return "<h1>מנות ומתכונים</h1>" + "".join(blocks) + form

    def _report_table(self, rows) -> str:
        if not rows:
            return "<p>אין מנות עדיין.</p>"
        body = []
        for r in rows:
            cls = ' class="over"' if r["over_target"] else ""
            flag = '<span class="flag">מעל היעד</span>' if r["over_target"] else ""
            body.append(
                f"<tr{cls}><td>{esc(r['name'])}</td><td>{esc(r['category'])}</td>"
                f"<td>{money(r['cost'])} ₪</td><td>{money(r['sale_price'])} ₪</td>"
                f"<td>{money(r['sale_price_incl_vat'])} ₪</td>"
                f"<td>{_pct(r['food_cost_percent'])}</td>"
                f"<td>{money(r['gross_profit'])} ₪</td>"
                f"<td>{_pct(r['margin_percent'])}</td>"
                f"<td>{money(r['recommended_price'])} ₪</td>"
                f"<td>{money(r['recommended_price_incl_vat'])} ₪</td>"
                f"<td>{flag}</td></tr>")
        return ("<table><tr><th>מנה</th><th>קטגוריה</th><th>עלות</th>"
                "<th>מחיר לפני מע״מ</th><th>כולל מע״מ</th><th>עלות מזון</th>"
                "<th>רווח גולמי</th><th>שולי רווח</th><th>מומלץ לפני מע״מ</th>"
                "<th>מומלץ כולל מע״מ</th><th></th></tr>" + "".join(body) + "</table>")

    def _report_html(self, store: Store) -> str:
        rows = menu_report(store, sort="profit")
        return ("<h1>דוח תפריט — מהרווחית ביותר לפחות רווחית</h1>"
                f"<div class='card'>{self._report_table(rows)}</div>")

    def _alerts_html(self, store: Store) -> str:
        rows = alerts(store)
        if not rows:
            return "<h1>התראות</h1><div class='card'><p class='ok'>אין התראות: כל המנות ביעד או מתחתיו.</p></div>"
        return ("<h1>התראות — מנות מעל יעד עלות המזון</h1>"
                f"<div class='card'>{self._report_table(rows)}</div>")


def make_server(db_path: str, host: str = "127.0.0.1", port: int = 8000,
                token: str | None = None, allowed_hosts=None) -> ThreadingHTTPServer:
    token = token if token is not None else token_from_env()
    if len(token) < 8:
        raise MenuDeskError("token must be at least 8 characters")
    handler = type("BoundMenuDeskHandler", (MenuDeskHandler,), {
        "db_path": db_path,
        "token": token,
        "allowed_hosts": {h.lower() for h in (allowed_hosts or LOOPBACK_HOSTS)},
    })
    return ThreadingHTTPServer((host, port), handler)


def serve(db_path: str, host: str = "127.0.0.1", port: int = 8000,
          allowed_hosts=None) -> None:
    server = make_server(db_path, host, port, allowed_hosts=allowed_hosts)
    print(f"MenuDesk web UI on http://{host}:{port} (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def generate_token() -> str:
    return secrets.token_urlsafe(24)
