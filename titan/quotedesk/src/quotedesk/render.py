"""Printable Hebrew RTL quote document (HTML). All data is escaped."""

from __future__ import annotations

import base64
import html
import os

from .domain import format_ils, format_qty

_STATUS_HE = {"draft": "טיוטה", "sent": "נשלחה", "approved": "אושרה",
              "rejected": "נדחתה"}
_LOGO_MIME = {".png": "image/png", ".jpg": "image/jpeg",
              ".jpeg": "image/jpeg", ".gif": "image/gif",
              ".webp": "image/webp"}
_MAX_LOGO_BYTES = 2 * 1024 * 1024


def _e(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def status_he(status: str) -> str:
    return _STATUS_HE.get(status, status)


def logo_data_uri(logo_path: str) -> str:
    """Embed a local raster logo as a data URI, or return ''.

    SVG is deliberately not embedded (it can carry script); oversized
    or missing files are skipped rather than breaking the document.
    """
    if not logo_path:
        return ""
    mime = _LOGO_MIME.get(os.path.splitext(logo_path)[1].lower())
    if not mime:
        return ""
    try:
        if os.path.getsize(logo_path) > _MAX_LOGO_BYTES:
            return ""
        with open(logo_path, "rb") as handle:
            data = handle.read()
    except OSError:
        return ""
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


def render_quote_html(profile: dict, quote: dict, *, standalone: bool = True) -> str:
    rows = []
    for index, item in enumerate(quote["items"], 1):
        rows.append(
            "<tr>"
            f"<td>{index}</td><td>{_e(item['description'])}</td>"
            f"<td>{_e(format_qty(item['quantity']))} {_e(item['unit'])}</td>"
            f"<td>{_e(format_ils(item['unit_price']))}</td>"
            f"<td>{_e(format_ils(item['line_total']))}</td></tr>")
    discount_row = ""
    if quote["discount_total"] > 0:
        label = "הנחה"
        if quote["discount_percent"] > 0:
            label += f" ({format_qty(quote['discount_percent'])}%)"
        discount_row = (f"<tr><td>{label}</td>"
                        f"<td>-{_e(format_ils(quote['discount_total']))}</td></tr>")
    logo = logo_data_uri(profile.get("logo_path", ""))
    logo_html = f'<img class="logo" src="{logo}" alt="">' if logo else ""
    dealer = (f"<div>עוסק/ח.פ: {_e(profile['dealer_number'])}</div>"
              if profile.get("dealer_number") else "")
    valid = quote["valid_until"].isoformat() if quote["valid_until"] else "-"
    body = f"""
<main class="quote">
  <header>
    <div>{logo_html}<h1>{_e(profile.get('business_name') or 'העסק שלי')}</h1>
    {dealer}
    <div>{_e(profile.get('address'))}</div>
    <div>{_e(profile.get('phone'))} {_e(profile.get('email'))}</div></div>
    <div class="docbox"><h2>הצעת מחיר</h2>
    <div>מספר: <b>{_e(quote['number'])}</b></div>
    <div>תאריך: {_e(quote['issue_date'].isoformat())}</div>
    <div>בתוקף עד: {_e(valid)}</div>
    <div>סטטוס: {_e(status_he(quote['status']))}</div></div>
  </header>
  <section class="client"><h3>לכבוד</h3>
    <div><b>{_e(quote['client_name'])}</b></div>
    <div>{_e(quote['client_address'])}</div>
    <div>{_e(quote['client_phone'])} {_e(quote['client_email'])}</div>
  </section>
  <table><thead><tr><th>#</th><th>תיאור</th><th>כמות</th>
  <th>מחיר ליחידה</th><th>סה"כ</th></tr></thead>
  <tbody>{''.join(rows)}</tbody></table>
  <table class="totals">
    <tr><td>סכום ביניים</td><td>{_e(format_ils(quote['subtotal']))}</td></tr>
    {discount_row}
    <tr><td>סה"כ לפני מע"מ</td><td>{_e(format_ils(quote['net_total']))}</td></tr>
    <tr><td>מע"מ {format_qty(quote['vat_rate'])}%</td>
        <td>{_e(format_ils(quote['vat_total']))}</td></tr>
    <tr class="grand"><td>סה"כ לתשלום כולל מע"מ</td>
        <td>{_e(format_ils(quote['grand_total']))}</td></tr>
  </table>
  <section><h3>תנאי תשלום</h3><p>{_e(quote['payment_terms'] or '-')}</p></section>
  <section><h3>הערות</h3><p>{_e(quote['notes'] or '-')}</p></section>
  <footer>מסמך זה הוא הצעת מחיר בלבד ואינו חשבונית מס.
  המחירים {'כוללים' if quote['vat_included'] else 'אינם כוללים'} מע"מ
  אלא אם צוין אחרת. ההצעה בתוקף עד {_e(valid)}.</footer>
  <div class="sign"><span>חתימת הלקוח לאישור: ______________</span>
  <span>תאריך: ______________</span></div>
</main>"""
    if not standalone:
        return body
    return f"""<!DOCTYPE html>
<html lang="he" dir="rtl"><head><meta charset="utf-8">
<title>הצעת מחיר {_e(quote['number'])}</title>
<style>
body{{font-family:Arial,Helvetica,sans-serif;margin:24px;color:#111}}
.quote{{max-width:820px;margin:auto}}
header{{display:flex;justify-content:space-between;gap:24px}}
h1{{margin:0 0 6px}} h2{{margin:0 0 8px;color:#0b5cad}}
.logo{{max-height:80px;max-width:220px}}
.docbox{{border:1px solid #bbb;border-radius:8px;padding:12px;min-width:210px}}
table{{width:100%;border-collapse:collapse;margin:18px 0}}
th,td{{border:1px solid #ccc;padding:8px;text-align:right}}
th{{background:#eef4fa}}
.totals{{width:340px;margin-inline-start:auto}}
.totals td:last-child{{text-align:left;white-space:nowrap}}
.grand{{font-weight:bold;font-size:1.15em;background:#eef4fa}}
footer{{margin-top:24px;color:#444;border-top:1px solid #ccc;padding-top:10px}}
.sign{{display:flex;gap:48px;margin-top:36px}}
@media print{{body{{margin:0}} .noprint{{display:none}}}}
</style></head><body>{body}
<p class="noprint"><button onclick="window.print()">הדפסה / שמירה כ-PDF</button></p>
</body></html>"""
