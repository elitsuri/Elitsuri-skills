#!/usr/bin/env python3
"""Inventory Reorder & Stockout Guard.

Offline, read-only gate over a JSON inventory file. Computes reorder
points and order-up-to levels from demand/lead-time variability,
projects stockout dates, estimates FEFO expiry waste, flags dead and
excess stock, and builds a budget-allocated purchase plan.

Exit codes: 0 PASS, 2 PASS_WITH_WARNINGS, 3 FAIL, 1 gate/input error.
No network, no writes, standard library only.
"""
import argparse
import hashlib
import json
import math
import re
import sys
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from statistics import NormalDist

POLICY_DEFAULTS = {
    "service_level_percent": 95,
    "review_period_days": 7,
    "max_cover_days": 90,
    "expiry_waste_warn_percent": 10,
    "expiry_waste_break_percent": 25,
    "dead_stock_days": 180,
    "min_demand_history_days": 14,
    "budget_cents_by_currency": {},
}
POLICY_KEYS = set(POLICY_DEFAULTS)
ITEM_REQUIRED = {
    "sku", "name", "currency", "unit_cost_cents", "on_hand", "reserved",
    "daily_demand_mean", "daily_demand_stddev", "demand_history_days",
    "lead_time_days", "lead_time_stddev_days", "pack_size", "min_order_qty",
}
ITEM_OPTIONAL = {
    "supplier", "owner", "incoming", "lots", "last_sale_date", "status",
    "criticality", "review_period_days", "max_stock",
}
CRITICALITIES = ("low", "normal", "high", "critical")
CRIT_RANK = {c: i for i, c in enumerate(CRITICALITIES)}
_ABSENT = object()


class InputError(Exception):
    pass


def fail(msg):
    raise InputError(msg)


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def as_decimal(v, where):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        fail(f"{where} must be a number")
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        fail(f"{where} must be a finite number")
    if not d.is_finite():
        fail(f"{where} must be a finite number")
    return d


MAX_COUNT = 10 ** 12
MAX_CENTS = 10 ** 15


def req_int(obj, key, where, minimum=None, maximum=MAX_COUNT):
    v = obj[key]
    if not is_int(v):
        fail(f"{where}.{key} must be an integer")
    if minimum is not None and v < minimum:
        fail(f"{where}.{key} must be >= {minimum}")
    if v > maximum:
        fail(f"{where}.{key} must be <= {maximum}")
    return v


def req_str(obj, key, where):
    v = obj[key]
    if not isinstance(v, str) or not v.strip():
        fail(f"{where}.{key} must be a non-empty string")
    return v.strip()


def parse_date(v, where):
    if not isinstance(v, str):
        fail(f"{where} must be an ISO date string YYYY-MM-DD")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        fail(f"{where} must be an ISO date string YYYY-MM-DD")
    try:
        return date.fromisoformat(v)
    except ValueError:
        fail(f"{where} is not a valid date: {v!r}")


