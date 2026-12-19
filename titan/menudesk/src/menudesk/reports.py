"""Dashboard, profitability report and over-target alerts."""

from __future__ import annotations

from decimal import Decimal

from .domain import Dish, money, percent1
from .errors import ValidationError
from .store import Store

SORTS = ("profit", "margin", "food-cost", "name")


def dish_row(dish: Dish, global_target: Decimal) -> dict:
    target = dish.effective_target(global_target)
    return {
        "id": dish.id,
        "name": dish.name,
        "category": dish.category,
        "cost": dish.cost,
        "sale_price": dish.sale_price,
        "sale_price_incl_vat": dish.sale_price_incl_vat,
        "food_cost_percent": dish.food_cost_percent,
        "gross_profit": dish.gross_profit,
        "margin_percent": dish.margin_percent,
        "target_percent": target,
        "over_target": dish.is_over_target(global_target),
        "recommended_price": dish.recommended_price(global_target),
        "recommended_price_incl_vat": dish.recommended_price_incl_vat(global_target),
        "line_count": len(dish.lines),
    }


def menu_report(store: Store, sort: str = "profit") -> list[dict]:
    """All dishes, most profitable first by default.

    ``profit`` sorts by gross profit per dish (ex-VAT price minus
    cost), ties broken by margin then name. ``margin`` sorts by
    margin percent, ``food-cost`` by lowest food-cost percent first.
    Dishes with no price sort last under margin/food-cost.
    """
    if sort not in SORTS:
        raise ValidationError(f"sort must be one of {', '.join(SORTS)}")
    target = store.get_target()
    rows = [dish_row(d, target) for d in store.list_dishes()]
    if sort == "profit":
        rows.sort(key=lambda r: (-r["gross_profit"],
                                 -(r["margin_percent"] or Decimal("-999")),
                                 r["name"].lower()))
    elif sort == "margin":
        rows.sort(key=lambda r: (r["margin_percent"] is None,
                                 -(r["margin_percent"] or Decimal("0")),
                                 r["name"].lower()))
    elif sort == "food-cost":
        rows.sort(key=lambda r: (r["food_cost_percent"] is None,
                                 r["food_cost_percent"] or Decimal("0"),
                                 r["name"].lower()))
    else:
        rows.sort(key=lambda r: r["name"].lower())
    return rows


def alerts(store: Store) -> list[dict]:
    """Dishes over their food-cost target, worst first."""
    rows = [r for r in menu_report(store, sort="food-cost") if r["over_target"]]
    rows.sort(key=lambda r: (r["food_cost_percent"] is None,
                             -(r["food_cost_percent"] or Decimal("0"))))
    # Free dishes that cost money have no percent; put them first.
    rows.sort(key=lambda r: r["food_cost_percent"] is not None)
    return rows


def dashboard(store: Store) -> dict:
    target = store.get_target()
    rows = menu_report(store, sort="profit")
    counts = store.counts()
    priced = [r for r in rows if r["food_cost_percent"] is not None]
    avg_food_cost = (
        sum((r["food_cost_percent"] for r in priced), Decimal("0")) / len(priced)
        if priced else None
    )
    over = [r for r in rows if r["over_target"]]
    categories = sorted({r["category"] for r in rows})
    return {
        "target_percent": target,
        "ingredient_count": counts["ingredients"],
        "dish_count": counts["dishes"],
        "recipe_line_count": counts["recipe_lines"],
        "category_count": len(categories),
        "categories": categories,
        "alert_count": len(over),
        "alerts": [r["name"] for r in alerts(store)],
        "average_food_cost_percent": avg_food_cost,
        "total_menu_cost": sum((r["cost"] for r in rows), Decimal("0")),
        "total_menu_price_ex_vat": sum((r["sale_price"] for r in rows), Decimal("0")),
        "total_menu_price_incl_vat": sum(
            (r["sale_price_incl_vat"] for r in rows), Decimal("0")),
        "most_profitable": rows[0] if rows else None,
        "least_profitable": rows[-1] if rows else None,
        "empty_dishes": [r["name"] for r in rows if r["line_count"] == 0],
    }


def _pct(value) -> str:
    return f"{percent1(value)}%" if value is not None else "n/a"


def format_report(rows: list[dict]) -> str:
    if not rows:
        return "No dishes yet. Add ingredients and dishes, or run seed-demo."
    header = (f"{'Dish':<28} {'Cost':>8} {'Price':>8} {'InclVAT':>8} "
              f"{'Food%':>7} {'Profit':>8} {'Margin%':>8} {'Recommend':>10}  Flag")
    lines = [header, "-" * len(header)]
    for r in rows:
        lines.append(
            f"{r['name'][:28]:<28} {money(r['cost']):>8} {money(r['sale_price']):>8} "
            f"{money(r['sale_price_incl_vat']):>8} {_pct(r['food_cost_percent']):>7} "
            f"{money(r['gross_profit']):>8} {_pct(r['margin_percent']):>8} "
            f"{money(r['recommended_price_incl_vat']):>10}  "
            f"{'OVER TARGET' if r['over_target'] else ''}"
        )
    lines.append("Price = ex-VAT. Recommend = incl-VAT price at target food cost.")
    return "\n".join(lines)


def format_alerts(rows: list[dict], target: Decimal) -> str:
    if not rows:
        return f"No alerts: every dish is at or under its food-cost target ({percent1(target)}% default)."
    lines = [f"ALERTS: {len(rows)} dish(es) over target:"]
    for r in rows:
        lines.append(
            f"  ! {r['name']}: food cost {_pct(r['food_cost_percent'])} "
            f"(target {percent1(r['target_percent'])}%), cost {money(r['cost'])}, "
            f"price ex-VAT {money(r['sale_price'])}, recommended incl-VAT "
            f"{money(r['recommended_price_incl_vat'])}"
        )
    return "\n".join(lines)


def format_dashboard(data: dict) -> str:
    lines = [
        "MenuDesk dashboard",
        f"  Target food cost:      {percent1(data['target_percent'])}%",
        f"  Ingredients:           {data['ingredient_count']}",
        f"  Dishes:                {data['dish_count']} "
        f"({data['category_count']} categories, {data['recipe_line_count']} recipe lines)",
        f"  Dishes over target:    {data['alert_count']}"
        + (f"  ({', '.join(data['alerts'])})" if data["alerts"] else ""),
        f"  Average food cost:     {_pct(data['average_food_cost_percent'])}",
        f"  Menu totals (1 of each): cost {money(data['total_menu_cost'])}, "
        f"price ex-VAT {money(data['total_menu_price_ex_vat'])}, "
        f"incl-VAT {money(data['total_menu_price_incl_vat'])}",
    ]
    if data["most_profitable"]:
        r = data["most_profitable"]
        lines.append(f"  Most profitable:       {r['name']} "
                     f"(profit {money(r['gross_profit'])}, food cost {_pct(r['food_cost_percent'])})")
    if data["least_profitable"] and data["dish_count"] > 1:
        r = data["least_profitable"]
        lines.append(f"  Least profitable:      {r['name']} "
                     f"(profit {money(r['gross_profit'])}, food cost {_pct(r['food_cost_percent'])})")
    if data["empty_dishes"]:
        lines.append(f"  Dishes with no recipe: {', '.join(data['empty_dishes'])}")
    return "\n".join(lines)
