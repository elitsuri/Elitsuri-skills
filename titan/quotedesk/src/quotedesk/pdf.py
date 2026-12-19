"""Minimal PDF 1.4 writer (stdlib only, no embedded fonts).

The built-in Helvetica font cannot render Hebrew glyphs, so this PDF is
an ASCII summary (numbers, totals, dates). The HTML print view is the
full Hebrew document and can be saved as PDF from any browser.
"""

from __future__ import annotations


def _ascii(text) -> str:
    return str(text).encode("ascii", "replace").decode("ascii")


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def quote_pdf_bytes(profile: dict, quote: dict) -> bytes:
    lines = [
        "QUOTE (hatza'at mechir) - NOT A TAX INVOICE",
        f"Number: {quote['number']}",
        f"Issue date: {quote['issue_date'].isoformat()}",
        f"Valid until: {quote['valid_until'].isoformat() if quote['valid_until'] else '-'}",
        f"Status: {quote['status']}",
        f"Business: {_ascii(profile.get('business_name', ''))}",
        f"Dealer number: {_ascii(profile.get('dealer_number', ''))}",
        f"Client: {_ascii(quote['client_name'])}",
        "",
        "Items:",
    ]
    for index, item in enumerate(quote["items"], 1):
        lines.append(
            f"{index}. {_ascii(item['description'])} | qty {item['quantity']}"
            f" | unit {item['unit_price']} ILS | total {item['line_total']} ILS")
    lines += [
        "",
        f"Subtotal: {quote['subtotal']} ILS",
        f"Discount: {quote['discount_total']} ILS",
        f"Net before VAT: {quote['net_total']} ILS",
        f"VAT {quote['vat_rate']}%: {quote['vat_total']} ILS",
        f"TOTAL incl. VAT: {quote['grand_total']} ILS",
        "",
        "This document is a price quote only, not a tax invoice.",
        "Full Hebrew version: use the HTML print view.",
    ]
    return text_pdf_bytes(lines)


def text_pdf_bytes(lines, *, lines_per_page: int = 45) -> bytes:
    pages = [lines[i:i + lines_per_page]
             for i in range(0, max(len(lines), 1), lines_per_page)] or [[]]
    objects = []  # list of bytes, object numbers start at 1

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    font_id = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    page_ids = []
    content_ids = []
    for page in pages:
        stream_lines = ["BT /F1 11 Tf 50 800 Td 15 TL"]
        for line in page:
            stream_lines.append(f"({_escape(_ascii(line))}) Tj T*")
        stream_lines.append("ET")
        stream = "\n".join(stream_lines).encode("ascii")
        content_ids.append(add(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
            + stream + b"\nendstream"))
    pages_id_placeholder = len(objects) + len(pages) + 1
    for content_id in content_ids:
        page_ids.append(add(
            f"<< /Type /Page /Parent {pages_id_placeholder} 0 R"
            f" /MediaBox [0 0 595 842] /Contents {content_id} 0 R"
            f" /Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode()))
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    pages_id = add(f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>"
                   .encode())
    assert pages_id == pages_id_placeholder
    catalog_id = add(f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode())

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
            f"startxref\n{xref_at}\n%%EOF\n").encode()
    return bytes(out)
