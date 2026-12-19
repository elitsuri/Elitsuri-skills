"""SQLite persistence for MenuDesk.

Decimals are stored as TEXT (their exact ``str`` form) so no binary
floating point ever touches money. Dish cost is never stored: it is
always recomputed from current ingredient prices, which is exactly
why editing one ingredient price instantly reprices every dish that
uses it.
"""

from __future__ import annotations

import os
import sqlite3
from decimal import Decimal
from pathlib import Path

from .domain import DEFAULT_TARGET_PERCENT, Dish, Ingredient, RecipeLine, validate_target
from .errors import ConflictError, NotFoundError

SCHEMA = """
CREATE TABLE IF NOT EXISTS ingredients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    unit TEXT NOT NULL,
    price_per_unit TEXT NOT NULL,
    waste_percent TEXT NOT NULL DEFAULT '0'
);
CREATE TABLE IF NOT EXISTS dishes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    category TEXT NOT NULL DEFAULT 'General',
    sale_price TEXT NOT NULL,
    target_percent TEXT
);
CREATE TABLE IF NOT EXISTS recipe_lines (
    dish_id INTEGER NOT NULL REFERENCES dishes(id) ON DELETE CASCADE,
    ingredient_id INTEGER NOT NULL REFERENCES ingredients(id) ON DELETE RESTRICT,
    quantity TEXT NOT NULL,
    PRIMARY KEY (dish_id, ingredient_id)
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            parent = Path(self.path).expanduser().parent
            if str(parent):
                parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")

    def close(self):
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def init(self):
        with self.conn:
            self.conn.executescript(SCHEMA)
            self.conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES ('target_percent', ?)",
                (str(DEFAULT_TARGET_PERCENT),),
            )
        if self.path != ":memory:":
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    # -- settings ----------------------------------------------------
    def get_target(self) -> Decimal:
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key = 'target_percent'"
        ).fetchone()
        return Decimal(row["value"]) if row else DEFAULT_TARGET_PERCENT

    def set_target(self, value) -> Decimal:
        target = validate_target(value)
        with self.conn:
            self.conn.execute(
                "INSERT INTO settings(key, value) VALUES ('target_percent', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(target),),
            )
        return target

    # -- ingredients -------------------------------------------------
    def add_ingredient(self, ingredient: Ingredient) -> Ingredient:
        try:
            with self.conn:
                cur = self.conn.execute(
                    "INSERT INTO ingredients(name, unit, price_per_unit, waste_percent) "
                    "VALUES (?, ?, ?, ?)",
                    (ingredient.name, ingredient.unit,
                     str(ingredient.price_per_unit), str(ingredient.waste_percent)),
                )
        except sqlite3.IntegrityError:
            raise ConflictError(f"ingredient already exists: {ingredient.name}") from None
        ingredient.id = cur.lastrowid
        return ingredient

    def _row_to_ingredient(self, row) -> Ingredient:
        return Ingredient(
            id=row["id"], name=row["name"], unit=row["unit"],
            price_per_unit=Decimal(row["price_per_unit"]),
            waste_percent=Decimal(row["waste_percent"]),
        )

    def get_ingredient(self, ref) -> Ingredient:
        """Look up by id (int / digit string) or exact name."""
        row = None
        if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().isdigit()):
            row = self.conn.execute(
                "SELECT * FROM ingredients WHERE id = ?", (int(ref),)
            ).fetchone()
        if row is None and isinstance(ref, str):
            row = self.conn.execute(
                "SELECT * FROM ingredients WHERE name = ? COLLATE NOCASE",
                (ref.strip(),),
            ).fetchone()
        if row is None:
            raise NotFoundError(f"ingredient not found: {ref}")
        return self._row_to_ingredient(row)

    def list_ingredients(self) -> list[Ingredient]:
        rows = self.conn.execute(
            "SELECT * FROM ingredients ORDER BY name COLLATE NOCASE"
        ).fetchall()
        return [self._row_to_ingredient(r) for r in rows]

    def update_ingredient(self, ingredient: Ingredient) -> Ingredient:
        if ingredient.id is None:
            raise NotFoundError("ingredient has no id")
        self.get_ingredient(ingredient.id)
        try:
            with self.conn:
                self.conn.execute(
                    "UPDATE ingredients SET name=?, unit=?, price_per_unit=?, "
                    "waste_percent=? WHERE id=?",
                    (ingredient.name, ingredient.unit,
                     str(ingredient.price_per_unit), str(ingredient.waste_percent),
                     ingredient.id),
                )
        except sqlite3.IntegrityError:
            raise ConflictError(f"ingredient already exists: {ingredient.name}") from None
        return ingredient

    def delete_ingredient(self, ref) -> Ingredient:
        ingredient = self.get_ingredient(ref)
        used = self.conn.execute(
            "SELECT COUNT(*) AS n FROM recipe_lines WHERE ingredient_id = ?",
            (ingredient.id,),
        ).fetchone()["n"]
        if used:
            raise ConflictError(
                f"ingredient {ingredient.name} is used by {used} dish(es); "
                "remove it from those recipes first"
            )
        with self.conn:
            self.conn.execute("DELETE FROM ingredients WHERE id = ?", (ingredient.id,))
        return ingredient

    def ingredient_usage(self, ingredient_id: int) -> list[str]:
        rows = self.conn.execute(
            "SELECT d.name FROM recipe_lines r JOIN dishes d ON d.id = r.dish_id "
            "WHERE r.ingredient_id = ? ORDER BY d.name COLLATE NOCASE",
            (ingredient_id,),
        ).fetchall()
        return [r["name"] for r in rows]

    # -- dishes ------------------------------------------------------
    def add_dish(self, dish: Dish) -> Dish:
        try:
            with self.conn:
                cur = self.conn.execute(
                    "INSERT INTO dishes(name, category, sale_price, target_percent) "
                    "VALUES (?, ?, ?, ?)",
                    (dish.name, dish.category, str(dish.sale_price),
                     str(dish.target_percent) if dish.target_percent is not None else None),
                )
                dish.id = cur.lastrowid
                for line in dish.lines:
                    self._insert_line(dish.id, line)
        except sqlite3.IntegrityError as exc:
            raise ConflictError(f"dish already exists or bad recipe: {dish.name} ({exc})") from None
        return self.get_dish(dish.id)

    def _insert_line(self, dish_id: int, line: RecipeLine):
        self.conn.execute(
            "INSERT INTO recipe_lines(dish_id, ingredient_id, quantity) VALUES (?, ?, ?) "
            "ON CONFLICT(dish_id, ingredient_id) DO UPDATE SET quantity = excluded.quantity",
            (dish_id, line.ingredient_id, str(line.quantity)),
        )

    def set_recipe_line(self, dish_ref, ingredient_ref, quantity) -> Dish:
        dish = self.get_dish(dish_ref)
        ingredient = self.get_ingredient(ingredient_ref)
        line = RecipeLine(ingredient_id=ingredient.id, quantity=quantity)
        with self.conn:
            self._insert_line(dish.id, line)
        return self.get_dish(dish.id)

    def remove_recipe_line(self, dish_ref, ingredient_ref) -> Dish:
        dish = self.get_dish(dish_ref)
        ingredient = self.get_ingredient(ingredient_ref)
        with self.conn:
            cur = self.conn.execute(
                "DELETE FROM recipe_lines WHERE dish_id = ? AND ingredient_id = ?",
                (dish.id, ingredient.id),
            )
        if cur.rowcount == 0:
            raise NotFoundError(f"{dish.name} does not use {ingredient.name}")
        return self.get_dish(dish.id)

    def _load_lines(self, dish_id: int) -> list[RecipeLine]:
        rows = self.conn.execute(
            "SELECT r.ingredient_id, r.quantity, i.* FROM recipe_lines r "
            "JOIN ingredients i ON i.id = r.ingredient_id WHERE r.dish_id = ? "
            "ORDER BY i.name COLLATE NOCASE",
            (dish_id,),
        ).fetchall()
        lines = []
        for row in rows:
            ingredient = Ingredient(
                id=row["ingredient_id"], name=row["name"], unit=row["unit"],
                price_per_unit=Decimal(row["price_per_unit"]),
                waste_percent=Decimal(row["waste_percent"]),
            )
            lines.append(RecipeLine(
                ingredient_id=row["ingredient_id"],
                quantity=Decimal(row["quantity"]), ingredient=ingredient,
            ))
        return lines

    def _row_to_dish(self, row, with_lines: bool = True) -> Dish:
        dish = Dish(
            id=row["id"], name=row["name"], category=row["category"],
            sale_price=Decimal(row["sale_price"]),
            target_percent=Decimal(row["target_percent"]) if row["target_percent"] else None,
        )
        if with_lines:
            dish.lines = self._load_lines(dish.id)
        return dish

    def get_dish(self, ref) -> Dish:
        row = None
        if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().isdigit()):
            row = self.conn.execute("SELECT * FROM dishes WHERE id = ?", (int(ref),)).fetchone()
        if row is None and isinstance(ref, str):
            row = self.conn.execute(
                "SELECT * FROM dishes WHERE name = ? COLLATE NOCASE", (ref.strip(),)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"dish not found: {ref}")
        return self._row_to_dish(row)

    def list_dishes(self) -> list[Dish]:
        rows = self.conn.execute(
            "SELECT * FROM dishes ORDER BY name COLLATE NOCASE"
        ).fetchall()
        return [self._row_to_dish(r) for r in rows]

    def update_dish(self, dish: Dish) -> Dish:
        if dish.id is None:
            raise NotFoundError("dish has no id")
        self.get_dish(dish.id)
        try:
            with self.conn:
                self.conn.execute(
                    "UPDATE dishes SET name=?, category=?, sale_price=?, target_percent=? "
                    "WHERE id=?",
                    (dish.name, dish.category, str(dish.sale_price),
                     str(dish.target_percent) if dish.target_percent is not None else None,
                     dish.id),
                )
        except sqlite3.IntegrityError:
            raise ConflictError(f"dish already exists: {dish.name}") from None
        return self.get_dish(dish.id)

    def delete_dish(self, ref) -> Dish:
        dish = self.get_dish(ref)
        with self.conn:
            self.conn.execute("DELETE FROM dishes WHERE id = ?", (dish.id,))
        return dish

    def counts(self) -> dict:
        return {
            "ingredients": self.conn.execute("SELECT COUNT(*) n FROM ingredients").fetchone()["n"],
            "dishes": self.conn.execute("SELECT COUNT(*) n FROM dishes").fetchone()["n"],
            "recipe_lines": self.conn.execute("SELECT COUNT(*) n FROM recipe_lines").fetchone()["n"],
        }
