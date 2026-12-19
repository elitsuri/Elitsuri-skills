"""Application services: demo seed and price-change impact."""

from __future__ import annotations

from decimal import Decimal

from .domain import Dish, Ingredient, RecipeLine, money, percent1, validate_price
from .errors import ConflictError
from .store import Store

# Fictional demo menu for a small cafe. All names and prices invented.
DEMO_INGREDIENTS = [
    # name, unit, price per unit (ILS), waste %
    ("Chicken breast", "kg", "38.00", "12"),
    ("Ground beef", "kg", "62.00", "8"),
    ("Rice", "kg", "7.50", "2"),
    ("Potatoes", "kg", "4.80", "20"),
    ("Tomatoes", "kg", "9.00", "10"),
    ("Lettuce", "kg", "14.00", "25"),
    ("Burger bun", "unit", "1.60", "5"),
    ("Cheese slice", "unit", "1.10", "0"),
    ("Egg", "unit", "0.85", "3"),
    ("Milk", "liter", "6.40", "4"),
    ("Coffee beans", "kg", "95.00", "3"),
    ("Olive oil", "liter", "32.00", "1"),
    ("Pasta", "kg", "8.90", "1"),
    ("Cream", "liter", "18.50", "5"),
    ("Avocado", "unit", "4.50", "15"),
    ("Bread slice", "unit", "0.90", "6"),
]

DEMO_DISHES = [
    # name, category, sale price ex-VAT, [(ingredient, quantity), ...]
    ("Grilled chicken plate", "Mains", "52.00",
     [("Chicken breast", "0.200"), ("Rice", "0.150"), ("Potatoes", "0.120"),
      ("Olive oil", "0.010")]),
    ("Classic burger", "Mains", "48.00",
     [("Ground beef", "0.180"), ("Burger bun", "1"), ("Cheese slice", "1"),
      ("Tomatoes", "0.040"), ("Lettuce", "0.030"), ("Potatoes", "0.150")]),
    ("Cream pasta", "Mains", "44.00",
     [("Pasta", "0.140"), ("Cream", "0.120"), ("Cheese slice", "1"),
      ("Olive oil", "0.008")]),
    ("Garden salad", "Starters", "34.00",
     [("Lettuce", "0.120"), ("Tomatoes", "0.150"), ("Avocado", "0.5"),
      ("Olive oil", "0.015")]),
    ("Avocado toast", "Breakfast", "32.00",
     [("Bread slice", "2"), ("Avocado", "1"), ("Egg", "1")]),
    ("Shakshuka", "Breakfast", "38.00",
     [("Egg", "3"), ("Tomatoes", "0.250"), ("Bread slice", "2"),
      ("Olive oil", "0.020")]),
    ("Cappuccino", "Drinks", "14.00",
     [("Coffee beans", "0.018"), ("Milk", "0.150")]),
    ("Iced coffee", "Drinks", "16.00",
     [("Coffee beans", "0.020"), ("Milk", "0.200")]),
]


def seed_demo(store: Store) -> dict:
    """Insert the fictional demo menu. Refuses if data already exists."""
    store.init()
    counts = store.counts()
    if counts["ingredients"] or counts["dishes"]:
        raise ConflictError("database is not empty; demo seed skipped")
    by_name = {}
    for name, unit, price, waste in DEMO_INGREDIENTS:
        ing = store.add_ingredient(Ingredient(
            name=name, unit=unit, price_per_unit=Decimal(price),
            waste_percent=Decimal(waste)))
        by_name[name] = ing
    for name, category, price, lines in DEMO_DISHES:
        store.add_dish(Dish(
            name=name, category=category, sale_price=Decimal(price),
            lines=[RecipeLine(ingredient_id=by_name[n].id, quantity=Decimal(q))
                   for n, q in lines]))
    return store.counts()


def change_ingredient_price(store: Store, ref, new_price) -> dict:
    """Update one ingredient price and report every dish it reprices.

    Because dish cost is always recomputed from live ingredient
    prices, the update propagates to all dishes automatically; this
    function captures before/after snapshots to prove it.
    """
    ingredient = store.get_ingredient(ref)
    price = validate_price(new_price, "price_per_unit")
    target = store.get_target()
    before = {d.name: d for d in store.list_dishes()
              if any(l.ingredient_id == ingredient.id for l in d.lines)}
    old_price = ingredient.price_per_unit
    ingredient.price_per_unit = price
    store.update_ingredient(ingredient)
    affected = []
    for name in sorted(before):
        after = store.get_dish(name)
        old = before[name]
        affected.append({
            "dish": name,
            "old_cost": old.cost, "new_cost": after.cost,
            "old_food_cost_percent": old.food_cost_percent,
            "new_food_cost_percent": after.food_cost_percent,
            "over_target": after.is_over_target(target),
        })
    return {
        "ingredient": ingredient.name, "old_price": old_price,
        "new_price": price, "affected": affected,
    }


def format_price_change(result: dict) -> str:
    lines = [
        f"{result['ingredient']}: {money(result['old_price'])} -> "
        f"{money(result['new_price'])} per unit"
    ]
    if not result["affected"]:
        lines.append("No dish uses this ingredient yet.")
    for item in result["affected"]:
        old_pct = item["old_food_cost_percent"]
        new_pct = item["new_food_cost_percent"]
        lines.append(
            f"  {item['dish']}: cost {money(item['old_cost'])} -> "
            f"{money(item['new_cost'])}"
            + (f", food cost {percent1(old_pct)}% -> {percent1(new_pct)}%"
               if old_pct is not None and new_pct is not None else "")
            + ("  [OVER TARGET]" if item["over_target"] else "")
        )
    return "\n".join(lines)
