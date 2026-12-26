"""Localhost dashboard for DiveDesk Pro.

Binds to 127.0.0.1 by default, no external assets, every value
HTML-escaped, cross-site POSTs refused (Host + Origin checks),
request bodies capped.
"""
from __future__ import annotations

import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .domain import format_money
from .errors import DiveDeskError
from .reports import Reports

_MAX_BODY = 64 * 1024
_PAGES = (("/", "Dashboard"), ("/customers", "Customers"),
          ("/fleet", "Fleet"), ("/rentals", "Rentals"),
          ("/fills", "Tank fills"), ("/jobs", "Workshop"),
          ("/courses", "Courses"), ("/trips", "Trips"),
          ("/sales", "Sales"), ("/reports", "Reports"))


def _esc(value):
    return html.escape("" if value is None else str(value),
                       quote=True)


def _page(service, title, body):
    shop = _esc(service.store.get_setting("shop_name"))
    nav = "".join(
        f'<a href="{path}">{label}</a>' for path, label in _PAGES)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} - {shop}</title>
<style>
body{{font-family:system-ui,sans-serif;margin:0;background:#0b2233;
color:#e8f2f8}}header{{background:#0e2f47;padding:12px 20px}}
header h1{{margin:0;font-size:20px}}nav a{{color:#9fd8ef;
margin-right:14px;text-decoration:none}}main{{padding:20px;
max-width:1100px;margin:auto}}table{{border-collapse:collapse;
width:100%;background:#10344d}}th,td{{border:1px solid #1d4a66;
padding:6px 8px;text-align:left;font-size:14px}}
.card{{background:#10344d;border:1px solid #1d4a66;border-radius:8px;
padding:14px;margin:0 12px 12px 0;display:inline-block;
min-width:160px}}.card b{{font-size:22px;display:block}}
input,select,button{{padding:6px;margin:2px}}button{{background:
#1b7f9e;color:#fff;border:0;border-radius:4px;cursor:pointer}}
.error{{background:#6e1f1f;padding:10px;border-radius:6px}}
.ok{{background:#1f5c38;padding:10px;border-radius:6px}}
</style></head><body>
<header><h1>{shop}</h1><nav>{nav}</nav></header>
<main><h2>{_esc(title)}</h2>{body}</main></body></html>"""


def _table(headers, rows):
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{_esc(cell)}</td>" for cell in row)
        + "</tr>" for row in rows)
    if not rows:
        body = f'<tr><td colspan="{len(headers)}">No records</td></tr>'
    return f"<table><tr>{head}</tr>{body}</table>"


def render_page(service, path, message="", error=""):
    symbol = service.store.get_setting("currency_symbol")

    def money(cents):
        return format_money(cents, symbol)

    banner = ""
    if message:
        banner += f'<p class="ok">{_esc(message)}</p>'
    if error:
        banner += f'<p class="error">{_esc(error)}</p>'
    reports = Reports(service)
    if path == "/":
        summary = reports.summary()
        cards = "".join(
            f'<div class="card"><b>{_esc(value)}</b>{_esc(label)}'
            "</div>"
            for label, value in (
                ("Customers", summary["counts"]["customers"]),
                ("Fleet items", summary["counts"]["equipment"]),
                ("Overdue rentals", summary["overdue_rentals"]),
                ("Service due", summary["service_due"]),
                ("Tank tests due", summary["tank_tests_due"]),
                ("Revenue today",
                 money(summary["revenue_today_cents"])),
                ("Outstanding", money(summary["outstanding_cents"])),
                ("Deposits held",
                 money(summary["deposits_held_cents"])),
            ))
        body = banner + cards
        overdue = reports.overdue_rentals()
        if overdue:
            body += "<h3>Overdue rentals</h3>" + _table(
                ("Contract", "Customer", "Phone", "Due", "Items"),
                [(r["contract_number"], r["customer_name"],
                  r["phone"], r["end_at"][:16],
                  ", ".join(r["items_out"])) for r in overdue])
        return _page(service, "Dashboard", body)
    if path == "/customers":
        rows = [(c["id"], c["name"], c["phone"], c["email"],
                 c["cert_level"], f"{c['depth_limit_m']}m",
                 "nitrox" if c["nitrox_certified"] else "",
                 c["logged_dives"],
                 "signed" if c["waiver_signed"] else "MISSING",
                 c["medical_form_on"] or "MISSING")
                for c in service.list_customers()]
        form = """<h3>Add customer</h3>
<form method="post" action="/customers">
<input name="name" placeholder="Name" required>
<input name="phone" placeholder="Phone">
<input name="email" placeholder="Email">
<select name="cert_level">
<option value="none">No certification</option>
<option value="discover">Discover</option>
<option value="open_water">Open Water</option>
<option value="advanced_open_water">Advanced</option>
<option value="rescue">Rescue</option>
<option value="divemaster">Divemaster</option>
<option value="instructor">Instructor</option></select>
<label><input type="checkbox" name="waiver_signed" value="1">
Waiver signed</label>
<button type="submit">Add</button></form>"""
        return _page(service, "Customers", banner + _table(
            ("ID", "Name", "Phone", "Email", "Cert", "Depth limit",
             "Nitrox", "Dives", "Waiver", "Medical"), rows) + form)
    if path == "/fleet":
        rows = [(e["asset_code"], e["serial_number"] or "",
                 e["equip_type"], e["brand"], e["model"],
                 e["size_label"], e["status"], e["condition"],
                 e["current_gas_type"] or "",
                 money(e["rate_day_cents"]),
                 e["service_due_on"] or "",
                 e["vip_expires_on"] or "",
                 e["hydro_expires_on"] or "")
                for e in service.list_equipment()]
        form = """<h3>Add equipment</h3>
<form method="post" action="/fleet">
<input name="asset_code" placeholder="Tag e.g. BCD-001" required>
<select name="equip_type">
<option value="bcd">BCD</option>
<option value="regulator">Regulator</option>
<option value="wetsuit">Wetsuit</option>
<option value="fins">Fins</option>
<option value="mask">Mask</option>
<option value="dive_computer">Dive computer</option>
<option value="weights">Weights</option>
<option value="tank">Tank</option>
<option value="other">Other</option></select>
<input name="brand" placeholder="Brand">
<input name="model" placeholder="Model">
<input name="size_label" placeholder="Size">
<input name="rate_day_cents" placeholder="Day rate (cents)"
 type="number" min="0">
<input name="deposit_cents" placeholder="Deposit (cents)"
 type="number" min="0">
<button type="submit">Add</button></form>"""
        return _page(service, "Fleet", banner + _table(
            ("Tag", "Serial", "Type", "Brand", "Model", "Size",
             "Status", "Condition", "Tank gas", "Day rate",
             "Service due", "VIP expires", "Hydro expires"),
            rows) + form)
    if path == "/rentals":
        rows = []
        for r in service.list_rentals():
            customer = service.get_customer(r["customer_id"])
            rows.append((
                r["contract_number"], customer["name"],
                "OVERDUE" if r["overdue"] else r["status"],
                r["start_at"][:16], r["end_at"][:16],
                ", ".join(i["asset_code"] for i in r["items"]),
                money(r["total_cents"]), money(r["balance_cents"]),
                money(r["deposit_collected_cents"])))
        return _page(service, "Rentals", banner + _table(
            ("Contract", "Customer", "Status", "Start", "End",
             "Items", "Total", "Balance", "Deposit held"), rows))
    if path == "/fills":
        rows = [(f["id"], f["asset_code"], f["gas_type"],
                 f"{f['o2_percent_x10'] / 10:.1f}%",
                 f"{f['measured_o2_x10'] / 10:.1f}%",
                 f"{f['mod_m']}m", f["end_pressure_bar"],
                 f["status"], money(f["total_cents"]),
                 money(f["balance_cents"]))
                for f in service.list_fills()]
        return _page(service, "Tank fills", banner + _table(
            ("ID", "Tank", "Gas", "O2", "Analyzed O2", "MOD",
             "End bar", "Status", "Total", "Balance"), rows))
    if path == "/jobs":
        rows = [(j["ticket_number"],
                 j["customer_equipment"] or (
                     service.get_equipment(j["equipment_id"])
                     ["asset_code"] if j["equipment_id"] else ""),
                 j["status"],
                 "pass" if j["qc_passed"] == 1 else
                 "fail" if j["qc_passed"] == 0 else "-",
                 j["promised_on"] or "",
                 money(j["total_cents"]), money(j["balance_cents"]))
                for j in service.list_jobs()]
        return _page(service, "Workshop", banner + _table(
            ("Ticket", "Equipment", "Status", "QC", "Promised",
             "Total", "Balance"), rows))
    if path == "/courses":
        rows = [(c["code"], c["level"], c["title"],
                 c["starts_on"] or "", c["enrolled_count"],
                 c["capacity"], c["seats_left"],
                 money(c["price_cents"]), c["status"])
                for c in service.list_courses()]
        return _page(service, "Courses", banner + _table(
            ("Code", "Level", "Title", "Starts", "Enrolled",
             "Capacity", "Seats left", "Price", "Status"), rows))
    if path == "/trips":
        rows = [(t["id"], t["title"], t["site_name"],
                 t["departs_at"][:16], f"{t['max_depth_m']}m",
                 t["min_cert_level"], t["booked_seats"],
                 t["capacity"], money(t["price_per_seat_cents"]),
                 t["status"]) for t in service.list_trips()]
        return _page(service, "Trips", banner + _table(
            ("ID", "Title", "Site", "Departs", "Max depth",
             "Min cert", "Booked", "Capacity", "Seat price",
             "Status"), rows))
    if path == "/sales":
        rows = [(s["id"], s["status"],
                 ", ".join(f"{i['sku']} x{i['quantity']}"
                           for i in s["items"]),
                 money(s["total_cents"]
                       - s["returned_value_cents"]),
                 money(s["balance_cents"]))
                for s in service.list_sales()]
        return _page(service, "Sales", banner + _table(
            ("ID", "Status", "Items", "Total", "Balance"), rows))
    if path == "/reports":
        revenue = reports.revenue_by_category()
        body = banner + "<h3>Revenue by category (collected)</h3>"
        body += _table(("Category", "Amount"),
                       [(k, money(v)) for k, v in revenue.items()])
        body += "<h3>Service due</h3>" + _table(
            ("Tag", "Type", "Due", "Reasons"),
            [(r["asset_code"], r["equip_type"],
              r["service_due_on"] or "-",
              ", ".join(r["reasons"]))
             for r in reports.service_due()])
        body += "<h3>Tank tests due</h3>" + _table(
            ("Tank", "VIP", "Hydro", "Issues"),
            [(r["asset_code"], r["vip_expires_on"] or "-",
              r["hydro_expires_on"] or "-", ", ".join(r["issues"]))
             for r in reports.tank_tests_due()])
        body += "<h3>Outstanding balances</h3>" + _table(
            ("Type", "ID", "Status", "Balance"),
            [(r["ref_type"], r["ref_id"], r["status"],
              money(r["balance_cents"]))
             for r in reports.outstanding_balances()])
        body += "<h3>Low stock</h3>" + _table(
            ("SKU", "Name", "Stock", "Reorder at"),
            [(p["sku"], p["name"], p["stock"], p["reorder_point"])
             for p in reports.low_stock()])
        return _page(service, "Reports", body)
    return None


def make_server(service, host="127.0.0.1", port=8767):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _host_ok(self):
            host_header = self.headers.get("Host", "")
            name = host_header.rsplit(":", 1)[0].strip("[]")
            return name in ("127.0.0.1", "localhost", "::1")

        def _origin_ok(self):
            # POSTs must carry an Origin that exactly matches
            # this dashboard's own host:port. A missing Origin,
            # another localhost port, or a cross-site origin is
            # refused (CSRF defence for the local dashboard).
            origin = self.headers.get("Origin")
            if not origin:
                return False
            parsed = urlparse(origin)
            if parsed.scheme != "http" or parsed.path not in (
                    "", "/") or parsed.query or parsed.fragment:
                return False
            return parsed.netloc == self.headers.get("Host", "")

        def _send(self, status, body):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type",
                             "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if not self._host_ok():
                self._send(403, "Forbidden")
                return
            path = urlparse(self.path).path
            page = render_page(service, path)
            if page is None:
                self._send(404, _page(service, "Not found",
                                      "<p>Unknown page.</p>"))
            else:
                self._send(200, page)

        def do_POST(self):
            if not self._host_ok() or not self._origin_ok():
                self._send(403, "Forbidden")
                return
            if self.headers.get("Transfer-Encoding"):
                self._send(400, "Bad Request")
                return
            raw_length = self.headers.get("Content-Length")
            try:
                length = int(raw_length)
            except (TypeError, ValueError):
                self._send(400, "Bad Request")
                return
            if length < 0:
                self._send(400, "Bad Request")
                return
            if length > _MAX_BODY:
                self._send(413, "Request too large")
                return
            raw = self.rfile.read(length).decode("utf-8", "replace")
            form = {k: v[0] for k, v in parse_qs(raw).items()}
            path = urlparse(self.path).path
            try:
                if path == "/customers":
                    service.add_customer(
                        form.get("name", ""),
                        phone=form.get("phone", ""),
                        email=form.get("email", ""),
                        cert_level=form.get("cert_level", "none"),
                        waiver_signed=form.get("waiver_signed")
                        == "1")
                    page = render_page(service, path,
                                       message="Customer added.")
                elif path == "/fleet":
                    service.add_equipment(
                        form.get("asset_code", ""),
                        form.get("equip_type", "other"),
                        brand=form.get("brand", ""),
                        model=form.get("model", ""),
                        size_label=form.get("size_label", ""),
                        rate_day_cents=int(
                            form.get("rate_day_cents") or 0),
                        deposit_cents=int(
                            form.get("deposit_cents") or 0))
                    page = render_page(service, path,
                                       message="Equipment added.")
                else:
                    self._send(404, "Not found")
                    return
            except (DiveDeskError, ValueError) as exc:
                page = render_page(service, path, error=str(exc))
            self._send(200, page)

    return ThreadingHTTPServer((host, port), Handler)


def serve(service, host="127.0.0.1", port=8767, open_browser=False):
    server = make_server(service, host, port)
    url = f"http://{host}:{server.server_address[1]}/"
    print(f"DiveDesk Pro dashboard at {url} (Ctrl+C to stop)")
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
