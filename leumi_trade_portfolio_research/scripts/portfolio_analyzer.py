#!/usr/bin/env python3
"""Concentration, commission-drag and sizing calculator for a stock portfolio.

Reads a JSON snapshot with fictional or user-supplied positions and prints
plain figures an agent can quote. It never places trades, never fetches
prices and never connects to a broker: every number comes from the snapshot
or the command line.

Weight definition: a position weight is its value divided by the whole
portfolio, meaning invested value plus free cash. Sale proceeds stay in
the portfolio as cash, so that denominator does not change during a trim.
"""
import argparse
import json
import math
import sys
from datetime import datetime, timezone


def _finite_number(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a number")
    if not math.isfinite(value):
        raise ValueError(f"{field} must be finite")
    return float(value)


def load_snapshot(path):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    positions = data.get("positions", [])
    if not positions:
        raise ValueError("snapshot has no positions")
    seen = set()
    for pos in positions:
        ticker = pos.get("ticker")
        if not ticker or not isinstance(ticker, str):
            raise ValueError("every position needs a ticker")
        if ticker in seen:
            raise ValueError(f"duplicate ticker {ticker}")
        seen.add(ticker)
        if _finite_number(pos.get("value"), f"value for {ticker}") < 0:
            raise ValueError(f"negative value for {ticker}")
    free_cash = _finite_number(data.get("free_cash", 0), "free_cash")
    if free_cash < 0:
        raise ValueError("free_cash must not be negative")
    data["free_cash"] = free_cash
    return data


def concentration(positions, free_cash=0.0):
    free_cash = _finite_number(free_cash, "free_cash")
    if free_cash < 0:
        raise ValueError("free_cash must not be negative")
    invested_total = sum(_finite_number(p["value"], "value") for p in positions)
    portfolio_total = invested_total + free_cash
    if portfolio_total <= 0:
        raise ValueError("portfolio total must be positive")
    ranked = sorted(positions, key=lambda p: p["value"], reverse=True)
    rows = [
        {"ticker": p["ticker"], "value": p["value"],
         "weight_pct": round(100.0 * p["value"] / portfolio_total, 2),
         "invested_weight_pct": (
             round(100.0 * p["value"] / invested_total, 2)
             if invested_total > 0 else 0.0),
         "pnl_pct": p.get("pnl_pct")}
        for p in ranked
    ]
    return {
        "invested_total": round(invested_total, 2),
        "free_cash": round(free_cash, 2),
        "portfolio_total": round(portfolio_total, 2),
        "positions": rows,
        "largest_pct": rows[0]["weight_pct"],
        "top_two_pct": round(sum(r["weight_pct"] for r in rows[:2]), 2),
        "top_two_invested_pct": round(
            sum(r["invested_weight_pct"] for r in rows[:2]), 2),
    }


def commission_drag(position_value, min_commission):
    """Minimum commission as a percentage of a position, in the same currency."""
    position_value = _finite_number(position_value, "position_value")
    min_commission = _finite_number(min_commission, "min_commission")
    if position_value <= 0:
        raise ValueError("position value must be positive")
    return round(100.0 * min_commission / position_value, 2)


def size_trade(budget, price, min_commission, commission_rate=0.0):
    """Whole shares affordable inside budget including commission.

    Commission is max(minimum, rate * gross). With no rate supplied the
    result is flagged minimum_only, because a large trade may cost more.
    """
    budget = _finite_number(budget, "budget")
    price = _finite_number(price, "price")
    min_commission = _finite_number(min_commission, "min_commission")
    commission_rate = _finite_number(commission_rate, "commission_rate")
    if price <= 0 or budget <= 0 or min_commission < 0 or commission_rate < 0:
        raise ValueError("budget and price must be positive, commission not negative")
    if budget <= min_commission:
        return {"shares": 0, "gross": 0.0, "commission": min_commission,
                "total": min_commission, "commission_pct": None,
                "minimum_only": commission_rate == 0, "fits": False}
    shares = math.floor((budget - min_commission) / price)
    while shares > 0:
        gross = round(shares * price, 2)
        commission = round(max(min_commission, commission_rate * gross), 2)
        if gross + commission <= budget:
            break
        shares -= 1
    gross = round(shares * price, 2)
    commission = round(max(min_commission, commission_rate * gross), 2) if shares else min_commission
    total = round(gross + commission, 2)
    return {
        "shares": shares,
        "gross": gross,
        "commission": commission,
        "total": total,
        "commission_pct": round(100.0 * commission / gross, 2) if gross else None,
        "minimum_only": commission_rate == 0,
        "fits": shares > 0 and total <= budget,
    }


def trim_to_weight(positions, ticker, target_pct, free_cash=0.0,
                   min_commission_same_currency=0.0):
    """Value to sell so ticker reaches target_pct of the whole portfolio.

    The denominator is invested value plus free cash, and sale proceeds
    remain in the portfolio as cash, so it stays constant during the trim.
    """
    target_pct = _finite_number(target_pct, "target_pct")
    if not 0 <= target_pct <= 100:
        raise ValueError("target_pct must be between 0 and 100")
    report = concentration(positions, free_cash=free_cash)
    row = next((r for r in report["positions"] if r["ticker"] == ticker), None)
    if row is None:
        raise ValueError(f"ticker {ticker} not in snapshot")
    target_value = report["portfolio_total"] * target_pct / 100.0
    sell_value = round(min(row["value"], max(0.0, row["value"] - target_value)), 2)
    return {
        "ticker": ticker,
        "current_pct": row["weight_pct"],
        "target_pct": target_pct,
        "portfolio_total": report["portfolio_total"],
        "sell_value": sell_value,
        "commission_drag_pct": (
            commission_drag(sell_value, min_commission_same_currency)
            if sell_value > 0 and min_commission_same_currency > 0 else None
        ),
    }


def snapshot_age(as_of):
    """Age in hours and a stale flag for an ISO timestamp, or Nones."""
    if not as_of:
        return None, True
    try:
        stamp = datetime.fromisoformat(str(as_of).replace("Z", "+00:00"))
    except ValueError:
        return None, True
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    age_hours = round((datetime.now(timezone.utc) - stamp).total_seconds() / 3600, 1)
    return age_hours, age_hours > 24


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", help="JSON snapshot path (report and trim)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("report", help="concentration report")
    size = sub.add_parser("size", help="size a buy inside a USD budget")
    size.add_argument("--budget-usd", type=float, required=True)
    size.add_argument("--price-usd", type=float, required=True)
    size.add_argument("--min-commission-usd", type=float, required=True)
    size.add_argument("--commission-rate", type=float, default=0.0,
                      help="commission as a fraction of gross, if known")
    trim = sub.add_parser("trim", help="value to sell to reach a target weight")
    trim.add_argument("--ticker", required=True)
    trim.add_argument("--target-pct", type=float, required=True)
    trim.add_argument("--min-commission", type=float, default=0.0,
                      help="minimum commission in the snapshot currency")
    args = parser.parse_args(argv)

    try:
        if args.command == "size":
            result = size_trade(args.budget_usd, args.price_usd,
                                args.min_commission_usd, args.commission_rate)
        else:
            if not args.snapshot:
                parser.error(f"--snapshot is required for {args.command}")
            data = load_snapshot(args.snapshot)
            if args.command == "report":
                result = concentration(data["positions"],
                                       free_cash=data["free_cash"])
                result["currency"] = data.get("currency")
                result["as_of"] = data.get("as_of")
                age_hours, stale = snapshot_age(data.get("as_of"))
                result["snapshot_age_hours"] = age_hours
                result["snapshot_stale"] = stale
            else:
                result = trim_to_weight(
                    data["positions"], args.ticker, args.target_pct,
                    free_cash=data["free_cash"],
                    min_commission_same_currency=args.min_commission)
                result["currency"] = data.get("currency")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
