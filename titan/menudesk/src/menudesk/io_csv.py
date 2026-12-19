"""CSV export/import.

Export writes three files into a directory:
``ingredients.csv``, ``dishes.csv``, ``recipes.csv`` plus a computed
``menu-report.csv``. Import reads the first three (report is output
only) and is all-or-nothing: any bad row aborts with the database
unchanged. Import upserts by name, so re-importing an edited export
updates prices in place.
"""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

from .domain import Dish, Ingredient, money, percent1
from .errors import CsvError, MenuDeskError
from .reports import menu_report
from .store import Store

INGREDIENT_FIELDS = ["name", "unit", "price_per_unit", "waste_percent"]
DISH_FIELDS = ["name", "category", "sale_price_ex_vat", "target_percent"]
RECIPE_FIELDS = ["dish", "ingredient", "quantity"]
REPORT_FIELDS = ["dish", "category", "cost", "sale_price_ex_vat",
                 "sale_price_incl_vat", "food_cost_percent", "gross_profit",
                 "margin_percent", "target_percent", "over_target",
                 "recommended_price_ex_vat", "recommended_price_incl_vat"]


def _write(path: Path, fields: list[str], rows: list[dict]):
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def export_csv(store: Store, directory) -> dict:
    out = Path(directory)
    out.mkdir(parents=True, exist_ok=True)
    ingredients = store.list_ingredients()
    dishes = store.list_dishes()
    _write(out / "ingredients.csv", INGREDIENT_FIELDS, [
        {"name": i.name, "unit": i.unit,
         "price_per_unit": str(i.price_per_unit),
         "waste_percent": str(i.waste_percent)} for i in ingredients])
    _write(out / "dishes.csv", DISH_FIELDS, [
        {"name": d.name, "category": d.category,
         "sale_price_ex_vat": str(d.sale_price),
         "target_percent": str(d.target_percent) if d.target_percent is not None else ""}
        for d in dishes])
    recipe_rows = []
    for dish in dishes:
        for line in dish.lines:
            recipe_rows.append({"dish": dish.name,
                                "ingredient": line.ingredient.name,
                                "quantity": str(line.quantity)})
    _write(out / "recipes.csv", RECIPE_FIELDS, recipe_rows)
    report_rows = []
    for r in menu_report(store):
        report_rows.append({
            "dish": r["name"], "category": r["category"],
            "cost": str(money(r["cost"])),
            "sale_price_ex_vat": str(money(r["sale_price"])),
            "sale_price_incl_vat": str(money(r["sale_price_incl_vat"])),
            "food_cost_percent": (str(percent1(r["food_cost_percent"]))
                                  if r["food_cost_percent"] is not None else ""),
            "gross_profit": str(money(r["gross_profit"])),
            "margin_percent": (str(percent1(r["margin_percent"]))
                               if r["margin_percent"] is not None else ""),
            "target_percent": str(r["target_percent"]),
            "over_target": "yes" if r["over_target"] else "no",
            "recommended_price_ex_vat": str(money(r["recommended_price"])),
            "recommended_price_incl_vat": str(money(r["recommended_price_incl_vat"])),
        })
    _write(out / "menu-report.csv", REPORT_FIELDS, report_rows)
    return {"ingredients": len(ingredients), "dishes": len(dishes),
            "recipe_lines": len(recipe_rows), "directory": str(out)}


def _read(path: Path, fields: list[str]) -> list[dict]:
    if not path.exists():
        raise CsvError(f"missing file: {path}")
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames is None:
            raise CsvError(f"{path.name}: empty file")
        missing = [f for f in fields if f not in reader.fieldnames]
        if missing:
            raise CsvError(f"{path.name}: missing column(s): {', '.join(missing)}")
        rows = []
        for number, row in enumerate(reader, start=2):
            if row is None or all(not (v or "").strip() for v in row.values()):
                continue
            rows.append((number, {k: (v or "").strip() for k, v in row.items() if k}))
        return rows


