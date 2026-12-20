"""Service layer for BakeryDesk Pro.

Every mutating method runs inside ``Store.transaction()``
(``BEGIN IMMEDIATE``) and re-checks state, stock, capacity and
balances inside that transaction, so concurrent CLI/dashboard
processes cannot double-spend ingredient stock, finished goods,
station capacity or payments.

Core invariants enforced here:

* Ingredient stock never goes negative; every change is an audited
  ``stock_movements`` row carrying the balance after the change.
* Planned production *reserves* ingredients (availability = stock
  minus other planned orders); starting production consumes them.
* A station's overlapping planned/in-production quantity never
  exceeds its capacity for any time window.
* Finished goods are sold FEFO (earliest expiry first) and a sale or
  wholesale invoice can never sell more than was produced.
* A cake order can be confirmed only once its deposit is paid.
* Payments never exceed the amount due; refunds never exceed what
  was paid.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from decimal import Decimal

from .domain import (
    CAKE_SIZES,
    CAKE_TRANSITIONS,
    CUSTOMER_KINDS,
    DEFAULT_DEPOSIT_PERCENT,
    DEFAULT_TARGET_FOOD_COST_PERCENT,
    FULFILLMENT_KINDS,
    INGREDIENT_UNITS,
    MAX_CENTS,
    MAX_ID,
    MAX_QUANTITY,
    MOVEMENT_KINDS,
    PAYMENT_KINDS,
    PAYMENT_METHODS,
    PRODUCT_CATEGORIES,
    PRODUCTION_TRANSITIONS,
    SHIFT_STATUSES,
    STAFF_ROLES,
    STATION_KINDS,
    WASTE_KINDS,
    WHOLESALE_TIERS,
    add_hours,
    batch_cost_cents,
    cancellation_fee,
    discount_gross,
    food_cost_percent_x100,
    format_datetime,
    format_milli,
    labor_cost_cents,
    line_gross_cents,
    margin_cents,
    normalize_phone,
    now_local_iso,
    order_totals,
    overlaps,
    peak_load,
    parse_date,
    parse_datetime,
    parse_milli,
    round_half_up_div,
    scaled_requirement_milli,
    suggested_gross_price_cents,
    today_iso,
    unit_cost_cents,
    validate_cents,
    validate_choice,
    validate_email,
    validate_int,
    validate_name,
    validate_phone,
    validate_text,
    vat_split,
    waste_percent_x100,
)
from .errors import ConflictError, NotFoundError, ValidationError
from .store import Store


def _row(row) -> dict | None:
    return dict(row) if row is not None else None


def _rows(rows) -> list[dict]:
    return [dict(row) for row in rows]


class BakeryService:
    """All bakery operations over one :class:`Store`."""

    def __init__(self, store: Store):
        self.store = store

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _get(self, conn, table: str, record_id, label: str) -> dict:
        validate_int(record_id, f"{label}_id", minimum=1, maximum=MAX_ID)
        row = conn.execute(
            f"SELECT * FROM {table} WHERE id = ?", (record_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"{label} {record_id} does not exist.")
        return dict(row)

    def _insert(self, conn, table: str, values: dict) -> int:
        columns = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        try:
            cursor = conn.execute(
                f"INSERT INTO {table} ({columns}) VALUES ({marks})",
                tuple(values.values()))
        except sqlite3.IntegrityError as exc:
            raise ConflictError(
                f"Cannot create {table} record: {exc}") from None
        return cursor.lastrowid

    def _update(self, conn, table: str, record_id: int, values: dict) -> None:
        assignments = ", ".join(f"{key} = ?" for key in values)
        try:
            conn.execute(
                f"UPDATE {table} SET {assignments} WHERE id = ?",
                (*values.values(), record_id))
        except sqlite3.IntegrityError as exc:
            raise ConflictError(
                f"Cannot update {table} record: {exc}") from None

    def _check_unique_contact(self, conn, table, phone, email,
                              exclude_id=None) -> None:
        rows = conn.execute(
            f"SELECT id, phone, email FROM {table}").fetchall()
        wanted_phone = normalize_phone(phone)
        wanted_email = (email or "").strip().lower()
        for row in rows:
            if exclude_id is not None and row["id"] == exclude_id:
                continue
            if wanted_phone and normalize_phone(row["phone"]) == wanted_phone:
                raise ConflictError(
                    f"Another {table[:-1]} already uses this phone number.")
            if wanted_email and (row["email"] or "").strip().lower() == wanted_email:
                raise ConflictError(
                    f"Another {table[:-1]} already uses this email address.")

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def get_setting(self, key: str, default: str = "") -> str:
        key = validate_text(key, "key", required=True, max_length=80)
        with self.store.lock:
            row = self.store.conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def set_setting(self, key: str, value) -> dict:
        key = validate_text(key, "key", required=True, max_length=80)
        value = validate_text(value, "value", max_length=500)
        if key in ("default_deposit_percent",
                   "target_food_cost_percent"):
            low = 0 if key == "default_deposit_percent" else 1
            try:
                parsed = int(value)
            except ValueError:
                raise ValidationError(
                    f"Setting {key} must be an integer between "
                    f"{low} and 100.") from None
            if not low <= parsed <= 100 or str(parsed) != value:
                raise ValidationError(
                    f"Setting {key} must be an integer between "
                    f"{low} and 100.")
            value = str(parsed)
        with self.store.transaction() as conn:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value))
        return {"key": key, "value": value}

    def default_deposit_percent(self) -> int:
        raw = self.get_setting("default_deposit_percent", "")
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return DEFAULT_DEPOSIT_PERCENT
        return value if 0 <= value <= 100 else DEFAULT_DEPOSIT_PERCENT

    def target_food_cost_percent(self) -> int:
        raw = self.get_setting("target_food_cost_percent", "")
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return DEFAULT_TARGET_FOOD_COST_PERCENT
        return value if 1 <= value <= 100 else DEFAULT_TARGET_FOOD_COST_PERCENT

    # ------------------------------------------------------------------
    # Ingredients and stock
    # ------------------------------------------------------------------
    def add_ingredient(self, name, unit="kg", supplier="",
                       cost_per_unit_cents=0, stock=0, low_stock=0,
                       expiry_date=None) -> dict:
        name = validate_name(name)
        unit = validate_choice(unit, "unit", INGREDIENT_UNITS)
        supplier = validate_text(supplier, "supplier", max_length=200)
        validate_cents(cost_per_unit_cents, "cost_per_unit_cents")
        stock_milli = parse_milli(stock, "stock")
        low_stock_milli = parse_milli(low_stock, "low_stock")
        expiry = parse_date(expiry_date).isoformat() if expiry_date else None
        with self.store.transaction() as conn:
            ingredient_id = self._insert(conn, "ingredients", {
                "name": name, "unit": unit, "supplier": supplier,
                "cost_per_unit_cents": cost_per_unit_cents,
                "stock_milli": stock_milli,
                "low_stock_milli": low_stock_milli,
                "expiry_date": expiry,
            })
            if stock_milli:
                self._insert(conn, "stock_movements", {
                    "ingredient_id": ingredient_id,
                    "delta_milli": stock_milli,
                    "balance_after_milli": stock_milli,
                    "kind": "receipt", "reason": "opening stock",
                })
            return self._ingredient_view(conn, ingredient_id)

    def _ingredient_view(self, conn, ingredient_id) -> dict:
        ingredient = self._get(conn, "ingredients", ingredient_id, "ingredient")
        ingredient["stock"] = format_milli(ingredient["stock_milli"])
        ingredient["low_stock"] = format_milli(ingredient["low_stock_milli"])
        ingredient["reserved_milli"] = self._reserved_milli(conn, ingredient_id)
        ingredient["available_milli"] = (
            ingredient["stock_milli"] - ingredient["reserved_milli"])
        ingredient["available"] = format_milli(ingredient["available_milli"])
        ingredient["is_low_stock"] = bool(
            ingredient["low_stock_milli"]
            and ingredient["stock_milli"] <= ingredient["low_stock_milli"])
        ingredient["stock_value_cents"] = round_half_up_div(
            ingredient["stock_milli"] * ingredient["cost_per_unit_cents"],
            1000)
        return ingredient

    def get_ingredient(self, ingredient_id) -> dict:
        with self.store.lock:
            return self._ingredient_view(self.store.conn, ingredient_id)

    def list_ingredients(self, active_only=False, low_stock_only=False,
                         search="") -> list[dict]:
        search = validate_text(search, "search", max_length=200).lower()
        with self.store.lock:
            rows = _rows(self.store.conn.execute(
                "SELECT id FROM ingredients ORDER BY name").fetchall())
            result = [self._ingredient_view(self.store.conn, row["id"])
                      for row in rows]
        if active_only:
            result = [r for r in result if r["active"]]
        if low_stock_only:
            result = [r for r in result if r["is_low_stock"]]
        if search:
            result = [r for r in result
                       if search in r["name"].lower()
                       or search in r["supplier"].lower()]
        return result

    def update_ingredient(self, ingredient_id, **fields) -> dict:
        allowed = {"name", "supplier", "cost_per_unit_cents",
                   "low_stock", "expiry_date", "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Unknown ingredient fields: {', '.join(sorted(unknown))}")
        with self.store.transaction() as conn:
            self._get(conn, "ingredients", ingredient_id, "ingredient")
            values = {}
            if "name" in fields:
                values["name"] = validate_name(fields["name"])
            if "supplier" in fields:
                values["supplier"] = validate_text(
                    fields["supplier"], "supplier", max_length=200)
            if "cost_per_unit_cents" in fields:
                values["cost_per_unit_cents"] = validate_cents(
                    fields["cost_per_unit_cents"], "cost_per_unit_cents")
            if "low_stock" in fields:
                values["low_stock_milli"] = parse_milli(
                    fields["low_stock"], "low_stock")
            if "expiry_date" in fields:
                values["expiry_date"] = (
                    parse_date(fields["expiry_date"]).isoformat()
                    if fields["expiry_date"] else None)
            if "active" in fields:
                values["active"] = 1 if fields["active"] else 0
            if values:
                self._update(conn, "ingredients", ingredient_id, values)
            return self._ingredient_view(conn, ingredient_id)

    def _reserved_milli(self, conn, ingredient_id, exclude_production=None) -> int:
        """Ingredient quantity reserved by planned production orders."""
        rows = conn.execute(
            "SELECT po.batches, rl.qty_per_batch_milli, po.id "
            "FROM production_orders po "
            "JOIN recipe_lines rl ON rl.product_id = po.product_id "
            "WHERE rl.ingredient_id = ? AND po.status = 'planned'",
            (ingredient_id,)).fetchall()
        total = 0
        for row in rows:
            if exclude_production is not None and row["id"] == exclude_production:
                continue
            total += row["batches"] * row["qty_per_batch_milli"]
        return total

    def _apply_stock_delta(self, conn, ingredient_id, delta_milli, kind,
                           reason="", ref_type="", ref_id=None) -> dict:
        ingredient = self._get(conn, "ingredients", ingredient_id, "ingredient")
        new_balance = ingredient["stock_milli"] + delta_milli
        if new_balance < 0:
            raise ConflictError(
                f"Not enough {ingredient['name']} in stock: have "
                f"{format_milli(ingredient['stock_milli'])} "
                f"{ingredient['unit']}, need "
                f"{format_milli(-delta_milli)} {ingredient['unit']}.")
        self._update(conn, "ingredients", ingredient_id,
                     {"stock_milli": new_balance})
        movement_id = self._insert(conn, "stock_movements", {
            "ingredient_id": ingredient_id, "delta_milli": delta_milli,
            "balance_after_milli": new_balance, "kind": kind,
            "reason": reason, "ref_type": ref_type, "ref_id": ref_id,
        })
        return self._get(conn, "stock_movements", movement_id, "movement")

    def adjust_stock(self, ingredient_id, delta, kind="adjustment",
                     reason="") -> dict:
        """Add (positive) or remove (negative) stock, audited.

        ``delta`` is a decimal quantity in the ingredient's unit and
        may be negative; the resulting stock can never go below zero.
        """
        kind = validate_choice(kind, "kind", MOVEMENT_KINDS)
        reason = validate_text(reason, "reason", max_length=500)
        if isinstance(delta, str) and delta.strip().startswith("-"):
            delta_milli = -parse_milli(delta.strip()[1:], "delta")
        elif isinstance(delta, (int, float, Decimal)) \
                and not isinstance(delta, bool) and delta < 0:
            delta_milli = -parse_milli(-delta, "delta")
        else:
            delta_milli = parse_milli(delta, "delta")
        if delta_milli == 0:
            raise ValidationError("Stock adjustment delta must not be zero.")
        with self.store.transaction() as conn:
            if delta_milli < 0:
                # Never pull stock out from under planned production.
                ingredient = self._get(conn, "ingredients", ingredient_id,
                                       "ingredient")
                reserved = self._reserved_milli(conn, ingredient_id)
                if ingredient["stock_milli"] + delta_milli < reserved:
                    raise ConflictError(
                        f"Cannot reduce {ingredient['name']} below "
                        f"the {format_milli(reserved)} "
                        f"{ingredient['unit']} reserved by planned "
                        "production orders.")
            movement = self._apply_stock_delta(
                conn, ingredient_id, delta_milli, kind, reason)
            return {"movement": movement,
                    "ingredient": self._ingredient_view(conn, ingredient_id)}

    def receive_stock(self, ingredient_id, qty, reason="delivery",
                      expiry_date=None, cost_per_unit_cents=None) -> dict:
        """Receive a delivery: stock up, optionally new expiry/cost."""
        qty_milli = parse_milli(qty, "qty")
        if qty_milli == 0:
            raise ValidationError("Received quantity must be positive.")
        reason = validate_text(reason, "reason", max_length=500)
        with self.store.transaction() as conn:
            self._get(conn, "ingredients", ingredient_id, "ingredient")
            values = {}
            if expiry_date:
                values["expiry_date"] = parse_date(expiry_date).isoformat()
            if cost_per_unit_cents is not None:
                values["cost_per_unit_cents"] = validate_cents(
                    cost_per_unit_cents, "cost_per_unit_cents")
            if values:
                self._update(conn, "ingredients", ingredient_id, values)
            movement = self._apply_stock_delta(
                conn, ingredient_id, qty_milli, "receipt", reason)
            return {"movement": movement,
                    "ingredient": self._ingredient_view(conn, ingredient_id)}

    def list_stock_movements(self, ingredient_id=None, limit=200) -> list[dict]:
        validate_int(limit, "limit", minimum=1, maximum=10000)
        with self.store.lock:
            if ingredient_id is not None:
                self._get(self.store.conn, "ingredients", ingredient_id,
                          "ingredient")
                rows = self.store.conn.execute(
                    "SELECT m.*, i.name AS ingredient_name, i.unit "
                    "FROM stock_movements m "
                    "JOIN ingredients i ON i.id = m.ingredient_id "
                    "WHERE m.ingredient_id = ? ORDER BY m.id DESC LIMIT ?",
                    (ingredient_id, limit)).fetchall()
            else:
                rows = self.store.conn.execute(
                    "SELECT m.*, i.name AS ingredient_name, i.unit "
                    "FROM stock_movements m "
                    "JOIN ingredients i ON i.id = m.ingredient_id "
                    "ORDER BY m.id DESC LIMIT ?", (limit,)).fetchall()
        return _rows(rows)

    def expiry_alerts(self, within_days=7, on_date=None) -> list[dict]:
        """Ingredients expiring soon (FEFO order) and finished batches.

        Returns ingredient alerts first, earliest expiry first, each
        with ``days_left`` (negative when already expired).
        """
        validate_int(within_days, "within_days", minimum=0, maximum=3650)
        day = parse_date(on_date) if on_date else date.today()
        horizon = day + timedelta(days=within_days)
        alerts = []
        for ingredient in self.list_ingredients(active_only=True):
            if not ingredient["expiry_date"] or ingredient["stock_milli"] == 0:
                continue
            expiry = parse_date(ingredient["expiry_date"])
            if expiry <= horizon:
                alerts.append({
                    "kind": "ingredient",
                    "ingredient_id": ingredient["id"],
                    "name": ingredient["name"],
                    "unit": ingredient["unit"],
                    "stock_milli": ingredient["stock_milli"],
                    "stock": ingredient["stock"],
                    "expiry_date": ingredient["expiry_date"],
                    "days_left": (expiry - day).days,
                    "expired": expiry < day,
                    "value_at_risk_cents": ingredient["stock_value_cents"],
                })
        alerts.sort(key=lambda a: (a["expiry_date"], a["name"]))
        return alerts

    # ------------------------------------------------------------------
    # Products and recipes
    # ------------------------------------------------------------------
    def add_product(self, name, category="pastry", description="",
                    yield_qty=1, allergens="", shelf_life_hours=24,
                    sale_price_cents=0) -> dict:
        name = validate_name(name)
        category = validate_choice(category, "category", PRODUCT_CATEGORIES)
        description = validate_text(description, "description")
        validate_int(yield_qty, "yield_qty", minimum=1, maximum=MAX_QUANTITY)
        allergens = validate_text(allergens, "allergens", max_length=500)
        validate_int(shelf_life_hours, "shelf_life_hours",
                     minimum=1, maximum=24 * 365)
        validate_cents(sale_price_cents, "sale_price_cents")
        with self.store.transaction() as conn:
            product_id = self._insert(conn, "products", {
                "name": name, "category": category,
                "description": description, "yield_qty": yield_qty,
                "allergens": allergens,
                "shelf_life_hours": shelf_life_hours,
                "sale_price_cents": sale_price_cents,
            })
            return self._product_view(conn, product_id)

    def _recipe_rows(self, conn, product_id) -> list[dict]:
        return _rows(conn.execute(
            "SELECT rl.*, i.name AS ingredient_name, i.unit, "
            "i.cost_per_unit_cents, i.stock_milli, i.expiry_date "
            "FROM recipe_lines rl "
            "JOIN ingredients i ON i.id = rl.ingredient_id "
            "WHERE rl.product_id = ? ORDER BY i.name",
            (product_id,)).fetchall())

    def _product_costs(self, conn, product: dict) -> dict:
        lines = self._recipe_rows(conn, product["id"])
        batch_cost = batch_cost_cents(
            (line["qty_per_batch_milli"], line["cost_per_unit_cents"])
            for line in lines)
        unit_cost = unit_cost_cents(batch_cost, product["yield_qty"])
        net, vat, gross = vat_split(product["sale_price_cents"])
        return {
            "batch_cost_cents": batch_cost,
            "unit_cost_cents": unit_cost,
            "net_price_cents": net,
            "vat_in_price_cents": vat,
            "food_cost_percent_x100": food_cost_percent_x100(
                unit_cost, gross),
            "margin_cents": margin_cents(unit_cost, gross),
            "recipe_line_count": len(lines),
        }

    def _product_view(self, conn, product_id) -> dict:
        product = self._get(conn, "products", product_id, "product")
        product.update(self._product_costs(conn, product))
        product["finished_stock_qty"] = conn.execute(
            "SELECT COALESCE(SUM(qty_remaining), 0) FROM finished_batches "
            "WHERE product_id = ?", (product_id,)).fetchone()[0]
        return product

    def get_product(self, product_id) -> dict:
        with self.store.lock:
            return self._product_view(self.store.conn, product_id)

    def list_products(self, category=None, active_only=False,
                      search="") -> list[dict]:
        if category is not None:
            category = validate_choice(category, "category",
                                       PRODUCT_CATEGORIES)
        search = validate_text(search, "search", max_length=200).lower()
        with self.store.lock:
            rows = _rows(self.store.conn.execute(
                "SELECT id FROM products ORDER BY name").fetchall())
            result = [self._product_view(self.store.conn, row["id"])
                      for row in rows]
        if category:
            result = [r for r in result if r["category"] == category]
        if active_only:
            result = [r for r in result if r["active"]]
        if search:
            result = [r for r in result if search in r["name"].lower()]
        return result

    def update_product(self, product_id, **fields) -> dict:
        allowed = {"name", "category", "description", "yield_qty",
                   "allergens", "shelf_life_hours", "sale_price_cents",
                   "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Unknown product fields: {', '.join(sorted(unknown))}")
        with self.store.transaction() as conn:
            self._get(conn, "products", product_id, "product")
            values = {}
            if "name" in fields:
                values["name"] = validate_name(fields["name"])
            if "category" in fields:
                values["category"] = validate_choice(
                    fields["category"], "category", PRODUCT_CATEGORIES)
            if "description" in fields:
                values["description"] = validate_text(
                    fields["description"], "description")
            if "yield_qty" in fields:
                values["yield_qty"] = validate_int(
                    fields["yield_qty"], "yield_qty",
                    minimum=1, maximum=MAX_QUANTITY)
            if "allergens" in fields:
                values["allergens"] = validate_text(
                    fields["allergens"], "allergens", max_length=500)
            if "shelf_life_hours" in fields:
                values["shelf_life_hours"] = validate_int(
                    fields["shelf_life_hours"], "shelf_life_hours",
                    minimum=1, maximum=24 * 365)
            if "sale_price_cents" in fields:
                values["sale_price_cents"] = validate_cents(
                    fields["sale_price_cents"], "sale_price_cents")
            if "active" in fields:
                values["active"] = 1 if fields["active"] else 0
            if values:
                self._update(conn, "products", product_id, values)
            return self._product_view(conn, product_id)

    def _check_recipe_not_locked(self, conn, product_id) -> None:
        """Planned orders reserve against the current recipe.

        Editing the recipe while orders are planned would silently
        inflate or shrink those reservations beyond the stock that
        was checked at planning time, so the recipe is locked until
        the planned orders start or are cancelled.
        """
        planned = conn.execute(
            "SELECT COUNT(*) FROM production_orders "
            "WHERE product_id = ? AND status = 'planned'",
            (product_id,)).fetchone()[0]
        if planned:
            raise ConflictError(
                f"Recipe is locked: {planned} planned production "
                "order(s) reserve ingredients against it. Start or "
                "cancel them before editing the recipe.")

    def set_recipe_line(self, product_id, ingredient_id, qty_per_batch) -> dict:
        """Add or replace one bill-of-materials line (per batch)."""
        qty_milli = parse_milli(qty_per_batch, "qty_per_batch")
        if qty_milli == 0:
            raise ValidationError("Recipe quantity must be positive.")
        with self.store.transaction() as conn:
            self._get(conn, "products", product_id, "product")
            self._check_recipe_not_locked(conn, product_id)
            self._get(conn, "ingredients", ingredient_id, "ingredient")
            conn.execute(
                "INSERT INTO recipe_lines "
                "(product_id, ingredient_id, qty_per_batch_milli) "
                "VALUES (?, ?, ?) ON CONFLICT(product_id, ingredient_id) "
                "DO UPDATE SET qty_per_batch_milli = "
                "excluded.qty_per_batch_milli",
                (product_id, ingredient_id, qty_milli))
            return self._product_view(conn, product_id)

    def remove_recipe_line(self, product_id, ingredient_id) -> dict:
        with self.store.transaction() as conn:
            self._get(conn, "products", product_id, "product")
            self._check_recipe_not_locked(conn, product_id)
            cursor = conn.execute(
                "DELETE FROM recipe_lines WHERE product_id = ? "
                "AND ingredient_id = ?", (product_id, ingredient_id))
            if cursor.rowcount == 0:
                raise NotFoundError(
                    f"Product {product_id} has no recipe line for "
                    f"ingredient {ingredient_id}.")
            return self._product_view(conn, product_id)

    def list_recipe(self, product_id) -> list[dict]:
        with self.store.lock:
            self._get(self.store.conn, "products", product_id, "product")
            lines = self._recipe_rows(self.store.conn, product_id)
        for line in lines:
            line["qty_per_batch"] = format_milli(line["qty_per_batch_milli"])
            line["line_cost_cents"] = round_half_up_div(
                line["qty_per_batch_milli"] * line["cost_per_unit_cents"],
                1000)
        return lines

    def update_ingredient_cost(self, ingredient_id,
                               cost_per_unit_cents) -> dict:
        """Change an ingredient cost; report repricing impact.

        Returns every product using the ingredient with its old/new
        unit cost, food-cost percent and the suggested shelf price at
        the target food-cost percent. Prices are not changed here;
        see :meth:`reprice_products`.
        """
        validate_cents(cost_per_unit_cents, "cost_per_unit_cents")
        target = self.target_food_cost_percent()
        with self.store.transaction() as conn:
            ingredient = self._get(conn, "ingredients", ingredient_id,
                                   "ingredient")
            affected_ids = [row[0] for row in conn.execute(
                "SELECT DISTINCT product_id FROM recipe_lines "
                "WHERE ingredient_id = ?", (ingredient_id,)).fetchall()]
            before = {pid: self._product_view(conn, pid)
                      for pid in affected_ids}
            self._update(conn, "ingredients", ingredient_id,
                         {"cost_per_unit_cents": cost_per_unit_cents})
            affected = []
            for pid in affected_ids:
                after = self._product_view(conn, pid)
                affected.append({
                    "product_id": pid,
                    "product_name": after["name"],
                    "old_unit_cost_cents": before[pid]["unit_cost_cents"],
                    "new_unit_cost_cents": after["unit_cost_cents"],
                    "old_food_cost_percent_x100":
                        before[pid]["food_cost_percent_x100"],
                    "new_food_cost_percent_x100":
                        after["food_cost_percent_x100"],
                    "current_sale_price_cents": after["sale_price_cents"],
                    "suggested_sale_price_cents":
                        suggested_gross_price_cents(
                            after["unit_cost_cents"], target),
                })
            return {
                "ingredient": self._ingredient_view(conn, ingredient_id),
                "old_cost_per_unit_cents": ingredient["cost_per_unit_cents"],
                "new_cost_per_unit_cents": cost_per_unit_cents,
                "target_food_cost_percent": target,
                "affected_products": affected,
            }

    def reprice_products(self, target_food_cost_percent=None,
                         apply=False, product_ids=None) -> list[dict]:
        """Suggest (or apply) shelf prices hitting a food-cost target."""
        target = (self.target_food_cost_percent()
                  if target_food_cost_percent is None
                  else validate_int(target_food_cost_percent,
                                    "target_food_cost_percent",
                                    minimum=1, maximum=100))
        with self.store.transaction() as conn:
            if product_ids is None:
                ids = [row[0] for row in conn.execute(
                    "SELECT id FROM products WHERE active = 1 "
                    "ORDER BY name").fetchall()]
            else:
                ids = list(product_ids)
            result = []
            for pid in ids:
                product = self._product_view(conn, pid)
                suggested = suggested_gross_price_cents(
                    product["unit_cost_cents"], target)
                entry = {
                    "product_id": pid,
                    "product_name": product["name"],
                    "unit_cost_cents": product["unit_cost_cents"],
                    "current_sale_price_cents": product["sale_price_cents"],
                    "suggested_sale_price_cents": suggested,
                    "food_cost_percent_x100":
                        product["food_cost_percent_x100"],
                    "applied": False,
                }
                if apply and suggested != product["sale_price_cents"] \
                        and product["unit_cost_cents"] > 0:
                    self._update(conn, "products", pid,
                                 {"sale_price_cents": suggested})
                    entry["applied"] = True
                result.append(entry)
            return result

    # ------------------------------------------------------------------
    # Stations
    # ------------------------------------------------------------------
    def add_station(self, name, kind="oven", capacity_qty=0, notes="") -> dict:
        name = validate_name(name)
        kind = validate_choice(kind, "kind", STATION_KINDS)
        validate_int(capacity_qty, "capacity_qty",
                     minimum=0, maximum=MAX_QUANTITY)
        notes = validate_text(notes, "notes", max_length=500)
        with self.store.transaction() as conn:
            station_id = self._insert(conn, "stations", {
                "name": name, "kind": kind,
                "capacity_qty": capacity_qty, "notes": notes,
            })
            return self._get(conn, "stations", station_id, "station")

    def list_stations(self, active_only=False) -> list[dict]:
        with self.store.lock:
            rows = _rows(self.store.conn.execute(
                "SELECT * FROM stations ORDER BY name").fetchall())
        if active_only:
            rows = [r for r in rows if r["active"]]
        return rows

    def update_station(self, station_id, **fields) -> dict:
        allowed = {"name", "kind", "capacity_qty", "notes", "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Unknown station fields: {', '.join(sorted(unknown))}")
        with self.store.transaction() as conn:
            self._get(conn, "stations", station_id, "station")
            values = {}
            if "name" in fields:
                values["name"] = validate_name(fields["name"])
            if "kind" in fields:
                values["kind"] = validate_choice(
                    fields["kind"], "kind", STATION_KINDS)
            if "capacity_qty" in fields:
                values["capacity_qty"] = validate_int(
                    fields["capacity_qty"], "capacity_qty",
                    minimum=0, maximum=MAX_QUANTITY)
                if values["capacity_qty"]:
                    booked = peak_load(_rows(conn.execute(
                        "SELECT start_at, end_at, qty_planned "
                        "FROM production_orders WHERE station_id = ? "
                        "AND status IN ('planned', 'in_production')",
                        (station_id,)).fetchall()))
                    if values["capacity_qty"] < booked:
                        raise ConflictError(
                            f"Station capacity cannot shrink to "
                            f"{values['capacity_qty']}: {booked} units "
                            "are already booked at peak load.")
            if "notes" in fields:
                values["notes"] = validate_text(
                    fields["notes"], "notes", max_length=500)
            if "active" in fields:
                values["active"] = 1 if fields["active"] else 0
            if values:
                self._update(conn, "stations", station_id, values)
            return self._get(conn, "stations", station_id, "station")

    def _station_load(self, conn, station_id, start, end,
                      exclude_production=None) -> int:
        """Peak instantaneous planned/in-production quantity in a window."""
        rows = _rows(conn.execute(
            "SELECT id, qty_planned, start_at, end_at "
            "FROM production_orders WHERE station_id = ? "
            "AND status IN ('planned', 'in_production')",
            (station_id,)).fetchall())
        if exclude_production is not None:
            rows = [r for r in rows if r["id"] != exclude_production]
        return peak_load(rows, start, end)

    def station_availability(self, station_id, start_at, end_at) -> dict:
        start = format_datetime(parse_datetime(start_at))
        end = format_datetime(parse_datetime(end_at))
        if end <= start:
            raise ValidationError("Window must end after it starts.")
        with self.store.lock:
            station = self._get(self.store.conn, "stations", station_id,
                                "station")
            booked = self._station_load(self.store.conn, station_id,
                                        start, end)
        return {
            "station_id": station_id,
            "station_name": station["name"],
            "capacity_qty": station["capacity_qty"],
            "booked_qty": booked,
            "free_qty": max(0, station["capacity_qty"] - booked),
            "start_at": start, "end_at": end,
        }

    # ------------------------------------------------------------------
    # Production planning
    # ------------------------------------------------------------------
    def production_requirements(self, product_id, batches) -> list[dict]:
        """Scaled ingredient requirements for ``batches`` batches."""
        validate_int(batches, "batches", minimum=1, maximum=MAX_QUANTITY)
        with self.store.lock:
            self._get(self.store.conn, "products", product_id, "product")
            lines = self._recipe_rows(self.store.conn, product_id)
            result = []
            for line in lines:
                required = scaled_requirement_milli(
                    line["qty_per_batch_milli"], batches)
                reserved = self._reserved_milli(
                    self.store.conn, line["ingredient_id"])
                available = line["stock_milli"] - reserved
                result.append({
                    "ingredient_id": line["ingredient_id"],
                    "ingredient_name": line["ingredient_name"],
                    "unit": line["unit"],
                    "qty_per_batch_milli": line["qty_per_batch_milli"],
                    "required_milli": required,
                    "required": format_milli(required),
                    "stock_milli": line["stock_milli"],
                    "reserved_milli": reserved,
                    "available_milli": available,
                    "shortfall_milli": max(0, required - available),
                    "shortfall": format_milli(max(0, required - available)),
                    "cost_cents": round_half_up_div(
                        required * line["cost_per_unit_cents"], 1000),
                })
            return result

    def _check_station_capacity(self, conn, station, qty_planned,
                                start, end, exclude_production=None):
        if station is None or station["capacity_qty"] == 0:
            return
        booked = self._station_load(conn, station["id"], start, end,
                                    exclude_production)
        if booked + qty_planned > station["capacity_qty"]:
            raise ConflictError(
                f"Station {station['name']} capacity exceeded for "
                f"{start}..{end}: capacity {station['capacity_qty']}, "
                f"already booked {booked}, this order needs "
                f"{qty_planned}.")

    def create_production_order(self, product_id, batches, start_at, end_at,
                                station_id=None, notes="",
                                allow_shortage=False) -> dict:
        """Plan production. Reserves ingredients and station capacity.

        By default planning fails when ingredient availability (stock
        minus other planned reservations) cannot cover the scaled
        recipe; ``allow_shortage=True`` plans anyway (the shopping
        list then shows the gap) but starting production still
        refuses to over-consume.
        """
        validate_int(batches, "batches", minimum=1, maximum=MAX_QUANTITY)
        start = format_datetime(parse_datetime(start_at))
        end = format_datetime(parse_datetime(end_at))
        if end <= start:
            raise ValidationError("Production must end after it starts.")
        notes = validate_text(notes, "notes", max_length=500)
        with self.store.transaction() as conn:
            product = self._get(conn, "products", product_id, "product")
            if not product["active"]:
                raise ConflictError(
                    f"Product {product['name']} is inactive.")
            station = None
            if station_id is not None:
                station = self._get(conn, "stations", station_id, "station")
                if not station["active"]:
                    raise ConflictError(
                        f"Station {station['name']} is inactive.")
            qty_planned = batches * product["yield_qty"]
            if qty_planned > MAX_QUANTITY:
                raise ValidationError("Planned quantity is unreasonably large.")
            self._check_station_capacity(conn, station, qty_planned,
                                         start, end)
            if not allow_shortage:
                for line in self._recipe_rows(conn, product_id):
                    required = scaled_requirement_milli(
                        line["qty_per_batch_milli"], batches)
                    available = line["stock_milli"] - self._reserved_milli(
                        conn, line["ingredient_id"])
                    if required > available:
                        raise ConflictError(
                            f"Not enough {line['ingredient_name']} "
                            f"available: need {format_milli(required)} "
                            f"{line['unit']}, available "
                            f"{format_milli(max(0, available))} "
                            f"{line['unit']} (stock "
                            f"{format_milli(line['stock_milli'])}, reserved "
                            f"by other planned orders "
                            f"{format_milli(line['stock_milli'] - available)}).")
            production_id = self._insert(conn, "production_orders", {
                "product_id": product_id, "batches": batches,
                "qty_planned": qty_planned, "station_id": station_id,
                "start_at": start, "end_at": end, "status": "planned",
                "notes": notes,
            })
            return self._production_view(conn, production_id)

    def _production_view(self, conn, production_id) -> dict:
        order = self._get(conn, "production_orders", production_id,
                          "production order")
        product = self._get(conn, "products", order["product_id"], "product")
        order["product_name"] = product["name"]
        order["station_name"] = None
        if order["station_id"]:
            station = conn.execute(
                "SELECT name FROM stations WHERE id = ?",
                (order["station_id"],)).fetchone()
            order["station_name"] = station[0] if station else None
        wasted = conn.execute(
            "SELECT COALESCE(SUM(qty), 0) FROM waste_records "
            "WHERE production_id = ?", (production_id,)).fetchone()[0]
        order["wasted_qty"] = wasted
        produced = order["produced_qty"] or 0
        order["waste_percent_x100"] = waste_percent_x100(wasted, produced)
        order["ingredient_cost_cents"] = batch_cost_cents(
            (line["qty_per_batch_milli"] * order["batches"],
             line["cost_per_unit_cents"])
            for line in self._recipe_rows(conn, order["product_id"]))
        return order

    def get_production_order(self, production_id) -> dict:
        with self.store.lock:
            return self._production_view(self.store.conn, production_id)

    def list_production_orders(self, status=None, product_id=None,
                               date_from=None, date_to=None) -> list[dict]:
        if status is not None:
            status = validate_choice(status, "status",
                                     tuple(PRODUCTION_TRANSITIONS))
        with self.store.lock:
            rows = _rows(self.store.conn.execute(
                "SELECT id FROM production_orders ORDER BY start_at, id"
            ).fetchall())
            result = [self._production_view(self.store.conn, row["id"])
                      for row in rows]
        if status:
            result = [r for r in result if r["status"] == status]
        if product_id is not None:
            result = [r for r in result if r["product_id"] == product_id]
        if date_from:
            start = format_datetime(parse_datetime(date_from))
            result = [r for r in result if r["end_at"] > start]
        if date_to:
            end = format_datetime(parse_datetime(date_to))
            result = [r for r in result if r["start_at"] < end]
        return result

    def start_production(self, production_id,
                         allow_expired_ingredients=False) -> dict:
        """planned -> in_production: consume the recipe ingredients.

        An ingredient whose expiry date has passed today (starting
        production consumes it now) blocks the start unless
        ``allow_expired_ingredients`` is explicitly set.
        """
        with self.store.transaction() as conn:
            order = self._get(conn, "production_orders", production_id,
                              "production order")
            if order["status"] != "planned":
                raise ConflictError(
                    f"Production order {production_id} is "
                    f"{order['status']}; only a planned order can start.")
            lines = self._recipe_rows(conn, order["product_id"])
            if not allow_expired_ingredients:
                bake_day = date.today()
                for line in lines:
                    if line["expiry_date"] and parse_date(
                            line["expiry_date"]) < bake_day:
                        raise ConflictError(
                            f"{line['ingredient_name']} expired on "
                            f"{line['expiry_date']}; production cannot "
                            "start with expired ingredients (pass "
                            "allow_expired_ingredients to override).")
            # Check everything before consuming anything.
            for line in lines:
                required = scaled_requirement_milli(
                    line["qty_per_batch_milli"], order["batches"])
                if required > line["stock_milli"]:
                    raise ConflictError(
                        f"Not enough {line['ingredient_name']} in stock "
                        f"to start production: need "
                        f"{format_milli(required)} {line['unit']}, have "
                        f"{format_milli(line['stock_milli'])} "
                        f"{line['unit']}.")
            for line in lines:
                required = scaled_requirement_milli(
                    line["qty_per_batch_milli"], order["batches"])
                if required:
                    self._apply_stock_delta(
                        conn, line["ingredient_id"], -required,
                        "production",
                        f"production order {production_id}",
                        "production_order", production_id)
            self._update(conn, "production_orders", production_id,
                         {"status": "in_production"})
            return self._production_view(conn, production_id)

    def complete_production(self, production_id, produced_qty=None,
                            completed_at=None) -> dict:
        """in_production -> done: finished goods enter FEFO stock."""
        if produced_qty is not None:
            validate_int(produced_qty, "produced_qty",
                         minimum=0, maximum=MAX_QUANTITY)
        completed = (parse_datetime(completed_at) if completed_at
                     else parse_datetime(now_local_iso()))
        with self.store.transaction() as conn:
            order = self._get(conn, "production_orders", production_id,
                              "production order")
            if order["status"] != "in_production":
                raise ConflictError(
                    f"Production order {production_id} is "
                    f"{order['status']}; only an in-production order "
                    "can be completed.")
            product = self._get(conn, "products", order["product_id"],
                                "product")
            qty = order["qty_planned"] if produced_qty is None \
                else produced_qty
            if qty > 2 * order["qty_planned"]:
                raise ValidationError(
                    f"Produced quantity {qty} exceeds twice the "
                    f"planned quantity {order['qty_planned']}; check "
                    "for a data-entry error.")
            expires = add_hours(completed, product["shelf_life_hours"])
            finished_batch_id = None
            if qty > 0:
                finished_batch_id = self._insert(conn, "finished_batches", {
                    "production_id": production_id,
                    "product_id": order["product_id"],
                    "qty_remaining": qty,
                    "produced_at": format_datetime(completed),
                    "expires_at": format_datetime(expires),
                })
            self._update(conn, "production_orders", production_id, {
                "status": "done", "produced_qty": qty,
                "completed_at": format_datetime(completed),
            })
            view = self._production_view(conn, production_id)
            view["finished_batch_id"] = finished_batch_id
            view["expires_at"] = format_datetime(expires) if qty else None
            return view

    def cancel_production(self, production_id) -> dict:
        """Cancel a planned/in-production order.

        Cancelling a planned order releases its ingredient reservation
        and station capacity. Cancelling in production does not return
        consumed ingredients (they are already in the dough).
        """
        with self.store.transaction() as conn:
            order = self._get(conn, "production_orders", production_id,
                              "production order")
            if "cancelled" not in PRODUCTION_TRANSITIONS[order["status"]]:
                raise ConflictError(
                    f"Production order {production_id} is "
                    f"{order['status']} and cannot be cancelled.")
            self._update(conn, "production_orders", production_id,
                         {"status": "cancelled"})
            return self._production_view(conn, production_id)

    def transition_production(self, production_id, new_status,
                              produced_qty=None,
                              allow_expired_ingredients=False) -> dict:
        new_status = validate_choice(new_status, "status",
                                     tuple(PRODUCTION_TRANSITIONS))
        if new_status == "in_production":
            return self.start_production(
                production_id,
                allow_expired_ingredients=allow_expired_ingredients)
        if new_status == "done":
            return self.complete_production(production_id, produced_qty)
        if new_status == "cancelled":
            return self.cancel_production(production_id)
        raise ConflictError(
            f"Production orders cannot move back to {new_status}.")

    # ------------------------------------------------------------------
    # Finished goods and waste
    # ------------------------------------------------------------------
    def finished_stock(self, product_id=None) -> list[dict]:
        """Finished batches with stock left, FEFO order (expiry first)."""
        with self.store.lock:
            if product_id is not None:
                self._get(self.store.conn, "products", product_id, "product")
                rows = self.store.conn.execute(
                    "SELECT f.*, p.name AS product_name "
                    "FROM finished_batches f "
                    "JOIN products p ON p.id = f.product_id "
                    "WHERE f.product_id = ? AND f.qty_remaining > 0 "
                    "ORDER BY f.expires_at, f.id", (product_id,)).fetchall()
            else:
                rows = self.store.conn.execute(
                    "SELECT f.*, p.name AS product_name "
                    "FROM finished_batches f "
                    "JOIN products p ON p.id = f.product_id "
                    "WHERE f.qty_remaining > 0 "
                    "ORDER BY f.expires_at, f.id").fetchall()
        return _rows(rows)

    def finished_qty(self, product_id) -> int:
        with self.store.lock:
            self._get(self.store.conn, "products", product_id, "product")
            return self.store.conn.execute(
                "SELECT COALESCE(SUM(qty_remaining), 0) "
                "FROM finished_batches WHERE product_id = ?",
                (product_id,)).fetchone()[0]

    def _sellable_batches(self, conn, product_id, as_of=None,
                          allow_expired=False):
        """Finished batches FEFO, expired ones excluded for sales.

        A batch is sellable when its expiry datetime falls after
        the start of the effective date (the expiry day itself is
        still sellable). The effective date is the earlier of the
        document date and today: a backdated document is judged at
        its own date, and a future-dated document does not
        spuriously expire stock that is fresh now. Waste recording
        passes no ``as_of`` and may take expired batches.
        """
        rows = conn.execute(
            "SELECT id, qty_remaining, expires_at FROM finished_batches "
            "WHERE product_id = ? AND qty_remaining > 0 "
            "ORDER BY expires_at, id", (product_id,)).fetchall()
        if as_of is None or allow_expired:
            return rows, 0
        cutoff = f"{min(as_of, today_iso())}T00:00:00"
        sellable = [r for r in rows if r["expires_at"] > cutoff]
        expired_qty = sum(r["qty_remaining"] for r in rows
                          if r["expires_at"] <= cutoff)
        return sellable, expired_qty

    def _allocate_finished(self, conn, product_id, qty, as_of=None,
                           allow_expired=False) -> list[tuple[int, int]]:
        """Take ``qty`` finished units FEFO; return [(batch_id, qty)].

        Raises ConflictError without changing anything when finished
        (sellable) stock is insufficient.
        """
        batches, expired_qty = self._sellable_batches(
            conn, product_id, as_of, allow_expired)
        available = sum(row["qty_remaining"] for row in batches)
        if qty > available:
            product = self._get(conn, "products", product_id, "product")
            note = (f" ({expired_qty} expired units excluded)"
                    if expired_qty else "")
            raise ConflictError(
                f"Not enough finished {product['name']} in stock: "
                f"need {qty}, have {available}{note}. "
                "Produce more first.")
        allocations = []
        remaining = qty
        for row in batches:
            if remaining == 0:
                break
            take = min(remaining, row["qty_remaining"])
            self._update(conn, "finished_batches", row["id"],
                         {"qty_remaining": row["qty_remaining"] - take})
            allocations.append((row["id"], take))
            remaining -= take
        return allocations

    def record_waste(self, product_id, qty, kind="unsold",
                     production_id=None, recorded_on=None,
                     notes="") -> dict:
        """Record wasted finished goods, removing them FEFO from stock.

        When ``production_id`` is given the waste is attributed to
        that production order (for waste-% reporting); stock is still
        taken FEFO across batches of the product.
        """
        validate_int(qty, "qty", minimum=1, maximum=MAX_QUANTITY)
        kind = validate_choice(kind, "kind", WASTE_KINDS)
        day = parse_date(recorded_on).isoformat() if recorded_on \
            else today_iso()
        notes = validate_text(notes, "notes", max_length=500)
        with self.store.transaction() as conn:
            product = self._product_view(conn, product_id)
            if production_id is not None:
                order = self._get(conn, "production_orders", production_id,
                                  "production order")
                if order["product_id"] != product_id:
                    raise ValidationError(
                        "Production order is for a different product.")
                if order["status"] != "done":
                    raise ConflictError(
                        "Waste can only be attributed to a completed "
                        "production order.")
                already = conn.execute(
                    "SELECT COALESCE(SUM(qty), 0) FROM waste_records "
                    "WHERE production_id = ?",
                    (production_id,)).fetchone()[0]
                if already + qty > (order["produced_qty"] or 0):
                    raise ConflictError(
                        f"Waste attributed to production order "
                        f"{production_id} would exceed its produced "
                        f"quantity {order['produced_qty']}.")
            allocations = self._allocate_finished(conn, product_id, qty)
            cost = product["unit_cost_cents"] * qty
            waste_id = self._insert(conn, "waste_records", {
                "product_id": product_id,
                "production_id": production_id,
                "finished_batch_id": allocations[0][0],
                "qty": qty, "kind": kind, "cost_cents": cost,
                "recorded_on": day, "notes": notes,
            })
            record = self._get(conn, "waste_records", waste_id, "waste record")
            record["product_name"] = product["name"]
            record["allocations"] = [
                {"finished_batch_id": batch_id, "qty": taken}
                for batch_id, taken in allocations]
            return record

    def list_waste(self, date_from=None, date_to=None,
                   product_id=None) -> list[dict]:
        with self.store.lock:
            rows = _rows(self.store.conn.execute(
                "SELECT w.*, p.name AS product_name FROM waste_records w "
                "JOIN products p ON p.id = w.product_id "
                "ORDER BY w.recorded_on, w.id").fetchall())
        if product_id is not None:
            rows = [r for r in rows if r["product_id"] == product_id]
        if date_from:
            start = parse_date(date_from).isoformat()
            rows = [r for r in rows if r["recorded_on"] >= start]
        if date_to:
            end = parse_date(date_to).isoformat()
            rows = [r for r in rows if r["recorded_on"] <= end]
        return rows

    def expire_finished_goods(self, on_datetime=None) -> dict:
        """Write off every finished batch past its expiry as waste."""
        moment = (format_datetime(parse_datetime(on_datetime))
                  if on_datetime else now_local_iso())
        day = moment[:10]
        with self.store.transaction() as conn:
            batches = conn.execute(
                "SELECT f.*, p.name AS product_name FROM finished_batches f "
                "JOIN products p ON p.id = f.product_id "
                "WHERE f.qty_remaining > 0 AND f.expires_at <= ? "
                "ORDER BY f.expires_at, f.id", (moment,)).fetchall()
            written_off = []
            total_qty = 0
            total_cost = 0
            for batch in batches:
                product = self._product_view(conn, batch["product_id"])
                cost = product["unit_cost_cents"] * batch["qty_remaining"]
                # Attribute to the production order only while its
                # cumulative waste stays within what it produced.
                attribution = batch["production_id"]
                if attribution is not None:
                    order = self._get(conn, "production_orders",
                                      attribution, "production order")
                    already = conn.execute(
                        "SELECT COALESCE(SUM(qty), 0) FROM waste_records "
                        "WHERE production_id = ?",
                        (attribution,)).fetchone()[0]
                    if already + batch["qty_remaining"] > (
                            order["produced_qty"] or 0):
                        attribution = None
                waste_id = self._insert(conn, "waste_records", {
                    "product_id": batch["product_id"],
                    "production_id": attribution,
                    "finished_batch_id": batch["id"],
                    "qty": batch["qty_remaining"], "kind": "expired",
                    "cost_cents": cost, "recorded_on": day,
                    "notes": "expired finished goods write-off",
                })
                self._update(conn, "finished_batches", batch["id"],
                             {"qty_remaining": 0})
                written_off.append({
                    "waste_id": waste_id,
                    "finished_batch_id": batch["id"],
                    "product_id": batch["product_id"],
                    "product_name": batch["product_name"],
                    "qty": batch["qty_remaining"],
                    "expires_at": batch["expires_at"],
                    "cost_cents": cost,
                })
                total_qty += batch["qty_remaining"]
                total_cost += cost
            return {"as_of": moment, "batches": written_off,
                    "total_qty": total_qty, "total_cost_cents": total_cost}

    # ------------------------------------------------------------------
    # Customers
    # ------------------------------------------------------------------
    def add_customer(self, name, kind="retail", tier="", phone="",
                     email="", address="", discount_percent=None,
                     credit_limit_cents=0, notes="") -> dict:
        name = validate_name(name)
        kind = validate_choice(kind, "kind", CUSTOMER_KINDS)
        tier = validate_text(tier, "tier", max_length=60)
        if tier and tier not in WHOLESALE_TIERS:
            raise ValidationError(
                f"tier must be one of {', '.join(WHOLESALE_TIERS)}, "
                f"got {tier!r}.")
        if kind == "retail" and tier:
            raise ValidationError("Retail customers do not have a tier.")
        if discount_percent is None:
            discount_percent = WHOLESALE_TIERS.get(tier, 0)
        validate_int(discount_percent, "discount_percent",
                     minimum=0, maximum=90)
        phone = validate_phone(phone)
        email = validate_email(email)
        address = validate_text(address, "address", max_length=500)
        validate_cents(credit_limit_cents, "credit_limit_cents")
        notes = validate_text(notes, "notes")
        with self.store.transaction() as conn:
            self._check_unique_contact(conn, "customers", phone, email)
            customer_id = self._insert(conn, "customers", {
                "name": name, "kind": kind, "tier": tier, "phone": phone,
                "email": email, "address": address,
                "discount_percent": discount_percent,
                "credit_limit_cents": credit_limit_cents, "notes": notes,
            })
            return self._get(conn, "customers", customer_id, "customer")

    def get_customer(self, customer_id) -> dict:
        with self.store.lock:
            return self._get(self.store.conn, "customers", customer_id,
                             "customer")

    def list_customers(self, kind=None, search="",
                       active_only=False) -> list[dict]:
        if kind is not None:
            kind = validate_choice(kind, "kind", CUSTOMER_KINDS)
        search = validate_text(search, "search", max_length=200).lower()
        with self.store.lock:
            rows = _rows(self.store.conn.execute(
                "SELECT * FROM customers ORDER BY name").fetchall())
        if kind:
            rows = [r for r in rows if r["kind"] == kind]
        if active_only:
            rows = [r for r in rows if r["active"]]
        if search:
            rows = [r for r in rows
                    if search in r["name"].lower()
                    or search in r["phone"].lower()
                    or search in r["email"].lower()]
        return rows

    def update_customer(self, customer_id, **fields) -> dict:
        allowed = {"name", "kind", "tier", "phone", "email", "address",
                   "discount_percent", "credit_limit_cents", "notes",
                   "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Unknown customer fields: {', '.join(sorted(unknown))}")
        with self.store.transaction() as conn:
            current = self._get(conn, "customers", customer_id, "customer")
            values = {}
            if "name" in fields:
                values["name"] = validate_name(fields["name"])
            if "kind" in fields:
                values["kind"] = validate_choice(
                    fields["kind"], "kind", CUSTOMER_KINDS)
            if "tier" in fields:
                tier = validate_text(fields["tier"], "tier", max_length=60)
                if tier and tier not in WHOLESALE_TIERS:
                    raise ValidationError(
                        f"tier must be one of {', '.join(WHOLESALE_TIERS)}.")
                values["tier"] = tier
                if "discount_percent" not in fields:
                    # Setting a tier sets its discount; clearing the
                    # tier clears the discount it granted.
                    values["discount_percent"] = WHOLESALE_TIERS.get(
                        tier, 0)
            if values.get("kind") == "retail":
                # Switching to retail drops any wholesale tier and,
                # unless a discount is explicitly given, its discount.
                if "tier" not in fields:
                    values["tier"] = ""
                if "discount_percent" not in fields:
                    values["discount_percent"] = 0
            if "phone" in fields:
                values["phone"] = validate_phone(fields["phone"])
            if "email" in fields:
                values["email"] = validate_email(fields["email"])
            if "address" in fields:
                values["address"] = validate_text(
                    fields["address"], "address", max_length=500)
            if "discount_percent" in fields:
                values["discount_percent"] = validate_int(
                    fields["discount_percent"], "discount_percent",
                    minimum=0, maximum=90)
            if "credit_limit_cents" in fields:
                values["credit_limit_cents"] = validate_cents(
                    fields["credit_limit_cents"], "credit_limit_cents")
            if "notes" in fields:
                values["notes"] = validate_text(fields["notes"], "notes")
            if "active" in fields:
                values["active"] = 1 if fields["active"] else 0
            merged = {**current, **values}
            if merged["kind"] == "retail" and merged["tier"]:
                raise ValidationError(
                    "Retail customers do not have a tier.")
            self._check_unique_contact(
                conn, "customers", merged["phone"], merged["email"],
                exclude_id=customer_id)
            if values:
                self._update(conn, "customers", customer_id, values)
            return self._get(conn, "customers", customer_id, "customer")

    # ------------------------------------------------------------------
    # Payments (shared by cake orders, sales and invoices)
    # ------------------------------------------------------------------
    def _paid_cents(self, conn, *, cake_order_id=None, sale_id=None,
                    invoice_id=None) -> int:
        """Net paid: deposits/payments/fees minus refunds."""
        if cake_order_id is not None:
            column, value = "cake_order_id", cake_order_id
        elif sale_id is not None:
            column, value = "sale_id", sale_id
        elif invoice_id is not None:
            column, value = "invoice_id", invoice_id
        else:
            raise ValidationError("A payment target is required.")
        row = conn.execute(
            f"SELECT COALESCE(SUM(CASE WHEN kind = 'refund' "
            f"THEN -amount_cents ELSE amount_cents END), 0) "
            f"FROM payments WHERE {column} = ?", (value,)).fetchone()
        return row[0]

    def _record_payment_row(self, conn, *, amount_cents, kind, method,
                            paid_on, notes, customer_id=None,
                            cake_order_id=None, sale_id=None,
                            invoice_id=None) -> int:
        return self._insert(conn, "payments", {
            "customer_id": customer_id, "cake_order_id": cake_order_id,
            "sale_id": sale_id, "invoice_id": invoice_id, "kind": kind,
            "amount_cents": amount_cents, "method": method,
            "paid_on": paid_on, "notes": notes,
        })

    def _validate_payment_inputs(self, amount_cents, kind, method,
                                 paid_on, notes):
        validate_cents(amount_cents, "amount_cents", allow_zero=False)
        kind = validate_choice(kind, "kind", PAYMENT_KINDS)
        method = validate_choice(method, "method", PAYMENT_METHODS)
        day = parse_date(paid_on).isoformat() if paid_on else today_iso()
        notes = validate_text(notes, "notes", max_length=500)
        return kind, method, day, notes

    def list_payments(self, customer_id=None, cake_order_id=None,
                      sale_id=None, invoice_id=None) -> list[dict]:
        with self.store.lock:
            rows = _rows(self.store.conn.execute(
                "SELECT * FROM payments ORDER BY paid_on, id").fetchall())
        if customer_id is not None:
            rows = [r for r in rows if r["customer_id"] == customer_id]
        if cake_order_id is not None:
            rows = [r for r in rows if r["cake_order_id"] == cake_order_id]
        if sale_id is not None:
            rows = [r for r in rows if r["sale_id"] == sale_id]
        if invoice_id is not None:
            rows = [r for r in rows if r["invoice_id"] == invoice_id]
        return rows

    # ------------------------------------------------------------------
    # Custom cake orders
    # ------------------------------------------------------------------
    def create_cake_order(self, customer_id, pickup_at, product_id=None,
                          title="", flavor="", size="medium",
                          inscription="", qty=1, unit_price_cents=None,
                          discount_percent=None, extras_cents=0,
                          deposit_percent=None, fulfillment="pickup",
                          delivery_address="", notes="") -> dict:
        pickup = format_datetime(parse_datetime(pickup_at))
        title = validate_text(title, "title", max_length=300)
        flavor = validate_text(flavor, "flavor", max_length=200)
        size = validate_choice(size, "size", CAKE_SIZES)
        inscription = validate_text(inscription, "inscription",
                                    max_length=300)
        validate_int(qty, "qty", minimum=1, maximum=MAX_QUANTITY)
        validate_cents(extras_cents, "extras_cents")
        fulfillment = validate_choice(fulfillment, "fulfillment",
                                      FULFILLMENT_KINDS)
        delivery_address = validate_text(delivery_address,
                                         "delivery_address", max_length=500)
        if fulfillment == "delivery" and not delivery_address:
            raise ValidationError(
                "Delivery orders need a delivery address.")
        notes = validate_text(notes, "notes")
        if deposit_percent is None:
            deposit_percent = self.default_deposit_percent()
        validate_int(deposit_percent, "deposit_percent",
                     minimum=0, maximum=100)
        with self.store.transaction() as conn:
            customer = self._get(conn, "customers", customer_id, "customer")
            if not customer["active"]:
                raise ConflictError(f"Customer {customer['name']} is inactive.")
            product = None
            if product_id is not None:
                product = self._get(conn, "products", product_id, "product")
            if unit_price_cents is None:
                if product is None:
                    raise ValidationError(
                        "unit_price_cents is required when no product "
                        "is given.")
                unit_price_cents = product["sale_price_cents"]
            validate_cents(unit_price_cents, "unit_price_cents")
            if discount_percent is None:
                discount_percent = customer["discount_percent"]
            validate_int(discount_percent, "discount_percent",
                         minimum=0, maximum=90)
            if not title:
                title = product["name"] if product else "Custom cake"
            totals = order_totals(
                qty=qty, unit_price_cents=unit_price_cents,
                discount_percent=discount_percent,
                extras_cents=extras_cents,
                deposit_percent=deposit_percent)
            order_id = self._insert(conn, "cake_orders", {
                "customer_id": customer_id, "product_id": product_id,
                "title": title, "flavor": flavor, "size": size,
                "inscription": inscription, "qty": qty,
                "unit_price_cents": unit_price_cents,
                "discount_percent": discount_percent,
                "subtotal_cents": totals["subtotal_cents"],
                "discount_cents": totals["discount_cents"],
                "extras_cents": totals["extras_cents"],
                "net_cents": totals["net_cents"],
                "vat_cents": totals["vat_cents"],
                "gross_cents": totals["gross_cents"],
                "deposit_percent": deposit_percent,
                "deposit_required_cents": totals["deposit_required_cents"],
                "status": "inquiry", "fulfillment": fulfillment,
                "pickup_at": pickup,
                "delivery_address": delivery_address, "notes": notes,
            })
            return self._cake_view(conn, order_id)

    def _cake_due_cents(self, order: dict) -> int:
        if order["status"] == "cancelled":
            return order["cancellation_fee_cents"]
        return order["gross_cents"]

    def _cake_view(self, conn, order_id) -> dict:
        order = self._get(conn, "cake_orders", order_id, "cake order")
        customer = self._get(conn, "customers", order["customer_id"],
                             "customer")
        order["customer_name"] = customer["name"]
        order["paid_cents"] = self._paid_cents(conn, cake_order_id=order_id)
        order["amount_due_cents"] = self._cake_due_cents(order)
        order["balance_cents"] = order["amount_due_cents"] - order["paid_cents"]
        # Net money held toward the deposit, whatever payment kind
        # it arrived as, capped at the required deposit. A refund
        # therefore reduces it again.
        order["deposit_paid_cents"] = min(
            max(order["paid_cents"], 0),
            order["deposit_required_cents"])
        order["deposit_met"] = (
            order["paid_cents"] >= order["deposit_required_cents"])
        return order

    def get_cake_order(self, order_id) -> dict:
        with self.store.lock:
            return self._cake_view(self.store.conn, order_id)

    def list_cake_orders(self, status=None, customer_id=None,
                         date_from=None, date_to=None) -> list[dict]:
        if status is not None:
            status = validate_choice(status, "status", tuple(CAKE_TRANSITIONS))
        with self.store.lock:
            rows = _rows(self.store.conn.execute(
                "SELECT id FROM cake_orders ORDER BY pickup_at, id"
            ).fetchall())
            result = [self._cake_view(self.store.conn, row["id"])
                      for row in rows]
        if status:
            result = [r for r in result if r["status"] == status]
        if customer_id is not None:
            result = [r for r in result if r["customer_id"] == customer_id]
        if date_from:
            start = format_datetime(parse_datetime(date_from))
            result = [r for r in result if r["pickup_at"] >= start]
        if date_to:
            end = format_datetime(parse_datetime(date_to))
            result = [r for r in result if r["pickup_at"] < end]
        return result

    def record_cake_payment(self, order_id, amount_cents, kind="payment",
                            method="cash", paid_on=None, notes="") -> dict:
        kind, method, day, notes = self._validate_payment_inputs(
            amount_cents, kind, method, paid_on, notes)
        with self.store.transaction() as conn:
            order = self._get(conn, "cake_orders", order_id, "cake order")
            if kind == "cancellation_fee" \
                    and order["status"] != "cancelled":
                raise ValidationError(
                    "cancellation_fee payments belong to cancelled "
                    "orders only.")
            if kind == "deposit" and order["status"] == "cancelled":
                raise ValidationError(
                    "A cancelled order cannot take a deposit.")
            paid = self._paid_cents(conn, cake_order_id=order_id)
            due = self._cake_due_cents(order)
            if kind == "refund":
                if amount_cents > paid:
                    raise ConflictError(
                        f"Refund {amount_cents} exceeds amount paid "
                        f"{paid} on cake order {order_id}.")
            elif paid + amount_cents > due:
                raise ConflictError(
                    f"Payment would overpay cake order {order_id}: due "
                    f"{due}, already paid {paid}, payment "
                    f"{amount_cents}.")
            payment_id = self._record_payment_row(
                conn, amount_cents=amount_cents, kind=kind, method=method,
                paid_on=day, notes=notes,
                customer_id=order["customer_id"], cake_order_id=order_id)
            return {"payment": self._get(conn, "payments", payment_id,
                                         "payment"),
                    "order": self._cake_view(conn, order_id)}

    def transition_cake_order(self, order_id, new_status,
                              deposit_cents=None, method="cash",
                              paid_on=None) -> dict:
        """Move a cake order along its lifecycle.

        inquiry -> confirmed is deposit-gated: pass ``deposit_cents``
        to record the deposit in the same call, or record payments
        beforehand; confirmation fails while paid < deposit required.
        Cancellation goes through :meth:`cancel_cake_order`.
        """
        new_status = validate_choice(new_status, "status",
                                     tuple(CAKE_TRANSITIONS))
        if new_status == "cancelled":
            return self.cancel_cake_order(order_id)
        with self.store.transaction() as conn:
            order = self._get(conn, "cake_orders", order_id, "cake order")
            if new_status not in CAKE_TRANSITIONS[order["status"]]:
                raise ConflictError(
                    f"Cake order {order_id} cannot move from "
                    f"{order['status']} to {new_status}.")
            if deposit_cents is not None:
                kind, method_v, day, _n = self._validate_payment_inputs(
                    deposit_cents, "deposit", method, paid_on, "")
                paid = self._paid_cents(conn, cake_order_id=order_id)
                if paid + deposit_cents > order["gross_cents"]:
                    raise ConflictError(
                        "Deposit would overpay the cake order.")
                self._record_payment_row(
                    conn, amount_cents=deposit_cents, kind="deposit",
                    method=method_v, paid_on=day, notes="",
                    customer_id=order["customer_id"],
                    cake_order_id=order_id)
            if new_status == "confirmed":
                paid = self._paid_cents(conn, cake_order_id=order_id)
                if paid < order["deposit_required_cents"]:
                    raise ConflictError(
                        f"Deposit gate: cake order {order_id} needs a "
                        f"deposit of {order['deposit_required_cents']} "
                        f"cents before confirmation; paid so far "
                        f"{paid} cents.")
                # The unpaid balance becomes outstanding credit at
                # confirmation (inquiries do not count).
                customer = self._get(conn, "customers",
                                     order["customer_id"], "customer")
                self._check_credit_limit(
                    conn, customer, order["gross_cents"] - paid)
            self._update(conn, "cake_orders", order_id, {
                "status": new_status, "updated_at": now_local_iso()})
            return self._cake_view(conn, order_id)

    def cancel_cake_order(self, order_id, on_date=None) -> dict:
        """Cancel with the tiered fee based on days before pickup.

        Money already paid above the fee stays as a refundable
        balance (negative balance); record a refund payment to return
        it. The fee itself is what remains due.
        """
        moment = parse_datetime(on_date) if on_date \
            else parse_datetime(now_local_iso())
        with self.store.transaction() as conn:
            order = self._get(conn, "cake_orders", order_id, "cake order")
            if "cancelled" not in CAKE_TRANSITIONS[order["status"]]:
                raise ConflictError(
                    f"Cake order {order_id} is {order['status']} and "
                    "cannot be cancelled.")
            pickup = parse_datetime(order["pickup_at"])
            days_before = (pickup.date() - moment.date()).days
            percent, fee = cancellation_fee(order["gross_cents"],
                                            days_before)
            self._update(conn, "cake_orders", order_id, {
                "status": "cancelled",
                "cancellation_fee_cents": fee,
                "cancelled_at": format_datetime(moment),
                "updated_at": now_local_iso(),
            })
            view = self._cake_view(conn, order_id)
            view["cancellation_fee_percent"] = percent
            view["days_before_pickup"] = days_before
            view["refundable_cents"] = max(
                0, view["paid_cents"] - fee)
            return view

    # ------------------------------------------------------------------
    # Daily sales (POS-lite) and wholesale invoices
    # ------------------------------------------------------------------
    def _prepare_lines(self, conn, lines, customer) -> list[dict]:
        """Validate sale/invoice lines and compute exact gross totals."""
        if not isinstance(lines, (list, tuple)) or not lines:
            raise ValidationError("At least one line is required.")
        prepared = []
        seen = set()
        for index, line in enumerate(lines):
            if not isinstance(line, dict):
                raise ValidationError(f"Line {index + 1} must be an object.")
            product_id = line.get("product_id")
            product = self._get(conn, "products", product_id, "product")
            if not product["active"]:
                raise ConflictError(
                    f"Product {product['name']} is inactive.")
            qty = validate_int(line.get("qty"), "qty",
                               minimum=1, maximum=MAX_QUANTITY)
            unit_price = line.get("unit_price_cents")
            if unit_price is None:
                unit_price = product["sale_price_cents"]
            validate_cents(unit_price, "unit_price_cents")
            discount = line.get("discount_percent")
            if discount is None:
                discount = customer["discount_percent"] if customer else 0
            validate_int(discount, "discount_percent",
                         minimum=0, maximum=90)
            prepared.append({
                "product_id": product_id,
                "product_name": product["name"],
                "qty": qty,
                "unit_price_cents": unit_price,
                "discount_percent": discount,
                "line_gross_cents": line_gross_cents(
                    qty, unit_price, discount),
                "undiscounted_cents": qty * unit_price,
            })
            seen.add(product_id)
        subtotal = sum(p["undiscounted_cents"] for p in prepared)
        gross = sum(p["line_gross_cents"] for p in prepared)
        if gross > MAX_CENTS or subtotal > MAX_CENTS:
            raise ValidationError("Total is unreasonably large.")
        net, vat, gross = vat_split(gross)
        return prepared, {
            "subtotal_cents": subtotal,
            "discount_cents": subtotal - gross,
            "net_cents": net, "vat_cents": vat, "gross_cents": gross,
        }

    def _check_finished_available(self, conn, prepared, as_of=None,
                                  allow_expired=False) -> None:
        wanted: dict[int, int] = {}
        for line in prepared:
            wanted[line["product_id"]] = (
                wanted.get(line["product_id"], 0) + line["qty"])
        for product_id, qty in wanted.items():
            batches, expired_qty = self._sellable_batches(
                conn, product_id, as_of, allow_expired)
            available = sum(r["qty_remaining"] for r in batches)
            if qty > available:
                product = self._get(conn, "products", product_id, "product")
                note = (f" ({expired_qty} expired units excluded)"
                        if expired_qty else "")
                raise ConflictError(
                    f"Not enough finished {product['name']} in stock: "
                    f"need {qty}, have {available}{note}. "
                    "Produce more first.")

    def _check_credit_limit(self, conn, customer, extra_due_cents) -> None:
        if customer is None or not customer["credit_limit_cents"]:
            return
        outstanding = self._customer_outstanding(conn, customer["id"])
        if outstanding + extra_due_cents > customer["credit_limit_cents"]:
            raise ConflictError(
                f"Credit limit exceeded for {customer['name']}: limit "
                f"{customer['credit_limit_cents']} cents, outstanding "
                f"{outstanding} cents, this adds {extra_due_cents} cents.")

    def _customer_outstanding(self, conn, customer_id) -> int:
        total = 0
        for order in conn.execute(
                "SELECT id, status, gross_cents, cancellation_fee_cents "
                "FROM cake_orders WHERE customer_id = ? "
                "AND status != 'inquiry'",
                (customer_id,)).fetchall():
            due = (order["cancellation_fee_cents"]
                   if order["status"] == "cancelled"
                   else order["gross_cents"])
            total += max(0, due - self._paid_cents(
                conn, cake_order_id=order["id"]))
        for sale in conn.execute(
                "SELECT id, gross_cents FROM sales "
                "WHERE customer_id = ? AND status = 'completed'",
                (customer_id,)).fetchall():
            total += max(0, sale["gross_cents"] - self._paid_cents(
                conn, sale_id=sale["id"]))
        for invoice in conn.execute(
                "SELECT id, gross_cents FROM invoices "
                "WHERE customer_id = ? AND status = 'open'",
                (customer_id,)).fetchall():
            total += max(0, invoice["gross_cents"] - self._paid_cents(
                conn, invoice_id=invoice["id"]))
        return total

    def create_sale(self, lines, customer_id=None, sold_on=None,
                    paid_cents=None, method="cash", notes="",
                    allow_expired=False) -> dict:
        """Record a counter sale; finished stock drops FEFO.

        ``paid_cents`` defaults to the full gross (paid at the till);
        pass less to leave an arrears balance for the customer.
        Batches expired before ``sold_on`` are not sellable unless
        ``allow_expired`` is explicitly set.
        """
        day = parse_date(sold_on).isoformat() if sold_on else today_iso()
        notes = validate_text(notes, "notes", max_length=500)
        method = validate_choice(method, "method", PAYMENT_METHODS)
        if paid_cents is not None:
            validate_cents(paid_cents, "paid_cents")
        with self.store.transaction() as conn:
            customer = None
            if customer_id is not None:
                customer = self._get(conn, "customers", customer_id,
                                     "customer")
                if not customer["active"]:
                    raise ConflictError(
                        f"Customer {customer['name']} is inactive.")
            prepared, totals = self._prepare_lines(conn, lines, customer)
            self._check_finished_available(conn, prepared, as_of=day,
                                           allow_expired=allow_expired)
            paid = totals["gross_cents"] if paid_cents is None else paid_cents
            if paid > totals["gross_cents"]:
                raise ConflictError(
                    f"Paid amount {paid} exceeds sale total "
                    f"{totals['gross_cents']}.")
            if paid < totals["gross_cents"]:
                if customer is None:
                    raise ValidationError(
                        "A partially paid sale needs a customer for "
                        "the arrears balance.")
                self._check_credit_limit(
                    conn, customer, totals["gross_cents"] - paid)
            sale_id = self._insert(conn, "sales", {
                "customer_id": customer_id, "sold_on": day,
                "status": "completed", **totals, "notes": notes,
            })
            for line in prepared:
                line_id = self._insert(conn, "sale_lines", {
                    "sale_id": sale_id, "product_id": line["product_id"],
                    "qty": line["qty"],
                    "unit_price_cents": line["unit_price_cents"],
                    "discount_percent": line["discount_percent"],
                    "line_gross_cents": line["line_gross_cents"],
                })
                for batch_id, taken in self._allocate_finished(
                        conn, line["product_id"], line["qty"],
                        as_of=day, allow_expired=allow_expired):
                    self._insert(conn, "sale_allocations", {
                        "sale_line_id": line_id,
                        "finished_batch_id": batch_id, "qty": taken,
                    })
            if paid:
                self._record_payment_row(
                    conn, amount_cents=paid, kind="payment", method=method,
                    paid_on=day, notes="", customer_id=customer_id,
                    sale_id=sale_id)
            return self._sale_view(conn, sale_id)

    def _sale_view(self, conn, sale_id) -> dict:
        sale = self._get(conn, "sales", sale_id, "sale")
        sale["customer_name"] = None
        if sale["customer_id"]:
            customer = conn.execute(
                "SELECT name FROM customers WHERE id = ?",
                (sale["customer_id"],)).fetchone()
            sale["customer_name"] = customer[0] if customer else None
        sale["lines"] = _rows(conn.execute(
            "SELECT sl.*, p.name AS product_name FROM sale_lines sl "
            "JOIN products p ON p.id = sl.product_id "
            "WHERE sl.sale_id = ? ORDER BY sl.id", (sale_id,)).fetchall())
        sale["paid_cents"] = self._paid_cents(conn, sale_id=sale_id)
        due = sale["gross_cents"] if sale["status"] == "completed" else 0
        sale["balance_cents"] = due - sale["paid_cents"]
        return sale

    def get_sale(self, sale_id) -> dict:
        with self.store.lock:
            return self._sale_view(self.store.conn, sale_id)

    def list_sales(self, customer_id=None, date_from=None, date_to=None,
                   status=None) -> list[dict]:
        if status is not None:
            status = validate_choice(status, "status",
                                     ("completed", "void"))
        with self.store.lock:
            rows = _rows(self.store.conn.execute(
                "SELECT id FROM sales ORDER BY sold_on, id").fetchall())
            result = [self._sale_view(self.store.conn, row["id"])
                      for row in rows]
        if status:
            result = [r for r in result if r["status"] == status]
        if customer_id is not None:
            result = [r for r in result if r["customer_id"] == customer_id]
        if date_from:
            start = parse_date(date_from).isoformat()
            result = [r for r in result if r["sold_on"] >= start]
        if date_to:
            end = parse_date(date_to).isoformat()
            result = [r for r in result if r["sold_on"] <= end]
        return result

    def record_sale_payment(self, sale_id, amount_cents, kind="payment",
                            method="cash", paid_on=None, notes="") -> dict:
        kind, method, day, notes = self._validate_payment_inputs(
            amount_cents, kind, method, paid_on, notes)
        if kind not in ("payment", "refund"):
            raise ValidationError(
                "Sale payments must be kind payment or refund.")
        with self.store.transaction() as conn:
            sale = self._get(conn, "sales", sale_id, "sale")
            if sale["status"] != "completed" and kind != "refund":
                raise ConflictError(
                    f"Sale {sale_id} is {sale['status']}; only refunds "
                    "can be recorded.")
            paid = self._paid_cents(conn, sale_id=sale_id)
            if kind == "refund":
                if amount_cents > paid:
                    raise ConflictError(
                        f"Refund {amount_cents} exceeds amount paid "
                        f"{paid} on sale {sale_id}.")
            elif paid + amount_cents > sale["gross_cents"]:
                raise ConflictError(
                    f"Payment would overpay sale {sale_id}: total "
                    f"{sale['gross_cents']}, already paid {paid}.")
            payment_id = self._record_payment_row(
                conn, amount_cents=amount_cents, kind=kind, method=method,
                paid_on=day, notes=notes,
                customer_id=sale["customer_id"], sale_id=sale_id)
            return {"payment": self._get(conn, "payments", payment_id,
                                         "payment"),
                    "sale": self._sale_view(conn, sale_id)}

    def void_sale(self, sale_id) -> dict:
        """Void a sale, restoring its finished goods to their batches.

        Blocked while money is still held (net paid > 0): refund
        first, then void.
        """
        with self.store.transaction() as conn:
            sale = self._get(conn, "sales", sale_id, "sale")
            if sale["status"] != "completed":
                raise ConflictError(
                    f"Sale {sale_id} is {sale['status']} and cannot "
                    "be voided.")
            paid = self._paid_cents(conn, sale_id=sale_id)
            if paid > 0:
                raise ConflictError(
                    f"Sale {sale_id} still holds {paid} cents of "
                    "payments; refund them before voiding.")
            allocations = conn.execute(
                "SELECT sa.finished_batch_id, sa.qty "
                "FROM sale_allocations sa "
                "JOIN sale_lines sl ON sl.id = sa.sale_line_id "
                "WHERE sl.sale_id = ?", (sale_id,)).fetchall()
            for allocation in allocations:
                batch = self._get(conn, "finished_batches",
                                  allocation["finished_batch_id"],
                                  "finished batch")
                self._update(conn, "finished_batches", batch["id"], {
                    "qty_remaining": batch["qty_remaining"]
                    + allocation["qty"]})
            self._update(conn, "sales", sale_id, {"status": "void"})
            return self._sale_view(conn, sale_id)

    def create_invoice(self, customer_id, lines, issued_on=None,
                       due_on=None, due_days=30, notes="",
                       allow_expired=False) -> dict:
        """Wholesale invoice: finished stock drops FEFO on issue.

        Batches expired before the issue date are not sellable
        unless ``allow_expired`` is explicitly set. A zero-gross
        invoice is born ``paid`` (nothing is owed).
        """
        issued = parse_date(issued_on) if issued_on else date.today()
        if due_on:
            due = parse_date(due_on)
        else:
            validate_int(due_days, "due_days", minimum=0, maximum=3650)
            due = issued + timedelta(days=due_days)
        if due < issued:
            raise ValidationError("Invoice due date is before issue date.")
        notes = validate_text(notes, "notes", max_length=500)
        with self.store.transaction() as conn:
            customer = self._get(conn, "customers", customer_id, "customer")
            if not customer["active"]:
                raise ConflictError(f"Customer {customer['name']} is inactive.")
            prepared, totals = self._prepare_lines(conn, lines, customer)
            self._check_finished_available(
                conn, prepared, as_of=issued.isoformat(),
                allow_expired=allow_expired)
            self._check_credit_limit(conn, customer, totals["gross_cents"])
            invoice_id = self._insert(conn, "invoices", {
                "customer_id": customer_id,
                "issued_on": issued.isoformat(),
                "due_on": due.isoformat(),
                "status": "paid" if totals["gross_cents"] == 0 else "open",
                **totals, "notes": notes,
            })
            for line in prepared:
                line_id = self._insert(conn, "invoice_lines", {
                    "invoice_id": invoice_id,
                    "product_id": line["product_id"], "qty": line["qty"],
                    "unit_price_cents": line["unit_price_cents"],
                    "discount_percent": line["discount_percent"],
                    "line_gross_cents": line["line_gross_cents"],
                })
                for batch_id, taken in self._allocate_finished(
                        conn, line["product_id"], line["qty"],
                        as_of=issued.isoformat(),
                        allow_expired=allow_expired):
                    self._insert(conn, "invoice_allocations", {
                        "invoice_line_id": line_id,
                        "finished_batch_id": batch_id, "qty": taken,
                    })
            return self._invoice_view(conn, invoice_id)

    def _invoice_view(self, conn, invoice_id) -> dict:
        invoice = self._get(conn, "invoices", invoice_id, "invoice")
        customer = self._get(conn, "customers", invoice["customer_id"],
                             "customer")
        invoice["customer_name"] = customer["name"]
        invoice["lines"] = _rows(conn.execute(
            "SELECT il.*, p.name AS product_name FROM invoice_lines il "
            "JOIN products p ON p.id = il.product_id "
            "WHERE il.invoice_id = ? ORDER BY il.id",
            (invoice_id,)).fetchall())
        invoice["paid_cents"] = self._paid_cents(conn, invoice_id=invoice_id)
        due = invoice["gross_cents"] if invoice["status"] != "void" else 0
        invoice["balance_cents"] = due - invoice["paid_cents"]
        return invoice

    def get_invoice(self, invoice_id) -> dict:
        with self.store.lock:
            return self._invoice_view(self.store.conn, invoice_id)

    def list_invoices(self, customer_id=None, status=None) -> list[dict]:
        if status is not None:
            status = validate_choice(status, "status",
                                     ("open", "paid", "void"))
        with self.store.lock:
            rows = _rows(self.store.conn.execute(
                "SELECT id FROM invoices ORDER BY issued_on, id").fetchall())
            result = [self._invoice_view(self.store.conn, row["id"])
                      for row in rows]
        if status:
            result = [r for r in result if r["status"] == status]
        if customer_id is not None:
            result = [r for r in result if r["customer_id"] == customer_id]
        return result

    def record_invoice_payment(self, invoice_id, amount_cents,
                               kind="payment", method="bank_transfer",
                               paid_on=None, notes="") -> dict:
        kind, method, day, notes = self._validate_payment_inputs(
            amount_cents, kind, method, paid_on, notes)
        if kind not in ("payment", "refund"):
            raise ValidationError(
                "Invoice payments must be kind payment or refund.")
        with self.store.transaction() as conn:
            invoice = self._get(conn, "invoices", invoice_id, "invoice")
            if invoice["status"] == "void" and kind != "refund":
                raise ConflictError(
                    f"Invoice {invoice_id} is void; only refunds can "
                    "be recorded.")
            paid = self._paid_cents(conn, invoice_id=invoice_id)
            if kind == "refund":
                if amount_cents > paid:
                    raise ConflictError(
                        f"Refund {amount_cents} exceeds amount paid "
                        f"{paid} on invoice {invoice_id}.")
            elif paid + amount_cents > invoice["gross_cents"]:
                raise ConflictError(
                    f"Payment would overpay invoice {invoice_id}: "
                    f"total {invoice['gross_cents']}, already paid "
                    f"{paid}.")
            payment_id = self._record_payment_row(
                conn, amount_cents=amount_cents, kind=kind, method=method,
                paid_on=day, notes=notes,
                customer_id=invoice["customer_id"], invoice_id=invoice_id)
            paid_now = self._paid_cents(conn, invoice_id=invoice_id)
            if invoice["status"] != "void":
                new_status = ("paid" if paid_now >= invoice["gross_cents"]
                              else "open")
                if new_status != invoice["status"]:
                    self._update(conn, "invoices", invoice_id,
                                 {"status": new_status})
            return {"payment": self._get(conn, "payments", payment_id,
                                         "payment"),
                    "invoice": self._invoice_view(conn, invoice_id)}

    def void_invoice(self, invoice_id) -> dict:
        """Void an invoice, restoring finished goods. Refund first."""
        with self.store.transaction() as conn:
            invoice = self._get(conn, "invoices", invoice_id, "invoice")
            if invoice["status"] == "void":
                raise ConflictError(f"Invoice {invoice_id} is already void.")
            paid = self._paid_cents(conn, invoice_id=invoice_id)
            if paid > 0:
                raise ConflictError(
                    f"Invoice {invoice_id} still holds {paid} cents of "
                    "payments; refund them before voiding.")
            allocations = conn.execute(
                "SELECT ia.finished_batch_id, ia.qty "
                "FROM invoice_allocations ia "
                "JOIN invoice_lines il ON il.id = ia.invoice_line_id "
                "WHERE il.invoice_id = ?", (invoice_id,)).fetchall()
            for allocation in allocations:
                batch = self._get(conn, "finished_batches",
                                  allocation["finished_batch_id"],
                                  "finished batch")
                self._update(conn, "finished_batches", batch["id"], {
                    "qty_remaining": batch["qty_remaining"]
                    + allocation["qty"]})
            self._update(conn, "invoices", invoice_id, {"status": "void"})
            return self._invoice_view(conn, invoice_id)

    # ------------------------------------------------------------------
    # Staff and shifts
    # ------------------------------------------------------------------
    def add_staff(self, name, role="baker", phone="", email="",
                  hourly_rate_cents=0, notes="") -> dict:
        name = validate_name(name)
        role = validate_choice(role, "role", STAFF_ROLES)
        phone = validate_phone(phone)
        email = validate_email(email)
        validate_cents(hourly_rate_cents, "hourly_rate_cents")
        notes = validate_text(notes, "notes")
        with self.store.transaction() as conn:
            self._check_unique_contact(conn, "staff", phone, email)
            staff_id = self._insert(conn, "staff", {
                "name": name, "role": role, "phone": phone, "email": email,
                "hourly_rate_cents": hourly_rate_cents, "notes": notes,
            })
            return self._get(conn, "staff", staff_id, "staff member")

    def list_staff(self, active_only=False) -> list[dict]:
        with self.store.lock:
            rows = _rows(self.store.conn.execute(
                "SELECT * FROM staff ORDER BY name").fetchall())
        if active_only:
            rows = [r for r in rows if r["active"]]
        return rows

    def update_staff(self, staff_id, **fields) -> dict:
        allowed = {"name", "role", "phone", "email", "hourly_rate_cents",
                   "notes", "active"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValidationError(
                f"Unknown staff fields: {', '.join(sorted(unknown))}")
        with self.store.transaction() as conn:
            current = self._get(conn, "staff", staff_id, "staff member")
            values = {}
            if "name" in fields:
                values["name"] = validate_name(fields["name"])
            if "role" in fields:
                values["role"] = validate_choice(
                    fields["role"], "role", STAFF_ROLES)
            if "phone" in fields:
                values["phone"] = validate_phone(fields["phone"])
            if "email" in fields:
                values["email"] = validate_email(fields["email"])
            if "hourly_rate_cents" in fields:
                values["hourly_rate_cents"] = validate_cents(
                    fields["hourly_rate_cents"], "hourly_rate_cents")
            if "notes" in fields:
                values["notes"] = validate_text(fields["notes"], "notes")
            if "active" in fields:
                values["active"] = 1 if fields["active"] else 0
            merged = {**current, **values}
            self._check_unique_contact(conn, "staff", merged["phone"],
                                       merged["email"],
                                       exclude_id=staff_id)
            if values:
                self._update(conn, "staff", staff_id, values)
            return self._get(conn, "staff", staff_id, "staff member")

    def assign_shift(self, staff_id, start_at, end_at, station_id=None,
                     role=None, hourly_rate_cents=None, notes="") -> dict:
        """Assign a shift; overlapping shifts for one person conflict."""
        start_dt = parse_datetime(start_at)
        end_dt = parse_datetime(end_at)
        if end_dt <= start_dt:
            raise ValidationError("Shift must end after it starts.")
        if (end_dt - start_dt) > timedelta(hours=24):
            raise ValidationError("Shift may not exceed 24 hours.")
        start = format_datetime(start_dt)
        end = format_datetime(end_dt)
        notes = validate_text(notes, "notes", max_length=500)
        with self.store.transaction() as conn:
            member = self._get(conn, "staff", staff_id, "staff member")
            if not member["active"]:
                raise ConflictError(f"{member['name']} is inactive.")
            if station_id is not None:
                station = self._get(conn, "stations", station_id,
                                    "station")
                if not station["active"]:
                    raise ConflictError(
                        f"Station {station['name']} is inactive.")
            role = validate_choice(role or member["role"], "role",
                                   STAFF_ROLES)
            rate = member["hourly_rate_cents"] \
                if hourly_rate_cents is None else validate_cents(
                    hourly_rate_cents, "hourly_rate_cents")
            existing = conn.execute(
                "SELECT id, start_at, end_at FROM shifts "
                "WHERE staff_id = ? AND status != 'cancelled'",
                (staff_id,)).fetchall()
            for row in existing:
                if overlaps(start, end, row["start_at"], row["end_at"]):
                    raise ConflictError(
                        f"{member['name']} already has a shift "
                        f"{row['start_at']}..{row['end_at']} overlapping "
                        f"{start}..{end}.")
            cost = labor_cost_cents(start_dt, end_dt, rate)
            shift_id = self._insert(conn, "shifts", {
                "staff_id": staff_id, "station_id": station_id,
                "role": role, "start_at": start, "end_at": end,
                "hourly_rate_cents": rate, "cost_cents": cost,
                "status": "assigned", "notes": notes,
            })
            return self._shift_view(conn, shift_id)

    def _shift_view(self, conn, shift_id) -> dict:
        shift = self._get(conn, "shifts", shift_id, "shift")
        member = self._get(conn, "staff", shift["staff_id"], "staff member")
        shift["staff_name"] = member["name"]
        seconds = (parse_datetime(shift["end_at"])
                   - parse_datetime(shift["start_at"])).total_seconds()
        minutes = int(-(-seconds // 60))
        shift["minutes"] = minutes
        return shift

    def list_shifts(self, staff_id=None, date_from=None,
                    date_to=None, status=None) -> list[dict]:
        if status is not None:
            status = validate_choice(status, "status", SHIFT_STATUSES)
        with self.store.lock:
            rows = _rows(self.store.conn.execute(
                "SELECT id FROM shifts ORDER BY start_at, id").fetchall())
            result = [self._shift_view(self.store.conn, row["id"])
                      for row in rows]
        if status:
            result = [r for r in result if r["status"] == status]
        if staff_id is not None:
            result = [r for r in result if r["staff_id"] == staff_id]
        if date_from:
            start = format_datetime(parse_datetime(date_from))
            result = [r for r in result if r["end_at"] > start]
        if date_to:
            end = format_datetime(parse_datetime(date_to))
            result = [r for r in result if r["start_at"] < end]
        return result

    def update_shift_status(self, shift_id, status) -> dict:
        status = validate_choice(status, "status", SHIFT_STATUSES)
        with self.store.transaction() as conn:
            shift = self._get(conn, "shifts", shift_id, "shift")
            if shift["status"] != status and shift["status"] in (
                    "completed", "cancelled"):
                raise ConflictError(
                    f"Shift {shift_id} is {shift['status']} and cannot "
                    "be reopened; assign a new shift.")
            self._update(conn, "shifts", shift_id, {"status": status})
            return self._shift_view(conn, shift_id)

    # ------------------------------------------------------------------
    # Shopping list
    # ------------------------------------------------------------------
    def shopping_list(self, date_from=None, date_to=None) -> list[dict]:
        """Ingredient requirements of planned production minus stock.

        Only ``planned`` orders count (in-production orders already
        consumed their ingredients). Each line shows required, stock
        on hand, shortfall to buy and its estimated cost.
        """
        start = format_datetime(parse_datetime(date_from)) \
            if date_from else None
        end = format_datetime(parse_datetime(date_to)) if date_to else None
        with self.store.lock:
            orders = _rows(self.store.conn.execute(
                "SELECT * FROM production_orders WHERE status = 'planned' "
                "ORDER BY start_at").fetchall())
            required: dict[int, int] = {}
            for order in orders:
                if start and order["end_at"] <= start:
                    continue
                if end and order["start_at"] >= end:
                    continue
                for line in self._recipe_rows(self.store.conn,
                                              order["product_id"]):
                    amount = scaled_requirement_milli(
                        line["qty_per_batch_milli"], order["batches"])
                    required[line["ingredient_id"]] = (
                        required.get(line["ingredient_id"], 0) + amount)
            result = []
            for ingredient_id, amount in required.items():
                ingredient = self._ingredient_view(self.store.conn,
                                                   ingredient_id)
                shortfall = max(0, amount - ingredient["stock_milli"])
                result.append({
                    "ingredient_id": ingredient_id,
                    "ingredient_name": ingredient["name"],
                    "unit": ingredient["unit"],
                    "supplier": ingredient["supplier"],
                    "required_milli": amount,
                    "required": format_milli(amount),
                    "stock_milli": ingredient["stock_milli"],
                    "stock": ingredient["stock"],
                    "shortfall_milli": shortfall,
                    "shortfall": format_milli(shortfall),
                    "estimated_cost_cents": round_half_up_div(
                        shortfall * ingredient["cost_per_unit_cents"], 1000),
                    "expiry_date": ingredient["expiry_date"],
                })
            result.sort(key=lambda r: (-r["shortfall_milli"],
                                       r["ingredient_name"]))
            return result

    # ------------------------------------------------------------------
    # Demo data
    # ------------------------------------------------------------------
    def seed_demo(self) -> dict:
        """Load a small fictional demo bakery with relative dates.

        Refuses to run when ANY table already holds rows, so it can
        never silently mix demo rows into a real database. Dates are
        generated relative to today, so the demo is never stale.
        """
        counts = self.store.counts()
        non_empty = [table for table, count in counts.items() if count]
        if non_empty:
            raise ConflictError(
                "Demo data was not loaded: database is not empty "
                f"({', '.join(non_empty)}).")
        self.set_setting("business_name", "Demo Bakery")
        flour = self.add_ingredient(
            "Bread flour", unit="kg", supplier="Demo Mill",
            cost_per_unit_cents=450, stock=120, low_stock=25,
            expiry_date=(date.today() + timedelta(days=60)).isoformat())
        yeast = self.add_ingredient(
            "Fresh yeast", unit="kg", supplier="Demo Mill",
            cost_per_unit_cents=1800, stock=4, low_stock=1,
            expiry_date=(date.today() + timedelta(days=5)).isoformat())
        butter = self.add_ingredient(
            "Butter", unit="kg", supplier="Demo Dairy",
            cost_per_unit_cents=4200, stock=18, low_stock=5,
            expiry_date=(date.today() + timedelta(days=21)).isoformat())
        sugar = self.add_ingredient(
            "Sugar", unit="kg", supplier="Demo Mill",
            cost_per_unit_cents=380, stock=30, low_stock=8)
        eggs = self.add_ingredient(
            "Eggs", unit="pcs", supplier="Demo Farm",
            cost_per_unit_cents=90, stock=360, low_stock=60,
            expiry_date=(date.today() + timedelta(days=12)).isoformat())
        chocolate = self.add_ingredient(
            "Dark chocolate", unit="kg", supplier="Demo Imports",
            cost_per_unit_cents=6500, stock=6, low_stock=2)
        sourdough = self.add_product(
            "Sourdough loaf", category="bread", yield_qty=10,
            allergens="gluten", shelf_life_hours=48,
            sale_price_cents=2400)
        self.set_recipe_line(sourdough["id"], flour["id"], 5)
        self.set_recipe_line(sourdough["id"], yeast["id"], 0.1)
        croissant = self.add_product(
            "Butter croissant", category="croissant", yield_qty=24,
            allergens="gluten, milk, egg", shelf_life_hours=24,
            sale_price_cents=1400)
        self.set_recipe_line(croissant["id"], flour["id"], 2.4)
        self.set_recipe_line(croissant["id"], butter["id"], 1.2)
        self.set_recipe_line(croissant["id"], sugar["id"], 0.3)
        self.set_recipe_line(croissant["id"], eggs["id"], 6)
        cake = self.add_product(
            "Chocolate celebration cake", category="cake", yield_qty=1,
            allergens="gluten, milk, egg", shelf_life_hours=72,
            sale_price_cents=22000)
        self.set_recipe_line(cake["id"], flour["id"], 0.4)
        self.set_recipe_line(cake["id"], butter["id"], 0.3)
        self.set_recipe_line(cake["id"], sugar["id"], 0.35)
        self.set_recipe_line(cake["id"], eggs["id"], 5)
        self.set_recipe_line(cake["id"], chocolate["id"], 0.25)
        oven = self.add_station("Deck oven", kind="oven", capacity_qty=60)
        bench = self.add_station("Pastry bench", kind="bench",
                                 capacity_qty=40)
        tomorrow = date.today() + timedelta(days=1)
        production = self.create_production_order(
            sourdough["id"], 2,
            f"{tomorrow.isoformat()} 04:00", f"{tomorrow.isoformat()} 06:00",
            station_id=oven["id"])
        self.create_production_order(
            croissant["id"], 1,
            f"{tomorrow.isoformat()} 05:00", f"{tomorrow.isoformat()} 07:00",
            station_id=bench["id"])
        cafe = self.add_customer(
            "Demo Cafe", kind="wholesale", tier="gold",
            phone="050-0000001", email="cafe@example.com")
        retail = self.add_customer(
            "Demo Customer", kind="retail", phone="050-0000002")
        pickup = date.today() + timedelta(days=4)
        order = self.create_cake_order(
            retail["id"], f"{pickup.isoformat()} 10:00",
            product_id=cake["id"], flavor="chocolate", size="large",
            inscription="Happy birthday")
        baker = self.add_staff("Demo Baker", role="head_baker",
                               hourly_rate_cents=6500)
        self.assign_shift(baker["id"], f"{tomorrow.isoformat()} 03:30",
                          f"{tomorrow.isoformat()} 11:30",
                          station_id=oven["id"])
        return {
            "ingredients": 6, "products": 3, "stations": 2,
            "production_orders": 2, "customers": 2, "cake_orders": 1,
            "staff": 1, "first_production_id": production["id"],
            "cake_order_id": order["id"], "wholesale_customer_id": cafe["id"],
        }
