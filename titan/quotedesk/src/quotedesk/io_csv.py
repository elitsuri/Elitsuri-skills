"""CSV export/import. UTF-8 with BOM on export so Excel opens Hebrew."""

from __future__ import annotations

import csv
import io
from collections import OrderedDict

from .domain import clean_text
from .errors import ValidationError

CATALOG_FIELDS = ["name", "description", "category", "unit", "unit_price"]
QUOTE_FIELDS = ["number", "client_name", "client_phone", "client_email",
                "status", "issue_date", "valid_until", "subtotal",
                "discount_total", "net_total", "vat_rate", "vat_total",
                "grand_total", "payment_terms", "notes"]
QUOTE_IMPORT_FIELDS = ["ref", "client_name", "client_phone", "issue_date",
                       "description", "quantity", "unit", "unit_price",
                       "discount_percent", "notes"]


def _write(rows, fields) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: ("" if row.get(k) is None else row.get(k))
                         for k in fields})
    return "\ufeff" + buffer.getvalue()


def _read(text: str, required: list) -> list:
    if not isinstance(text, str):
        raise ValidationError("CSV content must be text")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if reader.fieldnames is None:
        raise ValidationError("CSV file is empty")
    headers = [h.strip() for h in reader.fieldnames if h]
    missing = [f for f in required if f not in headers]
    if missing:
        raise ValidationError(
            f"CSV is missing required column(s): {', '.join(missing)}")
    rows = []
    for line_no, raw in enumerate(reader, 2):
        row = {(k.strip() if k else k): (v.strip() if isinstance(v, str) else v)
               for k, v in raw.items() if k}
        if not any(row.values()):
            continue
        row["_line"] = line_no
        rows.append(row)
    return rows


def export_catalog_csv(items) -> str:
    return _write(items, CATALOG_FIELDS)


def import_catalog_csv(service, text: str) -> dict:
    rows = _read(text, ["name", "unit_price"])
    created, errors = [], []
    for row in rows:
        try:
            item = service.add_catalog_item(
                row.get("name", ""), row.get("unit_price", ""),
                description=row.get("description", ""),
                category=row.get("category", ""), unit=row.get("unit", ""))
            created.append(item["id"])
        except ValidationError as exc:
            errors.append(f"line {row['_line']}: {exc}")
    return {"created": created, "errors": errors}


def export_quotes_csv(quotes) -> str:
    rows = []
    for quote in quotes:
        row = dict(quote)
        row["issue_date"] = quote["issue_date"].isoformat()
        row["valid_until"] = (quote["valid_until"].isoformat()
                              if quote["valid_until"] else "")
        rows.append(row)
    return _write(rows, QUOTE_FIELDS)


def import_quotes_csv(service, text: str) -> dict:
    """One row per line item; rows sharing ``ref`` form one quote."""
    rows = _read(text, ["client_name", "description", "unit_price"])
    groups: "OrderedDict[str, list]" = OrderedDict()
    for row in rows:
        key = row.get("ref") or f"line-{row['_line']}"
        groups.setdefault(key, []).append(row)
    created, errors = [], []
    for key, group in groups.items():
        first = group[0]
        try:
            items = [{
                "description": r.get("description", ""),
                "quantity": r.get("quantity") or "1",
                "unit": r.get("unit", ""),
                "unit_price": r.get("unit_price", ""),
            } for r in group]
            quote = service.create_quote(
                client_name=first.get("client_name", ""),
                client_phone=first.get("client_phone", ""),
                client_email=first.get("client_email", ""),
                items=items,
                issue_date=first.get("issue_date") or None,
                discount_percent=first.get("discount_percent") or 0,
                notes=clean_text(first.get("notes", ""), "notes",
                                 max_len=2000))
            created.append(quote["number"])
        except ValidationError as exc:
            errors.append(f"ref {key}: {exc}")
    return {"created": created, "errors": errors}