def import_csv(store: Store, directory) -> dict:
    """Upsert ingredients/dishes/recipes from a directory, atomically."""
    src = Path(directory)
    ing_rows = _read(src / "ingredients.csv", INGREDIENT_FIELDS)
    dish_rows = _read(src / "dishes.csv", DISH_FIELDS)
    recipe_rows = _read(src / "recipes.csv", RECIPE_FIELDS)

    # Validate everything before touching the database.
    try:
        ingredients = [Ingredient(name=r["name"], unit=r["unit"],
                                  price_per_unit=r["price_per_unit"],
                                  waste_percent=r["waste_percent"] or "0")
                       for _, r in ing_rows]
        dishes = [Dish(name=r["name"], category=r["category"] or "General",
                       sale_price=r["sale_price_ex_vat"],
                       target_percent=r["target_percent"] or None)
                  for _, r in dish_rows]
    except MenuDeskError as exc:
        raise CsvError(f"invalid CSV data: {exc}") from None
    names = [i.name.lower() for i in ingredients]
    if len(names) != len(set(names)):
        raise CsvError("ingredients.csv: duplicate ingredient name")
    names = [d.name.lower() for d in dishes]
    if len(names) != len(set(names)):
        raise CsvError("dishes.csv: duplicate dish name")

    existing_ing = {i.name.lower(): i for i in store.list_ingredients()}
    existing_dish = {d.name.lower(): d for d in store.list_dishes()}
    known_ing = set(existing_ing) | {i.name.lower() for i in ingredients}
    known_dish = set(existing_dish) | {d.name.lower() for d in dishes}
    parsed_recipes = []
    for number, r in recipe_rows:
        if r["dish"].lower() not in known_dish:
            raise CsvError(f"recipes.csv line {number}: unknown dish {r['dish']!r}")
        if r["ingredient"].lower() not in known_ing:
            raise CsvError(
                f"recipes.csv line {number}: unknown ingredient {r['ingredient']!r}")
        try:
            qty = Decimal(r["quantity"])
        except Exception:
            raise CsvError(f"recipes.csv line {number}: bad quantity") from None
        if qty <= 0 or not qty.is_finite():
            raise CsvError(f"recipes.csv line {number}: quantity must be > 0")
        parsed_recipes.append((r["dish"], r["ingredient"], qty))

    with store.conn:  # one transaction: all or nothing
        for ing in ingredients:
            old = existing_ing.get(ing.name.lower())
            if old:
                ing.id = old.id
                store.conn.execute(
                    "UPDATE ingredients SET name=?, unit=?, price_per_unit=?, "
                    "waste_percent=? WHERE id=?",
                    (ing.name, ing.unit, str(ing.price_per_unit),
                     str(ing.waste_percent), ing.id))
            else:
                cur = store.conn.execute(
                    "INSERT INTO ingredients(name, unit, price_per_unit, waste_percent) "
                    "VALUES (?, ?, ?, ?)",
                    (ing.name, ing.unit, str(ing.price_per_unit), str(ing.waste_percent)))
                ing.id = cur.lastrowid
        for dish in dishes:
            old = existing_dish.get(dish.name.lower())
            target = str(dish.target_percent) if dish.target_percent is not None else None
            if old:
                dish.id = old.id
                store.conn.execute(
                    "UPDATE dishes SET name=?, category=?, sale_price=?, target_percent=? "
                    "WHERE id=?",
                    (dish.name, dish.category, str(dish.sale_price), target, dish.id))
            else:
                cur = store.conn.execute(
                    "INSERT INTO dishes(name, category, sale_price, target_percent) "
                    "VALUES (?, ?, ?, ?)",
                    (dish.name, dish.category, str(dish.sale_price), target))
                dish.id = cur.lastrowid
    for dish_name, ing_name, qty in parsed_recipes:
        store.set_recipe_line(dish_name, ing_name, qty)
    return {"ingredients": len(ingredients), "dishes": len(dishes),
            "recipe_lines": len(parsed_recipes)}
