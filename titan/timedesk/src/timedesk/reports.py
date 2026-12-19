"""Monthly per-client reports: exact Decimal totals, VAT, a printable
Hebrew RTL HTML view, and a dependency-free PDF export.

Report math (see domain.py for the full contract): the subtotal is the
sum of per-entry cent amounts, VAT is 18% of the subtotal quantized to
cents ROUND_HALF_UP, and the final total is subtotal + VAT exactly.
Non-billable entries are listed for transparency with amount 0.00 and
their hours reported separately; they never enter the money totals.
"""

from __future__ import annotations

import html
from decimal import Decimal

from .domain import (
    VAT_RATE,
    format_duration,
    format_hours,
    format_money,
    hours_decimal,
    parse_datetime,
    quantize_cents,
    validate_month,
)
from .services import TimeDeskService

__all__ = ["monthly_report", "render_report_text", "render_report_html",
           "render_report_pdf"]


def monthly_report(service: TimeDeskService, client_id, month: str) -> dict:
    month = validate_month(month)
    client = service.store.get_client(int(client_id))
    entries = service.store.list_entries(client_id=client["id"], month=month)
    billable = [e for e in entries if e["billable"]]
    non_billable = [e for e in entries if not e["billable"]]
    subtotal = sum((e["amount"] for e in billable), Decimal("0.00"))
    vat = quantize_cents(subtotal * VAT_RATE)
    total = subtotal + vat
    billable_secs = sum(e["billable_seconds"] for e in billable)
    raw_secs = sum(e["raw_seconds"] for e in entries)
    by_project: dict[int, dict] = {}
    for entry in entries:
        bucket = by_project.setdefault(entry["project_id"], {
            "project_id": entry["project_id"],
            "project_name": entry["project_name"],
            "entries": 0,
            "billable_seconds": 0,
            "amount": Decimal("0.00"),
        })
        bucket["entries"] += 1
        if entry["billable"]:
            bucket["billable_seconds"] += entry["billable_seconds"]
            bucket["amount"] += entry["amount"]
    for bucket in by_project.values():
        bucket["hours"] = hours_decimal(bucket["billable_seconds"])
    return {
        "client": client,
        "month": month,
        "entries": entries,
        "entry_count": len(entries),
        "billable_entry_count": len(billable),
        "non_billable_entry_count": len(non_billable),
        "billable_seconds": billable_secs,
        "raw_seconds": raw_secs,
        "non_billable_seconds": sum(e["raw_seconds"] for e in non_billable),
        "total_hours": hours_decimal(billable_secs),
        "subtotal": subtotal,
        "vat_rate": VAT_RATE,
        "vat": vat,
        "total": total,
        "unbilled_amount": sum(
            (e["amount"] for e in billable if not e["billed"]), Decimal("0.00")
        ),
        "by_project": sorted(by_project.values(),
                             key=lambda b: b["project_name"].lower()),
    }


def _entry_line_parts(entry: dict) -> tuple[str, str, str, str, str]:
    started = parse_datetime(entry["started_at"])
    when = started.strftime("%Y-%m-%d %H:%M")
    return (
        when,
        entry["project_name"],
        entry["description"] or "-",
        format_hours(entry["billable_seconds"]) if entry["billable"]
        else format_hours(entry["raw_seconds"]),
        format_money(entry["amount"]),
    )


def render_report_text(report: dict) -> str:
    lines = [
        f"TimeDesk monthly report - {report['client']['name']} - {report['month']}",
        "=" * 72,
        f"{'Date/time':<17}{'Project':<24}{'Hours':>7}{'Amount':>12}",
        "-" * 72,
    ]
    for entry in report["entries"]:
        when, project, desc, hours, amount = _entry_line_parts(entry)
        marker = "" if entry["billable"] else " (non-billable)"
        lines.append(f"{when:<17}{project[:23]:<24}{hours:>7}{amount:>12}")
        lines.append(f"    {desc}{marker}")
    if not report["entries"]:
        lines.append("(no entries this month)")
    lines += [
        "-" * 72,
        f"Billable hours: {report['total_hours']:.2f} "
        f"({format_duration(report['billable_seconds'])})",
        f"Subtotal before VAT: {format_money(report['subtotal'])}",
        f"VAT 18%: {format_money(report['vat'])}",
        f"Total including VAT: {format_money(report['total'])}",
    ]
    return "\n".join(lines) + "\n"


