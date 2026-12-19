"""CSV import/export with spreadsheet formula-injection guard."""
from __future__ import annotations

import csv
import io
import re

from .errors import ValidationError

CLIENT_FIELDS = ["id", "name", "id_number", "phone", "email", "address",
                 "notes"]
MATTER_FIELDS = ["id", "client_id", "client_name", "title", "area",
                 "status", "court", "case_number", "opposing_party",
                 "attorney", "hourly_rate_cents", "opened_on", "closed_on"]


def _safe_cell(value):
    text = "" if value is None else str(value)
    stripped = text.lstrip(" \t\r")
    if stripped[:1] in ("=", "+", "-", "@"):
        # international phone numbers are not formulas
        if re.fullmatch(r"\+[\d\s()\-]+", stripped):
            return text
        return "'" + text
    return text


def export_csv(rows, fields):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({f: _safe_cell(row.get(f, "")) for f in fields})
    return "\ufeff" + buffer.getvalue()  # BOM: Hebrew in Excel


def import_clients(service, text):
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or "name" not in reader.fieldnames:
        raise ValidationError("CSV must have a header with a 'name' column")
    created, errors = [], []
    for line_no, row in enumerate(reader, start=2):
        try:
            created.append(service.add_client(
                row.get("name", ""), id_number=row.get("id_number", "") or "",
                phone=row.get("phone", "") or "",
                email=row.get("email", "") or "",
                address=row.get("address", "") or "",
                notes=row.get("notes", "") or ""))
        except Exception as exc:  # per-row report, keep importing the rest
            errors.append({"line": line_no, "error": str(exc)})
    return {"created_ids": created, "errors": errors}
