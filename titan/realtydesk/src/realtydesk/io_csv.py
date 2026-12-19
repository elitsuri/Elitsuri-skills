"""CSV export/import for clients and properties.

Format: UTF-8 (with BOM on export so Excel opens Hebrew correctly),
comma separated, list fields joined with ';'. Import validates every
row through the domain model; bad rows are reported, never half-saved
silently — the caller gets (imported, errors).
"""
from __future__ import annotations

import csv
import io

from .domain import Client, Property
from .errors import ValidationError

CLIENT_FIELDS = [
    "id", "name", "phone", "kind", "budget_min", "budget_max", "areas",
    "rooms_min", "rooms_max", "requirements", "status", "follow_up_date",
    "notes",
]
PROPERTY_FIELDS = [
    "id", "address", "area", "city", "listing_type", "price", "rooms",
    "floor", "total_floors", "owner_name", "owner_phone", "features",
    "status", "notes",
]
MAX_IMPORT_ROWS = 10_000


def _dump(rows, fields):
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()


def export_clients_csv(store):
    rows = []
    for c in store.list_clients():
        row = c.to_dict()
        row["areas"] = ";".join(c.areas)
        row["requirements"] = ";".join(c.requirements)
        rows.append(row)
    return _dump(rows, CLIENT_FIELDS)


def export_properties_csv(store):
    rows = []
    for p in store.list_properties():
        row = p.to_dict()
        row["features"] = ";".join(p.features)
        rows.append(row)
    return _dump(rows, PROPERTY_FIELDS)


def write_csv_file(path, text):
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        fh.write(text)


def _read_rows(text, required):
    if text.startswith("\ufeff"):
        text = text[1:]
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise ValidationError("CSV file is empty")
    missing = [f for f in required if f not in reader.fieldnames]
    if missing:
        raise ValidationError(
            f"CSV is missing columns: {', '.join(missing)}")
    rows = list(reader)
    if len(rows) > MAX_IMPORT_ROWS:
        raise ValidationError(f"CSV has more than {MAX_IMPORT_ROWS} rows")
    return rows


def _num(row, field, default=0):
    value = (row.get(field) or "").strip()
    return default if value == "" else value


def import_clients_csv(store, text):
    rows = _read_rows(text, ["name", "phone", "budget_max"])
    imported, errors = 0, []
    for i, row in enumerate(rows, start=2):  # line 1 is the header
        try:
            client = Client(
                name=row.get("name") or "", phone=row.get("phone") or "",
                kind=(row.get("kind") or "buyer").strip() or "buyer",
                budget_min=_num(row, "budget_min"),
                budget_max=_num(row, "budget_max"),
                areas=row.get("areas") or "",
                rooms_min=_num(row, "rooms_min"),
                rooms_max=_num(row, "rooms_max"),
                requirements=row.get("requirements") or "",
                status=(row.get("status") or "new").strip() or "new",
                follow_up_date=(row.get("follow_up_date") or "").strip() or None,
                notes=row.get("notes") or "")
            store.add_client(client)
            imported += 1
        except ValidationError as exc:
            errors.append(f"line {i}: {exc}")
    return imported, errors


def import_properties_csv(store, text):
    rows = _read_rows(text, ["address", "price", "rooms"])
    imported, errors = 0, []
    for i, row in enumerate(rows, start=2):
        try:
            prop = Property(
                address=row.get("address") or "", area=row.get("area") or "",
                city=row.get("city") or "",
                listing_type=(row.get("listing_type") or "sale").strip() or "sale",
                price=_num(row, "price"), rooms=_num(row, "rooms"),
                floor=_num(row, "floor"), total_floors=_num(row, "total_floors"),
                owner_name=row.get("owner_name") or "",
                owner_phone=(row.get("owner_phone") or "").strip(),
                features=row.get("features") or "",
                status=(row.get("status") or "active").strip() or "active",
                notes=row.get("notes") or "")
            store.add_property(prop)
            imported += 1
        except ValidationError as exc:
            errors.append(f"line {i}: {exc}")
    return imported, errors