def load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as e:
        fail(f"cannot read {path}: {e.strerror or e}")
    except UnicodeDecodeError:
        fail(f"{path} is not valid UTF-8")
    def no_dupes(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise InputError(f"duplicate JSON key: {k!r}")
            obj[k] = v
        return obj
    try:
        data = json.loads(text, object_pairs_hook=no_dupes)
    except json.JSONDecodeError as e:
        fail(f"invalid JSON: {e}")
    except ValueError as e:
        fail(f"invalid JSON: {e}")
    except RecursionError:
        fail("invalid JSON: nesting too deep")
    if not isinstance(data, dict):
        fail("top level must be a JSON object")
    unknown = set(data) - {"policy", "items"}
    if unknown:
        fail(f"unknown top-level keys: {sorted(unknown)}")
    if "items" not in data:
        fail("missing required key: items")
    return data


def validate_policy(raw):
    if raw is None:
        fail("policy must be an object")
    if raw is _ABSENT:
        raw = {}
    if not isinstance(raw, dict):
        fail("policy must be an object")
    unknown = set(raw) - POLICY_KEYS
    if unknown:
        fail(f"unknown policy keys: {sorted(unknown)}")
    pol = dict(POLICY_DEFAULTS)
    pol.update(raw)
    sl = as_decimal(pol["service_level_percent"], "policy.service_level_percent")
    if sl <= 50 or sl >= 100:
        fail("policy.service_level_percent must be > 50 and < 100")
    pol["service_level_percent"] = sl
    for key, minimum in (("review_period_days", 0), ("max_cover_days", 1),
                         ("dead_stock_days", 1), ("min_demand_history_days", 0)):
        if not is_int(pol[key]) or pol[key] < minimum or pol[key] > 3650:
            fail(f"policy.{key} must be an integer >= {minimum}")
    for key in ("expiry_waste_warn_percent", "expiry_waste_break_percent"):
        v = as_decimal(pol[key], f"policy.{key}")
        if v < 0 or v > 100:
            fail(f"policy.{key} must be between 0 and 100")
        pol[key] = v
    if pol["expiry_waste_break_percent"] < pol["expiry_waste_warn_percent"]:
        fail("policy.expiry_waste_break_percent must be >= expiry_waste_warn_percent")
    budgets = pol["budget_cents_by_currency"]
    if not isinstance(budgets, dict):
        fail("policy.budget_cents_by_currency must be an object")
    for cur, amt in budgets.items():
        if not (isinstance(cur, str) and len(cur) == 3 and all("A" <= ch <= "Z" for ch in cur)):
            fail(f"budget currency {cur!r} must be a 3-letter uppercase code")
        if not is_int(amt) or amt < 0 or amt > MAX_CENTS:
            fail(f"budget for {cur} must be an integer >= 0 (cents)")
    return pol


def validate_items(raw_items, as_of):
    if not isinstance(raw_items, list) or not raw_items:
        fail("items must be a non-empty list")
    items = []
    seen_sku = {}
    for idx, raw in enumerate(raw_items):
        where = f"items[{idx}]"
        if not isinstance(raw, dict):
            fail(f"{where} must be an object")
        unknown = set(raw) - ITEM_REQUIRED - ITEM_OPTIONAL
        if unknown:
            fail(f"{where} unknown keys: {sorted(unknown)}")
        missing = ITEM_REQUIRED - set(raw)
        if missing:
            fail(f"{where} missing keys: {sorted(missing)}")
        sku = req_str(raw, "sku", where)
        norm = sku.casefold()
        if norm in seen_sku:
            fail(f"duplicate sku {sku!r} (also {seen_sku[norm]!r}); SKUs are case-insensitive")
        seen_sku[norm] = sku
        currency = req_str(raw, "currency", where)
        if not (len(currency) == 3 and all("A" <= ch <= "Z" for ch in currency)):
            fail(f"{where}.currency must be a 3-letter uppercase code")
        item = {
            "sku": sku,
            "name": req_str(raw, "name", where),
            "currency": currency,
            "unit_cost_cents": req_int(raw, "unit_cost_cents", where, 0, MAX_CENTS),
            "on_hand": req_int(raw, "on_hand", where, 0),
            "reserved": req_int(raw, "reserved", where, 0),
            "demand_history_days": req_int(raw, "demand_history_days", where, 0),
            "lead_time_days": req_int(raw, "lead_time_days", where, 0, 3650),
            "pack_size": req_int(raw, "pack_size", where, 1),
            "min_order_qty": req_int(raw, "min_order_qty", where, 0),
        }
        if item["reserved"] > item["on_hand"]:
            fail(f"{where}.reserved ({item['reserved']}) exceeds on_hand ({item['on_hand']})")
        for key in ("daily_demand_mean", "daily_demand_stddev", "lead_time_stddev_days"):
            v = as_decimal(raw[key], f"{where}.{key}")
            if v < 0:
                fail(f"{where}.{key} must be >= 0")
            if v > 10 ** 7:
                fail(f"{where}.{key} must be <= 10000000")
            item[key] = v
        if 0 < item["daily_demand_mean"] < Decimal("0.000001"):
            fail(f"{where}.daily_demand_mean is implausibly small; "
                 "use 0 for no demand")
        if item["lead_time_stddev_days"] > 3650:
            fail(f"{where}.lead_time_stddev_days must be <= 3650")
        for key in ("supplier", "owner"):
            if key in raw:
                item[key] = req_str(raw, key, where)
            else:
                item[key] = None
        status = raw.get("status", "active")
        if status not in ("active", "discontinued"):
            fail(f"{where}.status must be 'active' or 'discontinued'")
        item["status"] = status
        crit = raw.get("criticality", "normal")
        if crit not in CRITICALITIES:
            fail(f"{where}.criticality must be one of {CRITICALITIES}")
        item["criticality"] = crit
        if "review_period_days" in raw:
            item["review_period_days"] = req_int(raw, "review_period_days", where, 0, 3650)
        else:
            item["review_period_days"] = None
        if "max_stock" in raw:
            item["max_stock"] = req_int(raw, "max_stock", where, 0)
        else:
            item["max_stock"] = None
        item["last_sale_date"] = None
        if "last_sale_date" in raw:
            d = parse_date(raw["last_sale_date"], f"{where}.last_sale_date")
            if d > as_of:
                fail(f"{where}.last_sale_date {d} is after as-of {as_of}")
            item["last_sale_date"] = d
        incoming = raw.get("incoming", [])
        if not isinstance(incoming, list):
            fail(f"{where}.incoming must be a list")
        item["incoming"] = []
        for j, inc in enumerate(incoming):
            iw = f"{where}.incoming[{j}]"
            if not isinstance(inc, dict) or set(inc) != {"qty", "eta_date"}:
                fail(f"{iw} must be an object with exactly qty and eta_date")
            qty = req_int(inc, "qty", iw, 1)
            eta = parse_date(inc["eta_date"], f"{iw}.eta_date")
            item["incoming"].append({"qty": qty, "eta_date": eta})
        lots = raw.get("lots", [])
        if not isinstance(lots, list):
            fail(f"{where}.lots must be a list")
        item["lots"] = []
        seen_lots = set()
        for j, lot in enumerate(lots):
            lw = f"{where}.lots[{j}]"
            if not isinstance(lot, dict) or set(lot) != {"lot_id", "qty", "expiry_date"}:
                fail(f"{lw} must be an object with exactly lot_id, qty, expiry_date")
            lot_id = req_str(lot, "lot_id", lw)
            if lot_id.casefold() in seen_lots:
                fail(f"{where} duplicate lot_id {lot_id!r}")
            seen_lots.add(lot_id.casefold())
            qty = req_int(lot, "qty", lw, 1)
            expiry = parse_date(lot["expiry_date"], f"{lw}.expiry_date")
            item["lots"].append({"lot_id": lot_id, "qty": qty, "expiry_date": expiry})
        if item["lots"]:
            lot_total = sum(l["qty"] for l in item["lots"])
            if lot_total != item["on_hand"]:
                fail(f"{where}.lots total {lot_total} != on_hand {item['on_hand']}; "
                     "when lots are given they must account for every unit")
        items.append(item)
    return items


def ceil_eps(x):
    """Ceiling tolerant of float noise just above an integer."""
    return math.ceil(x - 1e-9)


def analyze(item, pol, as_of):
    mu = float(item["daily_demand_mean"])
    sd = float(item["daily_demand_stddev"])
    lead = item["lead_time_days"]
    lead_sd = float(item["lead_time_stddev_days"])
    review = item["review_period_days"]
    if review is None:
        review = pol["review_period_days"]
    z = NormalDist().inv_cdf(float(pol["service_level_percent"]) / 100.0)

    expired_qty = sum(l["qty"] for l in item["lots"] if l["expiry_date"] < as_of)
    available_raw = item["on_hand"] - item["reserved"] - expired_qty
    available = max(0, available_raw)
    # Overdue deliveries have not arrived and may never arrive: they
    # count neither in inventory position nor in the stockout
    # simulation. They are reported separately so a human chases them.
    future_incoming = [i for i in item["incoming"] if i["eta_date"] >= as_of]
    overdue_qty = sum(i["qty"] for i in item["incoming"] if i["eta_date"] < as_of)
    on_order = sum(i["qty"] for i in future_incoming)
    total_incoming = on_order + overdue_qty
    position = available + on_order

    def sigma(period_days):
        return math.sqrt(period_days * sd * sd + mu * mu * lead_sd * lead_sd)

    rop = ceil_eps(mu * lead + z * sigma(lead)) if mu > 0 else 0
    rop_safety = ceil_eps(z * sigma(lead)) if mu > 0 else 0
    protection = lead + review
    safety = ceil_eps(z * sigma(protection)) if mu > 0 else 0
    order_up_to = ceil_eps(mu * protection + z * sigma(protection)) if mu > 0 else 0

    cover_days = (available / mu) if mu > 0 else None
    position_cover = (position / mu) if mu > 0 else None
    # Simulate demand against available stock plus dated inbound
    # deliveries to find the first day the shelf actually empties,
    # the slack before each delivery, and the stock projected to
    # remain at the next review.
    exhaustion_days = None
    gap_eta_days = None
    min_slack_days = None
    stock_at_review = None
    if mu > 0:
        stock = float(available)
        cursor = 0.0
        exhaustion_days = stock / mu
        for inc in sorted(future_incoming, key=lambda i: i["eta_date"]):
            eta_days = float((inc["eta_date"] - as_of).days)
            slack = cursor + stock / mu - eta_days
            if min_slack_days is None or slack < min_slack_days:
                min_slack_days = slack
            if slack < 0:
                exhaustion_days = cursor + stock / mu
                gap_eta_days = eta_days
                break
            stock -= mu * (eta_days - cursor)
            cursor = eta_days
            stock += inc["qty"]
            exhaustion_days = cursor + stock / mu
        # Projected inventory position at the next review: current
        # position minus demand until then. Deliveries already on
        # order count wherever they land; a delivery landing after
        # the shelf empties is the bridge-order case, not this one.
        stock_at_review = position - mu * review
        if exhaustion_days > 36500:
            stockout_date = None  # beyond a 100-year horizon
        else:
            stockout_date = as_of + timedelta(days=math.floor(exhaustion_days))
    else:
        stockout_date = None

    # FEFO expiry waste: lots are sellable through their expiry date
    # inclusive; demand is consumed earliest-expiry first. Reserved
    # units are already allocated and leave first.
    waste_qty = 0.0
    cumulative = 0
    reserved_left = item["reserved"]
    for lot in sorted(item["lots"], key=lambda l: (l["expiry_date"], l["lot_id"])):
        if lot["expiry_date"] < as_of:
            continue  # expired handled separately, not forecast waste
        allocated = min(reserved_left, lot["qty"])
        reserved_left -= allocated
        cumulative += lot["qty"] - allocated
        sellable_by_expiry = mu * ((lot["expiry_date"] - as_of).days + 1)
        waste_qty = max(waste_qty, cumulative - sellable_by_expiry)
    waste_qty = max(0.0, waste_qty)

    # Order trigger (periodic review): order now when the position
    # has hit the reorder point, when it is projected to hit the
    # reorder point before the next review, or when stock runs out
    # before an inbound delivery lands (a bridge/expedite order).
    trigger = None
    bridge_qty = 0
    if item["status"] == "active" and mu > 0:
        if gap_eta_days is not None:
            bridge_qty = ceil_eps(mu * (gap_eta_days - exhaustion_days))
            trigger = "bridge"
        if position <= rop:
            trigger = "reorder-point"
        elif (stock_at_review is not None and stock_at_review <= rop
              and position < order_up_to):
            trigger = trigger or "before-next-review"
    recommended = 0
    cap_blocked = False
    order_capped = False
    if trigger:
        need = max(order_up_to - position, bridge_qty)
        if trigger == "before-next-review" and need <= 0:
            recommended = 0
            raw_qty = 0
        else:
            raw_qty = max(need, item["min_order_qty"], item["pack_size"])
        pack = item["pack_size"]
        recommended = ceil_eps(raw_qty / pack) * pack if raw_qty > 0 else 0
        if recommended > 0 and item["max_stock"] is not None:
            # A bridge order lands when the shelf is nearly empty, so
            # its cap is measured against available stock; a normal
            # order is capped against inventory position.
            base = available if trigger == "bridge" and position > rop else position
            room = item["max_stock"] - base
            if room < recommended:
                capped = (room // pack) * pack if room > 0 else 0
                if capped < item["min_order_qty"] or capped == 0:
                    # The supplier would reject an under-MOQ order;
                    # recommend nothing and break the gate instead of
                    # presenting an unplaceable order as funded.
                    cap_blocked = True
                    recommended = 0
                else:
                    order_capped = True
                    recommended = capped
    order_cost = recommended * item["unit_cost_cents"]

    return {
        "item": item, "mu": mu, "sd": sd, "lead": lead, "lead_sd": lead_sd,
        "review": review, "z": z, "expired_qty": expired_qty,
        "available_raw": available_raw, "available": available,
        "on_order": on_order, "overdue_qty": overdue_qty,
        "total_incoming": total_incoming, "position": position, "rop": rop,
        "rop_safety_stock": rop_safety,
        "safety_stock": safety, "order_up_to": order_up_to,
        "cover_days": cover_days, "position_cover_days": position_cover,
        "exhaustion_days": exhaustion_days, "gap_eta_days": gap_eta_days,
        "min_slack_days": min_slack_days, "stock_at_review": stock_at_review,
        "trigger": trigger, "bridge_qty": bridge_qty,
        "stockout_date": stockout_date, "waste_qty": waste_qty,
        "recommended_qty": recommended, "cap_blocked": cap_blocked,
        "order_capped": order_capped,
        "order_cost_cents": order_cost,
        "stock_value_cents": item["on_hand"] * item["unit_cost_cents"],
    }


def findings_for(a, pol, as_of):
    item = a["item"]
    sku = item["sku"]
    out = []

    def add(sev, code, msg):
        out.append({"severity": sev, "code": code, "sku": sku, "message": msg})

    active = item["status"] == "active"
    mu = a["mu"]
    crit = item["criticality"]
    high = crit in ("high", "critical")

    if a["available_raw"] < 0:
        add("breaking", "reserved-plus-expired-exceeds-stock",
            f"reserved ({item['reserved']}) + expired ({a['expired_qty']}) exceeds "
            f"on_hand ({item['on_hand']}); counts are inconsistent")
    if a["expired_qty"] > 0:
        share = 100.0 * a["expired_qty"] / item["on_hand"] if item["on_hand"] else 0
        sev = "breaking" if share >= 10 or high else "warning"
        add(sev, "expired-stock",
            f"{a['expired_qty']} expired units ({share:.1f}% of on_hand) must be "
            "removed from sellable stock")
    if active and mu > 0 and a["available"] == 0:
        arriving_today = sum(i["qty"] for i in item["incoming"]
                             if i["eta_date"] == as_of)
        if arriving_today > 0 and a["exhaustion_days"] is not None \
                and a["exhaustion_days"] >= a["lead"]:
            add("warning", "out-of-stock-delivery-today",
                f"no available units, but {arriving_today} units are due "
                "today; the shelf is empty until the truck is unloaded")
        elif arriving_today > 0:
            add("breaking", "out-of-stock",
                f"no available units and today's delivery of "
                f"{arriving_today} units covers only "
                f"{a['exhaustion_days']:.1f} days, inside the "
                f"{a['lead']}-day lead time")
        else:
            add("breaking", "out-of-stock",
                f"no available units; demand averages {mu:g}/day")
    # Incoming timing
    future_incoming = [i for i in item["incoming"] if i["eta_date"] >= as_of]
    if a["overdue_qty"] > 0:
        add("warning", "overdue-incoming",
            f"{a['overdue_qty']} units were due before {as_of} and have "
            "not arrived; they are excluded from position and the "
            "stockout projection — chase the supplier or fix the ETA")
    if active and mu > 0 and a["gap_eta_days"] is not None and a["available"] > 0:
        gap_date = as_of + timedelta(days=int(a["gap_eta_days"]))
        add("breaking", "stockout-before-incoming",
            f"stock (including earlier deliveries) runs out "
            f"{a['stockout_date']}, before the delivery due {gap_date}")
    elif (active and mu > 0 and future_incoming and a["available"] > 0
          and a["min_slack_days"] is not None
          and 0 <= a["min_slack_days"] < 1):
        add("warning", "incoming-arrives-at-stockout",
            f"a delivery lands only {a['min_slack_days']:.1f} days before "
            "projected stockout; no slack for a late truck")
    if a["trigger"] and a["position"] > a["rop"] and a["gap_eta_days"] is not None:
        add("warning", "expedite-bridge-order",
            f"position {a['position']} looks healthy only because a large "
            "delivery lands after the shelf empties; expedite a bridge "
            f"order of {a['recommended_qty']} units to cover the gap")
    if active and mu > 0 and a["trigger"]:
        if a["exhaustion_days"] < a["lead"] and a["available"] > 0:
            add("breaking", "stockout-within-lead-time",
                f"stock runs out in {a['exhaustion_days']:.1f} days "
                f"({a['stockout_date']}), inside the {a['lead']}-day lead time; "
                "even ordering today leaves a gap")
        elif a["trigger"] == "before-next-review":
            sev = "breaking" if high else "warning"
            add(sev, "reorder-before-next-review",
                f"position {a['position']} is above reorder point {a['rop']} "
                f"today but projected stock at the next review in "
                f"{a['review']} days is {a['stock_at_review']:.0f}, at/below "
                "the reorder point; " + (f"order {a['recommended_qty']} units now "
                                         if a['recommended_qty'] > 0 else
                                         "no placeable order under the current caps; ")
                + "instead of waiting for the review")
        elif a["trigger"] == "reorder-point":
            sev = "breaking" if high else "warning"
            add(sev, "reorder-now",
                f"inventory position {a['position']} is at/below reorder point "
                f"{a['rop']}; " + (f"recommended order {a['recommended_qty']} units"
                                   if a['recommended_qty'] > 0 else
                                   "no placeable order under the current caps"))
    if a["cap_blocked"]:
        add("breaking", "max-stock-blocks-order",
            f"max_stock {item['max_stock']} leaves no room for a pack/MOQ-sized "
            "order although an order is triggered; raise the cap or "
            "accept the stockout explicitly")
    if item["max_stock"] is not None and a["position"] > item["max_stock"]:
        add("breaking", "position-exceeds-max-stock",
            f"inventory position {a['position']} already exceeds max_stock "
            f"{item['max_stock']} by {a['position'] - item['max_stock']} units; "
            "the physical cap is breached before any new order")
    if a["order_capped"]:
        add("warning", "order-capped-by-max-stock",
            f"recommended order was capped to {a['recommended_qty']} units "
            f"by max_stock {item['max_stock']}; the order-up-to level "
            f"{a['order_up_to']} is not reachable under the cap")
    elif (item["max_stock"] is not None and active and mu > 0
          and a["order_up_to"] > item["max_stock"]
          and a["position"] <= item["max_stock"]):
        add("warning", "order-up-to-exceeds-max-stock",
            f"order-up-to level {a['order_up_to']} exceeds max_stock "
            f"{item['max_stock']}; the service level is not reachable under the cap")
    # Expiry waste forecast
    waste_base = item["on_hand"] - item["reserved"] - a["expired_qty"]
    if waste_base > 0 and a["waste_qty"] > 0:
        share = Decimal(str(100.0 * a["waste_qty"] / waste_base))
        waste_value = int((Decimal(str(a["waste_qty"])) * item["unit_cost_cents"])
                          .quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        if share >= pol["expiry_waste_break_percent"]:
            add("breaking", "expiry-waste-forecast",
                f"FEFO forecast: about {a['waste_qty']:.1f} units ({float(share):.1f}% "
                f"of unreserved stock, {waste_value} cents at cost) expire before demand "
                "can absorb them; discount, transfer, or stop reordering")
        elif share >= pol["expiry_waste_warn_percent"]:
            add("warning", "expiry-waste-forecast",
                f"FEFO forecast: about {a['waste_qty']:.1f} units ({float(share):.1f}% "
                f"of unreserved stock, {waste_value} cents at cost) expire before demand "
                "can absorb them")
    # Overstock / dead stock
    if mu > 0 and a["position_cover_days"] is not None:
        if a["position_cover_days"] > 3 * pol["max_cover_days"]:
            add("breaking", "severe-overstock",
                f"position covers {a['position_cover_days']:.0f} days, over 3x the "
                f"{pol['max_cover_days']}-day cap; {a['stock_value_cents']} cents "
                "tied up on the shelf")
        elif a["position_cover_days"] > pol["max_cover_days"]:
            add("warning", "overstock",
                f"position covers {a['position_cover_days']:.0f} days, over the "
                f"{pol['max_cover_days']}-day cap; {a['stock_value_cents']} cents "
                "tied up on the shelf")
    if mu == 0 and item["on_hand"] > 0 and active:
        add("warning", "dead-stock",
            f"zero average daily demand with {item['on_hand']} units on hand "
            f"({a['stock_value_cents']} cents at cost); clear, return, or write off")
    if item["last_sale_date"] is not None and item["on_hand"] > 0:
        idle = (as_of - item["last_sale_date"]).days
        if idle > pol["dead_stock_days"]:
            add("warning", "no-recent-sale",
                f"last sale {item['last_sale_date']} is {idle} days ago "
                f"(dead-stock threshold {pol['dead_stock_days']}) with "
                f"{item['on_hand']} units still on hand")
    if not active:
        if a["total_incoming"] > 0:
            add("breaking", "discontinued-still-incoming",
                f"discontinued item still has {a['total_incoming']} units inbound; "
                "cancel or refuse the delivery")
        if item["on_hand"] > 0:
            add("warning", "discontinued-stock-remains",
                f"discontinued item holds {item['on_hand']} units "
                f"({a['stock_value_cents']} cents at cost); plan clearance")
    if active and mu == 0 and a["total_incoming"] > 0:
        add("warning", "incoming-without-demand",
            f"{a['total_incoming']} units inbound against zero average daily demand")
    # Data quality / forecast trust
    if active and mu > 0:
        if item["demand_history_days"] == 0:
            add("breaking", "no-demand-history",
                "demand mean/stddev recorded with zero days of history; the "
                "reorder math has no basis")
        elif item["demand_history_days"] < pol["min_demand_history_days"]:
            add("warning", "thin-demand-history",
                f"demand estimated from {item['demand_history_days']} days, below "
                f"the {pol['min_demand_history_days']}-day minimum; treat the "
                "reorder point as provisional")
        if a["sd"] > mu:
            add("warning", "volatile-demand",
                f"daily demand stddev {a['sd']:g} exceeds the mean {mu:g} "
                "(CV > 1); normal-approximation safety stock is unreliable, "
                "consider a higher service level or a different model")
        if a["lead_sd"] > a["lead"]:
            add("warning", "volatile-lead-time",
                f"lead-time stddev {a['lead_sd']:g} days exceeds the mean lead "
                f"time {a['lead']} days; supplier reliability dominates the risk")
    if a["recommended_qty"] > 0 and mu > 0:
        post_cover = (a["position"] + a["recommended_qty"]) / mu
        if post_cover > pol["max_cover_days"]:
            add("warning", "recommended-order-exceeds-cover-cap",
                f"ordering {a['recommended_qty']} units takes position cover "
                f"to {post_cover:.0f} days, over the {pol['max_cover_days']}-day "
                "cap; check the review period, MOQ, and pack size before "
                "placing it")
    if item["review_period_days"] is not None and a["review"] > 30:
        add("warning", "policy-weakened",
            f"review_period_days {a['review']} exceeds 30; order-up-to "
            "levels must cover a month-plus of demand between reviews")
    if active and mu == 0 and a["sd"] > 0:
        add("warning", "inconsistent-demand-data",
            f"daily demand mean is 0 but stddev is {a['sd']:g}; impossible "
            "for non-negative demand — the demand estimate is broken")
    if high and active and not item["owner"]:
        add("breaking", "ownerless-critical-item",
            f"{crit} item has no owner; nobody is accountable for reordering it")
    if active and item["unit_cost_cents"] == 0 and (item["on_hand"] > 0 or a["recommended_qty"] > 0):
        add("warning", "zero-unit-cost",
            "unit cost is zero; stock value and order budget math understate reality")
    return out


def policy_findings(pol):
    out = []
    def add(msg):
        out.append({"severity": "warning", "code": "policy-weakened",
                    "sku": None, "message": msg})
    if pol["service_level_percent"] < 90:
        add(f"service_level_percent {pol['service_level_percent']} is below 90; "
            "stockouts are being accepted by policy")
    if pol["max_cover_days"] > 180:
        add(f"max_cover_days {pol['max_cover_days']} exceeds 180; overstock "
            "warnings will rarely fire")
    if pol["min_demand_history_days"] < 7:
        add(f"min_demand_history_days {pol['min_demand_history_days']} is below 7; "
            "reorder points can rest on a week of data")
    if pol["review_period_days"] > 30:
        add(f"review_period_days {pol['review_period_days']} exceeds 30; "
            "order-up-to levels must cover a month-plus of demand "
            "between reviews")
    if pol["dead_stock_days"] > 365:
        add(f"dead_stock_days {pol['dead_stock_days']} exceeds 365; "
            "dead stock can sit for over a year before it is flagged")
    if pol["expiry_waste_break_percent"] > 50:
        add(f"expiry_waste_break_percent {pol['expiry_waste_break_percent']} "
            "exceeds 50; most expiry waste will not break the gate")
    return out


def evaluate(data, as_of):
    pol = validate_policy(data["policy"] if "policy" in data else _ABSENT)
    items = validate_items(data["items"], as_of)
    analyses = [analyze(it, pol, as_of) for it in items]
    findings = policy_findings(pol)
    for a in analyses:
        findings.extend(findings_for(a, pol, as_of))
    # Budget check over the recommended plan, per currency.
    totals = {}
    for a in analyses:
        if a["recommended_qty"] > 0:
            cur = a["item"]["currency"]
            totals[cur] = totals.get(cur, 0) + a["order_cost_cents"]
    for cur, total in sorted(totals.items()):
        budget = pol["budget_cents_by_currency"].get(cur)
        if budget is None:
            if total > 0:
                findings.append({"severity": "warning", "code": "no-budget-for-currency",
                                 "sku": None,
                                 "message": f"recommended orders total {total} cents in "
                                            f"{cur} but no budget is set for {cur}"})
        elif total > budget:
            findings.append({"severity": "breaking", "code": "order-budget-exceeded",
                             "sku": None,
                             "message": f"recommended orders total {total} cents in "
                                        f"{cur}, over the {budget}-cent budget; "
                                        "the plan command shows what fits"})
        elif budget > 0 and total >= 0.9 * budget:
            findings.append({"severity": "warning", "code": "order-budget-nearly-full",
                             "sku": None,
                             "message": f"recommended orders total {total} cents in "
                                        f"{cur}, at least 90% of the {budget}-cent budget"})
    return pol, analyses, findings, totals


def verdict(findings):
    if any(f["severity"] == "breaking" for f in findings):
        return "FAIL", 3
    if findings:
        return "PASS_WITH_WARNINGS", 2
    return "PASS", 0


def mask_map(analyses):
    return {a["item"]["sku"]: f"item-{i+1:03d}"
            for i, a in enumerate(sorted(analyses, key=lambda x: x["item"]["sku"]))}


def item_metrics(a, shareable=False, masks=None):
    item = a["item"]
    sku = masks[item["sku"]] if shareable else item["sku"]
    return {
        "sku": sku,
        "name": sku if shareable else item["name"],
        "supplier": None if shareable else item["supplier"],
        "owner": None if shareable else item["owner"],
        "status": item["status"],
        "criticality": item["criticality"],
        "currency": item["currency"],
        "on_hand": item["on_hand"],
        "reserved": item["reserved"],
        "expired_qty": a["expired_qty"],
        "available": a["available"],
        "on_order": a["on_order"], "overdue_qty": a["overdue_qty"],
        "inventory_position": a["position"],
        "cover_days": None if a["cover_days"] is None else round(a["cover_days"], 2),
        "position_cover_days": (None if a["position_cover_days"] is None
                                else round(a["position_cover_days"], 2)),
        "projected_stockout_date": (None if a["stockout_date"] is None
                                    else a["stockout_date"].isoformat()),
        "reorder_point": a["rop"], "rop_safety_stock": a["rop_safety_stock"],
        "order_trigger": a["trigger"],
        "safety_stock": a["safety_stock"],
        "order_up_to": a["order_up_to"],
        "recommended_qty": a["recommended_qty"],
        "order_cost_cents": a["order_cost_cents"],
        "stock_value_cents": a["stock_value_cents"],
        "expiry_waste_qty": round(a["waste_qty"], 2),
    }


def masked_findings(findings, shareable, masks):
    if not shareable:
        return findings
    out = []
    for f in findings:
        g = dict(f)
        if g["sku"] is not None:
            g["message"] = g["message"].replace(g["sku"], masks[g["sku"]])
            g["sku"] = masks[g["sku"]]
        out.append(g)
    return out


def build_plan(analyses, pol, shareable=False, masks=None):
    rows = [a for a in analyses if a["recommended_qty"] > 0]
    rows.sort(key=lambda a: (a["exhaustion_days"]
                             if a["exhaustion_days"] is not None else float("inf"),
                             -CRIT_RANK[a["item"]["criticality"]],
                             a["item"]["sku"]))
    remaining = dict(pol["budget_cents_by_currency"])
    plan = []
    for a in rows:
        item = a["item"]
        cur = item["currency"]
        if a["order_cost_cents"] == 0:
            funded = True
        elif cur in remaining:
            funded = a["order_cost_cents"] <= remaining[cur]
            if funded:
                remaining[cur] -= a["order_cost_cents"]
        else:
            funded = None  # no budget set: cannot judge
        plan.append({
            "sku": masks[item["sku"]] if shareable else item["sku"],
            "supplier": None if shareable else item["supplier"],
            "currency": cur,
            "qty": a["recommended_qty"],
            "unit_cost_cents": item["unit_cost_cents"],
            "cost_cents": a["order_cost_cents"],
            "projected_stockout_date": (None if a["stockout_date"] is None
                                        else a["stockout_date"].isoformat()),
            "criticality": item["criticality"],
            "funded_within_budget": funded,
        })
    supplier_totals = {}
    for row in plan:
        key = (row["supplier"] or "(no supplier)", row["currency"])
        supplier_totals[key] = supplier_totals.get(key, 0) + row["cost_cents"]
    return plan, remaining, supplier_totals


def canonical_fingerprint(data):
    canon = json.dumps(data, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def render_check(analyses, findings, totals, as_of, shareable, masks):
    v, _ = verdict(findings)
    lines = [f"Inventory gate as of {as_of}: {v} "
             f"({len(analyses)} items, "
             f"{sum(1 for f in findings if f['severity']=='breaking')} breaking, "
             f"{sum(1 for f in findings if f['severity']=='warning')} warnings)"]
    for a in sorted(analyses, key=lambda x: x["item"]["sku"]):
        m = item_metrics(a, shareable, masks)
        cover = "inf" if m["cover_days"] is None else f"{m['cover_days']:.1f}d"
        lines.append(
            f"- {m['sku']}: available {m['available']}, position "
            f"{m['inventory_position']}, cover {cover}, ROP {m['reorder_point']}, "
            f"order-up-to {m['order_up_to']}, recommended {m['recommended_qty']}")
    for f in masked_findings(findings, shareable, masks):
        tag = "BREAKING" if f["severity"] == "breaking" else "warning "
        where = f["sku"] or "policy"
        lines.append(f"[{tag}] {where} {f['code']}: {f['message']}")
    for cur, total in sorted(totals.items()):
        lines.append(f"Recommended order total {cur}: {total} cents")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("check", "plan", "fingerprint", "explain"):
        p = sub.add_parser(name)
        p.add_argument("file")
        p.add_argument("--as-of", default=None, help="YYYY-MM-DD (default today)")
        p.add_argument("--json", action="store_true")
        p.add_argument("--shareable", action="store_true",
                       help="mask sku/name/supplier/owner in output")
        if name == "check":
            p.add_argument("--fail-on-warning", action="store_true")
        if name == "explain":
            p.add_argument("sku")
    args = parser.parse_args(argv)
    try:
        as_of = parse_date(args.as_of, "--as-of") if args.as_of else date.today()
        data = load(args.file)
        if args.cmd == "fingerprint":
            # Validate first so a fingerprint never blesses malformed input.
            evaluate(data, as_of)
            fp = canonical_fingerprint(data)
            print(json.dumps({"fingerprint": fp}, allow_nan=False) if args.json else fp)
            return 0
        pol, analyses, findings, totals = evaluate(data, as_of)
        masks = mask_map(analyses)
        if args.cmd == "check":
            v, code = verdict(findings)
            if args.fail_on_warning and code == 2:
                code = 3
            if args.json:
                print(json.dumps({
                    "as_of": as_of.isoformat(), "verdict": v,
                    "items": [item_metrics(a, args.shareable, masks)
                              for a in sorted(analyses, key=lambda x: x["item"]["sku"])],
                    "findings": masked_findings(findings, args.shareable, masks),
                    "recommended_totals_cents": totals,
                }, indent=2, allow_nan=False))
            else:
                print(render_check(analyses, findings, totals, as_of,
                                   args.shareable, masks))
            return code
        if args.cmd == "plan":
            plan, remaining, supplier_totals = build_plan(
                analyses, pol, args.shareable, masks)
            v, code = verdict(findings)
            if args.json:
                print(json.dumps({
                    "as_of": as_of.isoformat(), "verdict": v, "plan": plan,
                    "budget_remaining_cents": remaining,
                    "supplier_totals": [
                        {"supplier": s, "currency": c, "cost_cents": t}
                        for (s, c), t in sorted(supplier_totals.items())],
                    "findings": masked_findings(findings, args.shareable, masks),
                }, indent=2, allow_nan=False))
            else:
                lines = [f"Purchase plan as of {as_of} (gate: {v}), "
                         "most urgent stockout first:"]
                if not plan:
                    lines.append("- nothing to order")
                for row in plan:
                    funded = {True: "funded", False: "UNFUNDED",
                              None: "no budget set"}[row["funded_within_budget"]]
                    lines.append(
                        f"- {row['sku']}: order {row['qty']} x "
                        f"{row['unit_cost_cents']} = {row['cost_cents']} cents "
                        f"{row['currency']} from {row['supplier'] or '(no supplier)'}; "
                        f"stockout {row['projected_stockout_date']}; {funded}")
                for cur, rem in sorted(remaining.items()):
                    lines.append(f"Budget remaining {cur}: {rem} cents")
                for (supplier, cur), total in sorted(supplier_totals.items()):
                    lines.append(f"Supplier total {supplier} {cur}: {total} cents")
                print("\n".join(lines))
            return code
        if args.cmd == "explain":
            match = [a for a in analyses if a["item"]["sku"].casefold() == args.sku.casefold()]
            if not match:
                fail(f"sku {args.sku!r} not found")
            a = match[0]
            item = a["item"]
            detail = {
                "sku": masks[item["sku"]] if args.shareable else item["sku"],
                "as_of": as_of.isoformat(),
                "service_level_percent": str(pol["service_level_percent"]),
                "z": round(a["z"], 4),
                "daily_demand_mean": str(item["daily_demand_mean"]),
                "daily_demand_stddev": str(item["daily_demand_stddev"]),
                "lead_time_days": a["lead"],
                "lead_time_stddev_days": str(item["lead_time_stddev_days"]),
                "review_period_days": a["review"],
                "formula_reorder_point": "ceil(mu*L + z*sqrt(L*sd^2 + mu^2*lead_sd^2))",
                "formula_order_up_to": "ceil(mu*(L+R) + z*sqrt((L+R)*sd^2 + mu^2*lead_sd^2))",
                "metrics": item_metrics(a, args.shareable, masks),
                "findings": masked_findings(
                    [f for f in findings if f["sku"] == item["sku"]],
                    args.shareable, masks),
            }
            if args.json:
                print(json.dumps(detail, indent=2, allow_nan=False))
            else:
                m = detail["metrics"]
                print(f"{detail['sku']} as of {as_of}: mu={detail['daily_demand_mean']}/day "
                      f"sd={detail['daily_demand_stddev']}, lead={a['lead']}d "
                      f"(sd {detail['lead_time_stddev_days']}), review={a['review']}d, "
                      f"z={detail['z']} at {detail['service_level_percent']}% service")
                print(f"ROP = {detail['formula_reorder_point']} = {m['reorder_point']}")
                print(f"Order-up-to = {detail['formula_order_up_to']} = {m['order_up_to']} "
                      f"(protection-period safety stock {m['safety_stock']}; "
                      f"ROP safety component {m['rop_safety_stock']})")
                print(f"Available {m['available']}, position {m['inventory_position']}, "
                      f"cover {m['cover_days']} days, stockout "
                      f"{m['projected_stockout_date']}, recommended {m['recommended_qty']}")
                for f in detail["findings"]:
                    print(f"[{f['severity']}] {f['code']}: {f['message']}")
            return 0
    except InputError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except OverflowError:
        print("error: numeric value out of supported range", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
