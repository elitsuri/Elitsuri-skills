import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from portfolio_analyzer import (  # noqa: E402
    commission_drag,
    concentration,
    size_trade,
    trim_to_weight,
)

POSITIONS = [
    {"ticker": "AAA", "value": 6000, "pnl_pct": -2.0},
    {"ticker": "BBB", "value": 3000, "pnl_pct": 5.0},
    {"ticker": "CCC", "value": 800, "pnl_pct": -30.0},
    {"ticker": "DDD", "value": 200, "pnl_pct": -60.0},
]


def test_concentration_weights_and_top_two():
    report = concentration(POSITIONS)
    assert report["portfolio_total"] == 10000
    assert report["largest_pct"] == 60.0
    assert report["top_two_pct"] == 90.0
    assert [r["ticker"] for r in report["positions"]] == ["AAA", "BBB", "CCC", "DDD"]


def test_concentration_includes_free_cash_in_denominator():
    report = concentration(POSITIONS, free_cash=10000)
    assert report["portfolio_total"] == 20000
    assert report["largest_pct"] == 30.0
    assert report["top_two_invested_pct"] == 90.0


def test_size_trade_includes_minimum_commission():
    result = size_trade(budget=250, price=11.50, min_commission=24)
    assert result["shares"] == 19
    assert result["gross"] == 218.50
    assert result["total"] == 242.50
    assert result["minimum_only"] is True
    assert result["fits"] is True


def test_size_trade_applies_percentage_rate_above_minimum():
    result = size_trade(budget=10000, price=100, min_commission=24,
                        commission_rate=0.01)
    assert result["commission"] > 24
    assert result["total"] <= 10000
    assert result["minimum_only"] is False


def test_size_trade_refuses_budget_below_commission():
    result = size_trade(budget=20, price=10, min_commission=24)
    assert result["shares"] == 0
    assert result["fits"] is False


def test_size_trade_rejects_non_finite_input():
    try:
        size_trade(budget=float("inf"), price=10, min_commission=24)
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_commission_drag_flags_tiny_position():
    assert commission_drag(200, 24) == 12.0


def test_trim_to_weight():
    result = trim_to_weight(POSITIONS, "AAA", target_pct=40)
    assert result["current_pct"] == 60.0
    assert result["sell_value"] == 2000.0


def test_trim_counts_free_cash_and_never_oversells():
    result = trim_to_weight(POSITIONS, "AAA", target_pct=0, free_cash=5000)
    assert result["sell_value"] == 6000.0


def test_trim_rejects_out_of_range_target():
    for bad in (-10, 150):
        try:
            trim_to_weight(POSITIONS, "AAA", target_pct=bad)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {bad}")


def test_trim_unknown_ticker_raises():
    try:
        trim_to_weight(POSITIONS, "ZZZ", target_pct=10)
    except ValueError:
        return
    raise AssertionError("expected ValueError")


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(name, "ok")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(name, "FAILED:", exc)
    raise SystemExit(1 if failures else 0)
