"""CSV export/import (backup).

Format v1: an optional first metadata line
``#profitdesk-settings:{json}`` carrying the store settings, then a
header row, then one row per product. A spreadsheet can open the file
(the metadata line is a single extra row that may be deleted; import
then keeps the current settings). Import validates every row before
writing anything, so a bad file never half-imports.
"""

from __future__ import annotations

import csv
import io
import json
from typing import Optional

from .domain import Product, Settings
from .errors import ValidationError
from .store import Store

__all__ = ["COLUMNS", "export_csv", "import_csv", "parse_csv", "render_csv"]

COLUMNS = [
    "sku", "name", "sale_price_incl_vat", "product_cost", "shipping_cost",
    "packaging_cost", "payment_fee_percent", "returns_percent",
    "ad_cost_per_sale", "monthly_units",
]

_SETTINGS_PREFIX = "#profitdesk-settings:"
_MAX_ROWS = 100_000


def render_csv(products: list[Product], settings: Optional[Settings]) -> str:
    buffer = io.StringIO()
    if settings is not None:
        buffer.write(
            _SETTINGS_PREFIX
            + json.dumps(settings.to_dict(), ensure_ascii=False, sort_keys=True)
            + "\n"
        )
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS, lineterminator="\n")
    writer.writeheader()
    for product in products:
        writer.writerow(product.to_dict())
    return buffer.getvalue()


def export_csv(store: Store) -> str:
    return render_csv(store.list_products(), store.get_settings())


def parse_csv(text: str) -> tuple[list[Product], Optional[Settings]]:
    if not isinstance(text, str):
        raise ValidationError("CSV content must be text")
    # Strip a UTF-8 BOM some spreadsheet tools add.
    text = text.lstrip("\ufeff")
    lines = text.splitlines()
    settings: Optional[Settings] = None
    if lines and lines[0].startswith(_SETTINGS_PREFIX):
        raw = lines[0][len(_SETTINGS_PREFIX):]
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            raise ValidationError(
                "settings metadata line is not valid JSON"
            ) from None
        if not isinstance(data, dict):
            raise ValidationError("settings metadata must be a JSON object")
        settings = Settings.from_dict(data)
        lines = lines[1:]
    reader = csv.DictReader(io.StringIO("\n".join(lines)))
    if reader.fieldnames is None:
        raise ValidationError("CSV file is empty")
    header = [h.strip() for h in reader.fieldnames]
    missing = [c for c in ("sku", "name", "sale_price_incl_vat")
               if c not in header]
    if missing:
        raise ValidationError(
            f"CSV header is missing column(s): {', '.join(missing)}"
        )
    unknown = [h for h in header if h not in COLUMNS]
    if unknown:
        raise ValidationError(
            f"CSV header has unknown column(s): {', '.join(unknown)}"
        )
    products: list[Product] = []
    seen: set[str] = set()
    for line_number, row in enumerate(reader, start=2):
        if row is None or all(
            value is None or str(value).strip() == ""
            for value in row.values()
        ):
            continue
        if len(products) >= _MAX_ROWS:
            raise ValidationError(f"CSV has more than {_MAX_ROWS} rows")
        cleaned = {
            key.strip(): (value.strip() if isinstance(value, str) else value)
            for key, value in row.items()
            if key is not None
        }
        try:
            product = Product.from_dict(cleaned)
        except ValidationError as exc:
            raise ValidationError(
                f"CSV line {line_number}: {exc}"
            ) from None
        if product.sku in seen:
            raise ValidationError(
                f"CSV line {line_number}: duplicate sku {product.sku!r}"
            )
        seen.add(product.sku)
        products.append(product)
    return products, settings


def import_csv(store: Store, text: str, *, mode: str = "replace") -> int:
    products, settings = parse_csv(text)
    return store.import_products(products, settings, mode=mode)