def _e(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def render_report_html(report: dict) -> str:
    """Standalone printable Hebrew RTL page (browser print -> PDF)."""
    rows = []
    for entry in report["entries"]:
        when, project, desc, hours, amount = _entry_line_parts(entry)
        note = "" if entry["billable"] else " (לא לחיוב)"
        billed = "חויב" if entry["billed"] else "טרם חויב"
        rows.append(
            "<tr>"
            f"<td>{_e(when)}</td><td>{_e(project)}</td>"
            f"<td>{_e(desc)}{_e(note)}</td><td>{_e(hours)}</td>"
            f"<td>{_e(amount)}</td><td>{_e(billed)}</td>"
            "</tr>"
        )
    if not rows:
        rows.append('<tr><td colspan="6">אין רישומים בחודש זה</td></tr>')
    project_rows = "".join(
        "<tr>"
        f"<td>{_e(b['project_name'])}</td><td>{b['entries']}</td>"
        f"<td>{b['hours']:.2f}</td><td>{_e(format_money(b['amount']))}</td>"
        "</tr>"
        for b in report["by_project"]
    )
    return f"""<!DOCTYPE html>
<html lang="he" dir="rtl">
<head>
<meta charset="utf-8">
<title>דוח חודשי {_e(report['month'])} - {_e(report['client']['name'])}</title>
<style>
body {{ font-family: Arial, Helvetica, sans-serif; margin: 2rem; color: #111; }}
h1 {{ font-size: 1.4rem; }} table {{ border-collapse: collapse; width: 100%;
margin: 1rem 0; }} th, td {{ border: 1px solid #bbb; padding: .4rem .6rem;
text-align: right; }} th {{ background: #eee; }}
.totals {{ font-size: 1.05rem; line-height: 1.9; }}
.totals .grand {{ font-weight: bold; font-size: 1.2rem; }}
@media print {{ body {{ margin: 0; }} .no-print {{ display: none; }} }}
</style>
</head>
<body>
<h1>דוח שעות חודשי - {_e(report['client']['name'])} - {_e(report['month'])}</h1>
<table>
<thead><tr><th>תאריך ושעה</th><th>פרויקט</th><th>תיאור</th><th>שעות</th>
<th>סכום</th><th>סטטוס</th></tr></thead>
<tbody>{''.join(rows)}</tbody>
</table>
<h2>סיכום לפי פרויקט</h2>
<table>
<thead><tr><th>פרויקט</th><th>רישומים</th><th>שעות לחיוב</th><th>סכום</th></tr></thead>
<tbody>{project_rows}</tbody>
</table>
<div class="totals">
<div>סך שעות לחיוב: {report['total_hours']:.2f}</div>
<div>סכום לפני מע"מ: {_e(format_money(report['subtotal']))}</div>
<div>מע"מ 18%: {_e(format_money(report['vat']))}</div>
<div class="grand">סך הכול כולל מע"מ: {_e(format_money(report['total']))}</div>
</div>
<p class="no-print">להדפסה או שמירה כ־PDF: Ctrl+P</p>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Minimal stdlib PDF writer (Latin text; use the HTML view for Hebrew)
# ---------------------------------------------------------------------------

def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _pdf_safe(text: str) -> str:
    # Built-in Helvetica is WinAnsi; replace anything outside it.
    return "".join(c if 32 <= ord(c) < 127 else "?" for c in text)


def render_report_pdf(report: dict) -> bytes:
    """A valid multi-page PDF 1.4 document built with the stdlib only."""
    lines = [
        f"TimeDesk monthly report - {report['client']['name']} - {report['month']}",
        "",
        f"{'Date/time':<17}{'Project':<26}{'Hours':>7}{'Amount':>12}",
        "-" * 64,
    ]
    for entry in report["entries"]:
        when, project, desc, hours, amount = _entry_line_parts(entry)
        amount = amount.replace("₪", "ILS ")
        lines.append(f"{when:<17}{project[:25]:<26}{hours:>7}{amount:>12}")
        marker = "" if entry["billable"] else " (non-billable)"
        lines.append(f"    {desc[:70]}{marker}")
    if not report["entries"]:
        lines.append("(no entries this month)")
    lines += [
        "-" * 64,
        f"Billable hours: {report['total_hours']:.2f}",
        f"Subtotal before VAT: ILS {report['subtotal']:,.2f}",
        f"VAT 18%: ILS {report['vat']:,.2f}",
        f"Total including VAT: ILS {report['total']:,.2f}",
    ]
    per_page = 45
    pages = [lines[i:i + per_page] for i in range(0, len(lines), per_page)] or [[]]

    objects: list[bytes] = []

    def add_object(body: bytes) -> int:
        objects.append(body)
        return len(objects)  # 1-based object number

    font_id = add_object(b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>")
    page_ids = []
    content_ids = []
    for page_lines in pages:
        stream_lines = ["BT /F1 10 Tf 40 800 Td 14 TL"]
        for line in page_lines:
            stream_lines.append(
                f"({_pdf_escape(_pdf_safe(line))}) Tj T*"
            )
        stream_lines.append("ET")
        stream = "\n".join(stream_lines).encode("ascii")
        content_ids.append(add_object(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
            + stream + b"\nendstream"
        ))
        page_ids.append(None)  # filled after pages root id is known
    pages_root_id = len(objects) + len(pages) + 1
    for index, content_id in enumerate(content_ids):
        page_id = add_object(
            b"<< /Type /Page /Parent " + str(pages_root_id).encode()
            + b" 0 R /MediaBox [0 0 595 842] /Contents "
            + str(content_id).encode()
            + b" 0 R /Resources << /Font << /F1 "
            + str(font_id).encode() + b" 0 R >> >> >>"
        )
        page_ids[index] = page_id
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    actual_pages_id = add_object(
        f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode()
    )
    assert actual_pages_id == pages_root_id
    catalog_id = add_object(
        f"<< /Type /Catalog /Pages {pages_root_id} 0 R >>".encode()
    )

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
        f"startxref\n{xref_at}\n%%EOF\n"
    ).encode()
    return bytes(out)
