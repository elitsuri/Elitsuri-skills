#!/usr/bin/env python3
"""Deterministic automation-opportunity scorer. JSON in, JSON out. Stdlib only."""
import json, sys

PAIN = {0, 0.5, 1, 2}

def score(p: dict) -> dict:
    required = ["frequency_per_month","minutes_each","hourly_cost_ils","error_rate",
                "pain_multiplier","readiness","setup_cost_ils",
                "monthly_maintenance_ils","monthly_tool_cost_ils"]
    missing = [k for k in required if k not in p]
    if missing: raise ValueError(f"missing required fields: {', '.join(missing)}")
    freq = float(p["frequency_per_month"]); mins = float(p["minutes_each"])
    hourly = float(p["hourly_cost_ils"]); err = float(p["error_rate"])
    pain = float(p["pain_multiplier"]); setup = float(p["setup_cost_ils"])
    maint = float(p["monthly_maintenance_ils"]); tools = float(p["monthly_tool_cost_ils"])
    readiness = p["readiness"]
    if min(freq, mins, hourly, setup, maint, tools) < 0: raise ValueError("negative input")
    if not 0 <= err <= 1: raise ValueError("error_rate must be 0..1")
    if pain not in PAIN: raise ValueError("pain_multiplier must be 0, 0.5, 1 or 2")
    if readiness not in {"low", "medium", "high"}: raise ValueError("readiness low/medium/high")
    hours = freq * mins / 60
    gross = hours * hourly * (1 + err * pain)
    net_low = round(0.60 * gross - maint - tools, 2)
    net_high = round(0.90 * gross - maint - tools, 2)
    payback_best = round(setup / net_high, 2) if net_high > 0 else None
    payback_worst = round(setup / net_low, 2) if net_low > 0 else None
    if net_high <= 0 or (payback_best is not None and payback_best > 6):
        band = "not_worth_it"
    elif payback_best is not None and payback_best <= 3 and pain >= 1 and readiness != "low":
        band = "do_now"
    else:
        band = "later"  # includes low-readiness: pilot first
    return {"name": p.get("name", ""), "monthly_hours": round(hours, 2),
            "gross_value_ils": round(gross, 2), "net_monthly_range_ils": [net_low, net_high],
            "payback_months_range": [payback_best, payback_worst],
            "readiness": readiness, "band": band,
            "assumptions": "capture 60%-90% of gross; maintenance and tool costs deducted"}

def main() -> int:
    data = json.load(open(sys.argv[1], encoding="utf-8")) if len(sys.argv) > 1 else json.load(sys.stdin)
    items = data if isinstance(data, list) else [data]
    print(json.dumps([score(i) for i in items], ensure_ascii=False, indent=2))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
