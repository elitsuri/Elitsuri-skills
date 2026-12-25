"""Localhost web UI for SkiDesk Pro (standard library only).

Binds 127.0.0.1 only (a non-localhost bind is refused), rejects
foreign Host headers, rejects cross-site POSTs (a foreign Origin or
Referer, or Sec-Fetch-Site: cross-site, is refused so a website the
owner visits cannot write to the local shop), escapes all rendered
values, caps request bodies, and carries no external assets -- it
works fully offline.
"""
from __future__ import annotations

import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .domain import format_money
from .errors import SkiDeskError, ValidationError
from .reports import Reports

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
MAX_BODY_BYTES = 1_000_000
NAV = [("/", "Dashboard"), ("/customers", "Customers"),
       ("/fleet", "Fleet"), ("/rentals", "Rentals"),
       ("/jobs", "Service jobs"), ("/sales", "Sales"),
       ("/reports", "Reports")]


def _esc(value):
    return html.escape(str(value), quote=True)


def _page(service, title, body):
    settings = service.settings()
    nav = "".join(f'<a href="{href}">{label}</a>' for href, label
                  in NAV)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} - {_esc(settings.get('shop_name', 'SkiDesk'))}</title>
<style>body{{font-family:system-ui,sans-serif;margin:2rem;color:#16232e;
background:#f4f7fa}}nav a{{margin-right:1rem}}
table{{border-collapse:collapse;background:#fff}}
td,th{{border:1px solid #cbd6df;padding:.4rem .7rem;text-align:left}}
.cards{{display:flex;gap:1rem;flex-wrap:wrap}}
.card{{background:#fff;border:1px solid #cbd6df;border-radius:.6rem;
padding:1rem;min-width:9rem}}.card b{{font-size:1.6rem;display:block}}
input,select{{margin:.2rem;padding:.35rem}}button{{padding:.4rem .9rem}}
.err{{color:#a00}}.ok{{color:#070}}</style></head>
<body><h1>{_esc(settings.get('shop_name', 'SkiDesk Pro'))}</h1>
<nav>{nav}</nav><h2>{_esc(title)}</h2>{body}
<p><small>SkiDesk Pro - local only, your data never leaves this
computer.</small></p></body></html>"""


def _table(headers, rows):
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in row) + "</tr>"
        for row in rows) or \
        f'<tr><td colspan="{len(headers)}">Nothing here yet</td></tr>'
    return f"<table><tr>{head}</tr>{body}</table>"


def render_page(service, path, message="", error=""):
    reports = Reports(service)
    symbol = service.settings().get("currency_symbol", "$")

    def money(cents):
        return format_money(cents, symbol)

    banner = ""
    if message:
        banner += f'<p class="ok">{_esc(message)}</p>'
    if error:
        banner += f'<p class="err">{_esc(error)}</p>'
    if path == "/":
        summary = reports.summary()
        cards = "".join(
            f'<div class="card"><b>{_esc(value)}</b>'
            f'{_esc(label)}</div>'
            for label, value in [
                ("customers", summary["counts"]["customers"]),
                ("fleet items", summary["counts"]["equipment"]),
                ("rentals", summary["counts"]["rentals"]),
                ("service jobs", summary["counts"]["service_jobs"]),
                ("overdue rentals", summary["overdue_rentals"]),
                ("outstanding", money(summary["outstanding_cents"])),
                ("deposits held",
                 money(summary["deposits_held_cents"])),
                ("low-stock items", summary["low_stock"]),
            ])
        overdue = _table(
            ["Contract", "Customer", "Hours overdue", "Balance"],
            [(r["contract_number"], r["customer"], r["hours_overdue"],
              money(r["balance_cents"]))
             for r in reports.overdue_rentals()])
        return _page(service, "Dashboard",
                     banner + f'<div class="cards">{cards}</div>'
                     "<h3>Overdue rentals</h3>" + overdue)
    if path == "/customers":
        rows = [(c["id"], c["name"], c["phone"], c["email"],
                 c["ability_level"],
                 "signed" if c["waiver_signed"] else "NOT signed")
                for c in service.list_customers()]
        form = """<h3>Add customer</h3><form method="post"
action="/customers"><input name="name" placeholder="Name" required>
<input name="phone" placeholder="Phone">
<input name="email" placeholder="Email">
<select name="ability_level"><option>beginner</option>
<option>intermediate</option><option>advanced</option>
<option>expert</option><option>unknown</option></select>
<label><input type="checkbox" name="waiver_signed" value="1">
waiver signed</label><button>Add</button></form>"""
        return _page(service, "Customers", banner + _table(
            ["ID", "Name", "Phone", "Email", "Ability", "Waiver"],
            rows) + form)
    if path == "/fleet":
        rows = [(e["asset_code"], e["equip_type"],
                 f"{e['brand']} {e['model']}".strip(), e["size_label"],
                 e["length_cm"] or "", e["condition"], e["status"],
                 money(e["rate_day_cents"]), money(e["deposit_cents"]))
                for e in service.list_equipment()]
        form = """<h3>Add equipment</h3><form method="post"
action="/fleet"><input name="asset_code" placeholder="Asset code"
required><select name="equip_type"><option>skis</option>
<option>snowboard</option><option>boots</option><option>poles</option>
<option>helmet</option><option>other</option></select>
<input name="brand" placeholder="Brand">
<input name="model" placeholder="Model">
<input name="size_label" placeholder="Size">
<input name="rate_day_cents" placeholder="Day rate (cents)"
type="number" min="0">
<input name="deposit_cents" placeholder="Deposit (cents)"
type="number" min="0"><button>Add</button></form>"""
        return _page(service, "Fleet", banner + _table(
            ["Code", "Type", "Brand/model", "Size", "Length cm",
             "Condition", "Status", "Day rate", "Deposit"], rows)
            + form)
    if path == "/rentals":
        rows = []
        for rental in service.list_rentals():
            customer = service.get_customer(rental["customer_id"])
            items = ", ".join(i["asset_code"]
                              for i in rental["items"])
            rows.append((rental["contract_number"], customer["name"],
                         items, rental["start_at"][:16],
                         rental["end_at"][:16],
                         rental["display_status"],
                         money(rental["total_cents"]),
                         money(rental["balance_cents"])))
        return _page(service, "Rentals", banner + _table(
            ["Contract", "Customer", "Items", "Start", "End",
             "Status", "Total", "Balance"], rows))
    if path == "/jobs":
        rows = []
        for job in service.list_jobs():
            rows.append((job["ticket_number"],
                         job["customer_equipment"] or
                         f"fleet #{job['equipment_id']}",
                         ", ".join(s["service_code"]
                                   for s in job["services"]),
                         job["status"],
                         job["promised_on"] or "",
                         "OVERDUE" if job["overdue"] else "",
                         money(job["total_cents"]),
                         money(job["balance_cents"])))
        return _page(service, "Service jobs", banner + _table(
            ["Ticket", "Equipment", "Services", "Status", "Promised",
             "", "Total", "Balance"], rows))
    if path == "/sales":
        rows = [(s["id"], s["created_at"][:10], s["status"],
                 ", ".join(f"{i['sku']} x{i['quantity']}"
                           for i in s["items"]),
                 money(s["total_cents"]), money(s["balance_cents"]))
                for s in service.list_sales()]
        products = _table(
            ["SKU", "Product", "Stock", "Price"],
            [(p["sku"], p["name"], p["stock"],
              money(p["price_cents"]))
             for p in service.list_products(active_only=True)])
        return _page(service, "Sales", banner + _table(
            ["ID", "Date", "Status", "Items", "Total", "Balance"],
            rows) + "<h3>Retail stock</h3>" + products)
    if path == "/reports":
        revenue = _table(
            ["Date", "Rentals", "Service", "Sales", "Total"],
            [(r["date"], money(r["rental_cents"]),
              money(r["job_cents"]), money(r["sale_cents"]),
              money(r["total_cents"]))
             for r in reports.daily_revenue(days=14)])
        utilization = reports.fleet_utilization(days=30)
        maintenance = _table(
            ["Code", "Type", "Rentals since service"],
            [(r["asset_code"], r["equip_type"],
              r["rentals_since_service"])
             for r in reports.maintenance_due()])
        workload = _table(
            ["Technician", "Open jobs", "Labor minutes", "Payroll"],
            [(r["name"], r["open_jobs"], r["labor_minutes"],
              money(r["payroll_cents"]))
             for r in reports.technician_workload()])
        balances = _table(
            ["Type", "Reference", "Balance"],
            [(r["ref_type"], r["label"], money(r["balance_cents"]))
             for r in reports.outstanding_balances()])
        return _page(
            service, "Reports", banner
            + "<h3>Daily revenue (14 days)</h3>" + revenue
            + f"<p>Fleet utilization (30 days): "
              f"{utilization['utilization_pct']}% of "
              f"{utilization['fleet_size']} items</p>"
            + "<h3>Maintenance due</h3>" + maintenance
            + "<h3>Technician workload</h3>" + workload
            + "<h3>Outstanding balances</h3>" + balances)
    return None


def make_server(service, host="127.0.0.1", port=8766):
    if host not in LOCAL_HOSTS:
        raise ValidationError(
            "SkiDesk Pro binds to localhost only")
    bind = "127.0.0.1" if host == "localhost" else host

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _host_ok(self):
            host_header = self.headers.get("Host", "")
            name = host_header.rsplit(":", 1)[0].strip("[]").lower()
            return name in LOCAL_HOSTS

        def _origin_ok(self):
            """CSRF guard: a browser form POST always carries an
            Origin header; if Origin/Referer is present it must be
            this local server, and an explicit cross-site fetch is
            refused outright."""
            if self.headers.get("Sec-Fetch-Site", "").lower() == \
                    "cross-site":
                return False
            for header in ("Origin", "Referer"):
                value = self.headers.get(header)
                if value:
                    hostname = urlparse(value).hostname
                    if not hostname or \
                            hostname.lower() not in LOCAL_HOSTS:
                        return False
            return True

        def _send(self, status, body):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type",
                             "text/html; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if not self._host_ok():
                self._send(403, "Forbidden")
                return
            path = urlparse(self.path).path
            page = render_page(service, path)
            if page is None:
                self._send(404, "Not found")
            else:
                self._send(200, page)

        def do_POST(self):
            if not self._host_ok() or not self._origin_ok():
                self._send(403, "Forbidden")
                return
            path = urlparse(self.path).path
            try:
                length = int(self.headers.get("Content-Length", 0))
            except (TypeError, ValueError):
                self._send(400, "Bad Content-Length")
                return
            if length < 0:
                self._send(400, "Bad Content-Length")
                return
            if length > MAX_BODY_BYTES:
                self._send(413, "Request body too large")
                return
            try:
                form = parse_qs(
                    self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._send(400, "Bad request body")
                return
            field = lambda name: form.get(name, [""])[0].strip()
            try:
                if path == "/customers":
                    service.add_customer(
                        field("name"), phone=field("phone"),
                        email=field("email"),
                        ability_level=field("ability_level")
                        or "unknown",
                        waiver_signed=field("waiver_signed") == "1")
                    message = "Customer added."
                elif path == "/fleet":
                    service.add_equipment(
                        field("asset_code"), field("equip_type"),
                        brand=field("brand"), model=field("model"),
                        size_label=field("size_label"),
                        rate_day_cents=int(
                            field("rate_day_cents") or 0),
                        deposit_cents=int(
                            field("deposit_cents") or 0))
                    message = "Equipment added."
                else:
                    self._send(404, "Not found")
                    return
            except (SkiDeskError, ValueError) as exc:
                self._send(400, render_page(service, path,
                                            error=str(exc)))
                return
            self._send(200, render_page(service, path,
                                        message=message))

    return ThreadingHTTPServer((bind, port), Handler)


def serve(service, host="127.0.0.1", port=8766, open_browser=False):
    server = make_server(service, host, port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"SkiDesk Pro dashboard at {url} (Ctrl+C to stop)")
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
