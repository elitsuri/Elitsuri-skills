"""SQLite persistence. Decimals are stored as TEXT, never as REAL,
so no binary floating point ever touches a money value."""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Iterable, Optional, Union

from .domain import Product, Settings
from .errors import ConflictError, NotFoundError, ValidationError

__all__ = ["Store"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS products (
    sku TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    sale_price_incl_vat TEXT NOT NULL,
    product_cost TEXT NOT NULL,
    shipping_cost TEXT NOT NULL,
    packaging_cost TEXT NOT NULL,
    payment_fee_percent TEXT NOT NULL,
    returns_percent TEXT NOT NULL,
    ad_cost_per_sale TEXT NOT NULL,
    monthly_units INTEGER NOT NULL DEFAULT 0
);
"""

_COLUMNS = (
    "sku", "name", "sale_price_incl_vat", "product_cost", "shipping_cost",
    "packaging_cost", "payment_fee_percent", "returns_percent",
    "ad_cost_per_sale", "monthly_units",
)


class Store:
    """A single-file local store. ``:memory:`` is supported for tests."""

    def __init__(self, path: Union[str, os.PathLike]) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            parent = Path(self.path).expanduser().parent
            if str(parent):
                parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- settings -----------------------------------------------------
    def get_settings(self) -> Settings:
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, value FROM settings"
            ).fetchall()
        data = {row["key"]: row["value"] for row in rows}
        return Settings.from_dict(data)

    def save_settings(self, settings: Settings) -> Settings:
        if not isinstance(settings, Settings):
            raise ValidationError("settings must be a Settings instance")
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                list(settings.to_dict().items()),
            )
        return settings

    # -- products -----------------------------------------------------
    def add_product(self, product: Product) -> Product:
        with self._lock:
            try:
                with self._conn:
                    self._insert(product)
            except sqlite3.IntegrityError:
                raise ConflictError(
                    f"a product with sku {product.sku!r} already exists"
                ) from None
        return product

    def _insert(self, product: Product) -> None:
        data = product.to_dict()
        placeholders = ", ".join("?" for _ in _COLUMNS)
        self._conn.execute(
            f"INSERT INTO products({', '.join(_COLUMNS)}) "
            f"VALUES({placeholders})",
            [data[c] if c != "monthly_units" else product.monthly_units
             for c in _COLUMNS],
        )

    def update_product(self, product: Product) -> Product:
        data = product.to_dict()
        assignments = ", ".join(f"{c}=?" for c in _COLUMNS if c != "sku")
        values = [
            data[c] if c != "monthly_units" else product.monthly_units
            for c in _COLUMNS if c != "sku"
        ]
        with self._lock, self._conn:
            cursor = self._conn.execute(
                f"UPDATE products SET {assignments} WHERE sku=?",
                [*values, product.sku],
            )
            if cursor.rowcount == 0:
                raise NotFoundError(f"no product with sku {product.sku!r}")
        return product

    def upsert_product(self, product: Product) -> Product:
        with self._lock:
            exists = self.get_product(product.sku, missing_ok=True)
        if exists is None:
            return self.add_product(product)
        return self.update_product(product)

    def get_product(
        self, sku: str, *, missing_ok: bool = False
    ) -> Optional[Product]:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {', '.join(_COLUMNS)} FROM products WHERE sku=?",
                (sku,),
            ).fetchone()
        if row is None:
            if missing_ok:
                return None
            raise NotFoundError(f"no product with sku {sku!r}")
        return Product.from_dict(dict(row))

    def list_products(self) -> list[Product]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {', '.join(_COLUMNS)} FROM products ORDER BY sku"
            ).fetchall()
        return [Product.from_dict(dict(row)) for row in rows]

    def delete_product(self, sku: str) -> None:
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "DELETE FROM products WHERE sku=?", (sku,)
            )
            if cursor.rowcount == 0:
                raise NotFoundError(f"no product with sku {sku!r}")

    def count_products(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM products"
            ).fetchone()
        return int(row["n"])

    def replace_all(
        self,
        products: Iterable[Product],
        settings: Optional[Settings] = None,
    ) -> int:
        """Atomically replace the catalogue (used by CSV import)."""
        items = list(products)
        seen: set[str] = set()
        for product in items:
            if product.sku in seen:
                raise ConflictError(
                    f"duplicate sku {product.sku!r} in import data"
                )
            seen.add(product.sku)
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM products")
            for product in items:
                self._insert(product)
            if settings is not None:
                self._conn.executemany(
                    "INSERT INTO settings(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    list(settings.to_dict().items()),
                )
        return len(items)

    def import_products(
        self,
        products: Iterable[Product],
        settings: Optional[Settings] = None,
        *,
        mode: str = "replace",
    ) -> int:
        if mode == "replace":
            return self.replace_all(products, settings)
        if mode != "append":
            raise ValidationError("import mode must be 'replace' or 'append'")
        items = list(products)
        seen: set[str] = set()
        for product in items:
            if product.sku in seen:
                raise ConflictError(
                    f"duplicate sku {product.sku!r} in import data"
                )
            seen.add(product.sku)
        with self._lock:
            try:
                with self._conn:
                    for product in items:
                        self._insert(product)
                    if settings is not None:
                        self._conn.executemany(
                            "INSERT INTO settings(key, value) VALUES(?, ?) "
                            "ON CONFLICT(key) DO UPDATE SET "
                            "value=excluded.value",
                            list(settings.to_dict().items()),
                        )
            except sqlite3.IntegrityError as exc:
                raise ConflictError(
                    "import conflicts with an existing sku; "
                    "nothing was imported"
                ) from exc
        return len(items)
