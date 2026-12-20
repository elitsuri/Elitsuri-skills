"""Local web dashboard for PetDesk Pro (stdlib http.server only).

Binds to 127.0.0.1 by default. Read-only pages plus a JSON summary;
all changes go through the CLI/service layer.
"""
from __future__ import annotations

import html
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import domain as d
from .reports import Reports

PAGES = ("/", "/appointments", "/pets", "/inventory", "/reports",
         "/api/summary")


def _esc(value):
    return html.escape("" if value is None else str(value))


def _money(cents):
    return d.format_cents(cents or 0)


def _page(title, body):
    nav = " ".join(
        f'<a href="{href}">{label}</a>' for href, label in (
            ("/", "Dashboard"), ("/appointments", "Appointments"),
            ("/pets", "Pets"), ("/inventory", "Inventory"),
            ("/reports", "Reports")))
    return ("<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            f"<title>{_esc(title)} - PetDesk Pro</title>"
            "<style>body{font-family:system-ui,sans-serif;margin:2rem;"
            "color:#1c2b26}table{border-collapse:collapse;margin:1rem 0}"
            "th,td{border:1px solid #cbd5d1;padding:.35rem .6rem;"
            "text-align:left}th{background:#e7f0ec}nav a{margin-right:1rem}"
            ".warn{color:#b45309}.bad{color:#b91c1c}.card{display:inline-block;"
            "border:1px solid #cbd5d1;border-radius:8px;padding:1rem;"
            "margin:.3rem;min-width:9rem}.card b{display:block;font-size:1.4rem}"
            "</style></head><body>"
            f"<h1>{_esc(title)}</h1><nav>{nav}</nav>{body}"
            "<footer><small>PetDesk Pro - local only, your data stays on "
            "this computer.</small></footer></body></html>")


def _table(headers, rows):
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in row) + "</tr>"
        for row in rows)
    if not rows:
        body = f'<tr><td colspan="{len(headers)}">Nothing here yet.</td></tr>'
    return f"<table><tr>{head}</tr>{body}</table>"


def render(service, path):
    """Return (status, content_type, body_text) for a dashboard path."""
    reports = Reports(service)
    if path == "/api/summary":
        return 200, "application/json", json.dumps(reports.summary())
    if path == "/":
        s = reports.summary()
        cards = "".join(
            f'<div class="card"><b>{_esc(v)}</b>{_esc(k)}</div>'
            for k, v in (
                ("Revenue today", _money(s["revenue_today_cents"])),
                ("Customers", s["customers"]), ("Pets", s["pets"]),
                ("Open balance", _money(s["open_balance_cents"])),
                ("Low-stock products", s["low_stock_products"]),
                ("Vaccinations expiring (30d)",
                 s["expiring_vaccinations_30d"]),
                ("Kennels occupied",
                 f"{s['kennels_occupied']}/{s['kennels_total']}")))
        reminders = service.appointment_reminders()
        rows = [(r["starts_at"], r["pet_name"], r["customer_name"],
                 r["customer_phone"], r["status"],
                 _money(r["deposit_due_cents"]),
                 r["vaccination_warning"]) for r in reminders]
        body = cards + "<h2>Upcoming appointment reminders</h2>" + _table(
            ["Starts", "Pet", "Owner", "Phone", "Status", "Deposit due",
             "Vaccination"], rows)
        return 200, "text/html; charset=utf-8", _page("Dashboard", body)
    if path == "/appointments":
        appts = service.list_appointments()
        rows = [(a["starts_at"], a["ends_at"], a["pet_name"],
                 a["customer_name"], a["status"],
                 _money(a["gross_cents"]), _money(a["deposit_paid_cents"]),
                 a["vaccination_warning"]) for a in appts[-100:]]
        body = _table(["Starts", "Ends", "Pet", "Owner", "Status", "Total",
                       "Deposit paid", "Vaccination"], rows)
        return 200, "text/html; charset=utf-8", _page("Appointments", body)
    if path == "/pets":
        rows = []
        for pet in service.list_pets(active_only=True):
            rabies = service.vaccination_status(pet["id"], "rabies")
            owner = service.get_customer(pet["customer_id"])
            rows.append((pet["name"], pet["species"], pet["breed"],
                         pet["size_class"], owner["name"],
                         rabies["status"], rabies["expires_on"] or "-",
                         pet["temperament"], pet["allergies"]))
        body = _table(["Pet", "Species", "Breed", "Size", "Owner",
                       "Rabies", "Rabies expires", "Temperament",
                       "Allergies"], rows)
        return 200, "text/html; charset=utf-8", _page("Pets", body)
    if path == "/inventory":
        rows = [(p["name"], p["sku"], p["category"], p["sellable_qty"],
                 p["expired_qty"], p["low_stock_qty"],
                 _money(p["price_cents"]), p["next_expiry"] or "-")
                for p in service.list_products(active_only=True)]
        body = "<h2>Products</h2>" + _table(
            ["Product", "SKU", "Category", "Sellable", "Expired",
             "Low-stock at", "Price", "Next expiry"], rows)
        expiring = service.expiring_batches(30)
        rows = [(b["product_name"], b["qty_remaining"], b["expires_on"],
                 b["lot_code"]) for b in expiring]
        body += "<h2>Batches expiring within 30 days</h2>" + _table(
            ["Product", "Qty", "Expires", "Lot"], rows)
        return 200, "text/html; charset=utf-8", _page("Inventory", body)
    if path == "/reports":
        revenue = reports.revenue()
        arrears = reports.arrears()
        body = "<h2>Revenue (last 30 days)</h2>" + _table(
            ["Kind", "Invoices", "Gross", "Net", "VAT", "Paid"],
            [(kind, v["invoices"], _money(v["gross_cents"]),
              _money(v["net_cents"]), _money(v["vat_cents"]),
              _money(v["paid_cents"]))
             for kind, v in sorted(revenue["by_kind"].items())])
        body += "<h2>Arrears aging</h2>" + _table(
            ["Bucket", "Balance"],
            [(bucket, _money(amount)) for bucket, amount in
             arrears["buckets_cents"].items()])
        body += "<h2>Groomer utilization (last 30 days)</h2>" + _table(
            ["Groomer", "Appointments", "Booked minutes", "Shift minutes",
             "No-shows"],
            [(r["staff_name"], r["appointments"], r["booked_minutes"],
              r["shift_minutes"], r["no_shows"])
             for r in reports.groomer_utilization()])
        return 200, "text/html; charset=utf-8", _page("Reports", body)
    return 404, "text/html; charset=utf-8", _page(
        "Not found", "<p>That page does not exist.</p>")


def make_handler(service):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlparse(self.path).path
            try:
                status, content_type, body = render(service, path)
            except Exception as exc:  # keep the dashboard alive
                # Details go to the server console only; the response
                # must not echo exception text to the browser.
                print(f"PetDesk Pro dashboard error: {exc!r}",
                      file=sys.stderr)
                status, content_type = 500, "text/plain; charset=utf-8"
                body = ("PetDesk Pro error: internal error. "
                        "See the server console for details.")
            payload = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    return Handler


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def is_loopback_host(host):
    return host in LOOPBACK_HOSTS or host.startswith("127.")


def warn_if_non_loopback(host, stream=None):
    """The dashboard has no login; binding beyond loopback exposes
    customer data to the network. Warn loudly, still serve."""
    if is_loopback_host(host):
        return False
    print(f"WARNING: binding the dashboard to {host} exposes it "
          "beyond this computer. PetDesk Pro has no login: anyone "
          "who can reach this address can read customer and pet "
          "data. Use 127.0.0.1 unless you understand the risk.",
          file=stream or sys.stderr)
    return True


def serve(service, host="127.0.0.1", port=8765):
    warn_if_non_loopback(host)
    server = ThreadingHTTPServer((host, port), make_handler(service))
    print(f"PetDesk Pro dashboard at http://{host}:{port}/ (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
