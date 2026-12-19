import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "inventory_guard.py")
AS_OF = "2026-12-19"


def base_item(**over):
    item = {
        "sku": "SKU-1", "name": "Widget", "supplier": "Acme", "owner": "ops",
        "currency": "USD", "unit_cost_cents": 1000, "on_hand": 200,
        "reserved": 20, "daily_demand_mean": 10, "daily_demand_stddev": 2,
        "demand_history_days": 60, "lead_time_days": 5,
        "lead_time_stddev_days": 1, "pack_size": 10, "min_order_qty": 50,
        "criticality": "normal", "last_sale_date": "2026-12-18",
    }
    item.update(over)
    return item


def run(data, *args):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump(data, fh)
        path = fh.name
    try:
        proc = subprocess.run(
            [sys.executable, SCRIPT, *args[:1], path, *args[1:],
             "--as-of", AS_OF],
            capture_output=True, text=True)
        return proc
    finally:
        os.unlink(path)


def check(data, *extra):
    proc = run(data, "check", "--json", *extra)
    payload = json.loads(proc.stdout) if proc.stdout.strip() else None
    return proc, payload


def codes(payload):
    return {f["code"] for f in payload["findings"]}


def wrap(items, policy=None):
    data = {"items": items}
    if policy is not None:
        data["policy"] = policy
    return data


class TestGate(unittest.TestCase):
    def test_healthy_passes(self):
        proc, payload = check(wrap([base_item()],
                                   {"budget_cents_by_currency": {"USD": 999999}}))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(payload["verdict"], "PASS")
        self.assertEqual(payload["findings"], [])

    def test_reorder_point_math(self):
        # mu=10 sd=2 L=5 lead_sd=1 z(95%)=1.6449
        # ROP=ceil(50+1.6449*sqrt(20+100))=ceil(68.02)=69
        # S=ceil(120+1.6449*sqrt(48+100))=ceil(140.01)=141
        _, payload = check(wrap([base_item()]))
        m = payload["items"][0]
        self.assertEqual(m["reorder_point"], 69)
        self.assertEqual(m["order_up_to"], 141)
        self.assertEqual(m["safety_stock"], 21)
        self.assertEqual(m["available"], 180)
        self.assertEqual(m["cover_days"], 18.0)

    def test_no_order_above_rop(self):
        _, payload = check(wrap([base_item()]))
        self.assertEqual(payload["items"][0]["recommended_qty"], 0)

    def test_reorder_now_warning_and_pack_rounding(self):
        # position 60 <= ROP 69; raw = 141-60 = 81 -> pack 10 -> 90
        proc, payload = check(wrap([base_item(on_hand=80)],
                                   {"budget_cents_by_currency": {"USD": 999999}}))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("reorder-now", codes(payload))
        self.assertEqual(payload["items"][0]["recommended_qty"], 90)

    def test_moq_applies(self):
        # position 68 <= 69, raw 73, MOQ 200 -> 200
        _, payload = check(wrap([base_item(on_hand=88, min_order_qty=200)],
                                {"budget_cents_by_currency": {"USD": 9999999}}))
        self.assertEqual(payload["items"][0]["recommended_qty"], 200)

    def test_high_criticality_reorder_breaks(self):
        proc, payload = check(wrap([base_item(on_hand=80, criticality="critical")],
                                   {"budget_cents_by_currency": {"USD": 999999}}))
        self.assertEqual(proc.returncode, 3)
        sev = {f["code"]: f["severity"] for f in payload["findings"]}
        self.assertEqual(sev["reorder-now"], "breaking")

    def test_out_of_stock_breaks(self):
        proc, payload = check(wrap([base_item(on_hand=20)],
                                   {"budget_cents_by_currency": {"USD": 999999}}))
        self.assertEqual(proc.returncode, 3)
        self.assertIn("out-of-stock", codes(payload))

    def test_stockout_within_lead_time(self):
        # available 30, cover 3d < lead 5d, position 30 <= ROP
        proc, payload = check(wrap([base_item(on_hand=50)],
                                   {"budget_cents_by_currency": {"USD": 999999}}))
        self.assertIn("stockout-within-lead-time", codes(payload))
        self.assertEqual(proc.returncode, 3)

    def test_incoming_before_stockout_prevents_gap_finding(self):
        item = base_item(on_hand=50, incoming=[{"qty": 500, "eta_date": "2026-12-21"}])
        _, payload = check(wrap([item], {"budget_cents_by_currency": {"USD": 999999}}))
        self.assertNotIn("stockout-within-lead-time", codes(payload))
        self.assertNotIn("stockout-before-incoming", codes(payload))

    def test_stockout_before_incoming(self):
        item = base_item(on_hand=50, incoming=[{"qty": 500, "eta_date": "2027-01-10"}])
        _, payload = check(wrap([item], {"budget_cents_by_currency": {"USD": 999999}}))
        self.assertIn("stockout-before-incoming", codes(payload))

    def test_second_delivery_gap_detected(self):
        # cover 3d, delivery day 2 adds 10 (1 more day), next delivery day 20
        item = base_item(on_hand=50, incoming=[
            {"qty": 10, "eta_date": "2026-12-21"},
            {"qty": 500, "eta_date": "2027-01-08"}])
        _, payload = check(wrap([item], {"budget_cents_by_currency": {"USD": 999999}}))
        self.assertIn("stockout-before-incoming", codes(payload))

    def test_overdue_incoming_warns_and_not_counted(self):
        item = base_item(incoming=[{"qty": 10, "eta_date": "2026-12-01"}])
        _, payload = check(wrap([item]))
        self.assertIn("overdue-incoming", codes(payload))
        # overdue units count in neither position nor exhaustion
        self.assertEqual(payload["items"][0]["inventory_position"], 180)
        self.assertEqual(payload["items"][0]["overdue_qty"], 10)
        self.assertEqual(payload["items"][0]["on_order"], 0)
        self.assertEqual(payload["items"][0]["projected_stockout_date"], "2027-01-06")

    def test_expired_stock_excluded_and_flagged(self):
        item = base_item(on_hand=200, lots=[
            {"lot_id": "A", "qty": 50, "expiry_date": "2026-12-01"},
            {"lot_id": "B", "qty": 150, "expiry_date": "2027-12-01"}])
        proc, payload = check(wrap([item]))
        self.assertIn("expired-stock", codes(payload))
        self.assertEqual(payload["items"][0]["available"], 130)
        self.assertEqual(proc.returncode, 3)  # 25% expired

    def test_small_expired_share_warns(self):
        item = base_item(on_hand=200, lots=[
            {"lot_id": "A", "qty": 5, "expiry_date": "2026-12-01"},
            {"lot_id": "B", "qty": 195, "expiry_date": "2027-12-01"}])
        _, payload = check(wrap([item]))
        sev = {f["code"]: f["severity"] for f in payload["findings"]}
        self.assertEqual(sev["expired-stock"], "warning")

    def test_fefo_waste_forecast(self):
        # 260 unreserved expiring in 6 days inclusive, mu=20 -> sellable 120
        item = base_item(on_hand=260, reserved=0, daily_demand_mean=20,
                         lots=[{"lot_id": "A", "qty": 260,
                                "expiry_date": "2026-12-24"}])
        _, payload = check(wrap([item]))
        self.assertEqual(payload["items"][0]["expiry_waste_qty"], 140.0)
        sev = {f["code"]: f["severity"] for f in payload["findings"]}
        self.assertEqual(sev["expiry-waste-forecast"], "breaking")

    def test_reserved_units_reduce_waste(self):
        item = base_item(on_hand=260, reserved=140, daily_demand_mean=20,
                         lots=[{"lot_id": "A", "qty": 260,
                                "expiry_date": "2026-12-24"}])
        _, payload = check(wrap([item]))
        self.assertEqual(payload["items"][0]["expiry_waste_qty"], 0.0)

    def test_fefo_earliest_lot_first(self):
        # lot A 100 expires tomorrow (2 days sellable at mu=10 -> 20),
        # lot B 100 far future: waste is 80 from A, not more.
        item = base_item(on_hand=200, reserved=0, lots=[
            {"lot_id": "B", "qty": 100, "expiry_date": "2027-12-01"},
            {"lot_id": "A", "qty": 100, "expiry_date": "2026-12-20"}])
        _, payload = check(wrap([item]))
        self.assertEqual(payload["items"][0]["expiry_waste_qty"], 80.0)

    def test_overstock_and_severe_overstock(self):
        _, payload = check(wrap([base_item(on_hand=1020)]))  # cover 100d
        self.assertIn("overstock", codes(payload))
        proc, payload = check(wrap([base_item(on_hand=3020)]))  # cover 300d
        self.assertIn("severe-overstock", codes(payload))
        self.assertEqual(proc.returncode, 3)

    def test_dead_stock_zero_demand(self):
        item = base_item(daily_demand_mean=0, daily_demand_stddev=0)
        _, payload = check(wrap([item]))
        self.assertIn("dead-stock", codes(payload))
        self.assertIsNone(payload["items"][0]["cover_days"])
        self.assertEqual(payload["items"][0]["recommended_qty"], 0)

    def test_no_recent_sale(self):
        _, payload = check(wrap([base_item(last_sale_date="2026-01-01")]))
        self.assertIn("no-recent-sale", codes(payload))

    def test_discontinued_incoming_breaks(self):
        item = base_item(status="discontinued",
                         incoming=[{"qty": 10, "eta_date": "2027-01-01"}])
        proc, payload = check(wrap([item]))
        self.assertIn("discontinued-still-incoming", codes(payload))
        self.assertEqual(proc.returncode, 3)
        self.assertEqual(payload["items"][0]["recommended_qty"], 0)

    def test_thin_and_zero_history(self):
        _, payload = check(wrap([base_item(demand_history_days=5)]))
        self.assertIn("thin-demand-history", codes(payload))
        proc, payload = check(wrap([base_item(demand_history_days=0)]))
        self.assertIn("no-demand-history", codes(payload))
        self.assertEqual(proc.returncode, 3)

    def test_volatile_demand_and_lead(self):
        item = base_item(daily_demand_stddev=15, lead_time_stddev_days=9)
        _, payload = check(wrap([item]))
        self.assertIn("volatile-demand", codes(payload))
        self.assertIn("volatile-lead-time", codes(payload))

    def test_ownerless_critical(self):
        item = base_item(criticality="critical")
        del item["owner"]
        proc, payload = check(wrap([item]))
        self.assertIn("ownerless-critical-item", codes(payload))
        self.assertEqual(proc.returncode, 3)

    def test_budget_exceeded_and_missing(self):
        item = base_item(on_hand=80)  # order 90 x 1000 = 90000
        proc, payload = check(wrap([item],
                                   {"budget_cents_by_currency": {"USD": 1000}}))
        self.assertIn("order-budget-exceeded", codes(payload))
        self.assertEqual(proc.returncode, 3)
        _, payload = check(wrap([item]))
        self.assertIn("no-budget-for-currency", codes(payload))

    def test_budget_nearly_full(self):
        item = base_item(on_hand=80)
        _, payload = check(wrap([item],
                                {"budget_cents_by_currency": {"USD": 95000}}))
        self.assertIn("order-budget-nearly-full", codes(payload))

    def test_max_stock_caps_order(self):
        # position 60, max 100, pack 10 -> room 40 < MOQ 50: the
        # supplier would reject it, so recommend nothing and break.
        item = base_item(on_hand=80, max_stock=100)
        proc, payload = check(wrap([item],
                                   {"budget_cents_by_currency": {"USD": 999999}}))
        self.assertEqual(payload["items"][0]["recommended_qty"], 0)
        self.assertIn("max-stock-blocks-order", codes(payload))
        self.assertEqual(proc.returncode, 3)

    def test_max_stock_caps_above_moq(self):
        # position 60, max 130 -> room 70 >= MOQ 50, capped order 70
        item = base_item(on_hand=80, max_stock=130)
        _, payload = check(wrap([item],
                                {"budget_cents_by_currency": {"USD": 999999}}))
        self.assertEqual(payload["items"][0]["recommended_qty"], 70)
        self.assertIn("order-capped-by-max-stock", codes(payload))

    def test_max_stock_below_order_up_to_warns(self):
        item = base_item(on_hand=120, max_stock=130)  # position 100 <= cap, S=141 > cap
        _, payload = check(wrap([item]))
        self.assertIn("order-up-to-exceeds-max-stock", codes(payload))

    def test_position_exceeds_max_stock_breaks(self):
        item = base_item(max_stock=100)  # position 180 > cap 100
        proc, payload = check(wrap([item]))
        self.assertIn("position-exceeds-max-stock", codes(payload))
        self.assertEqual(proc.returncode, 3)

    def test_policy_weakened(self):
        _, payload = check(wrap([base_item()],
                                {"service_level_percent": 80,
                                 "max_cover_days": 365}))
        weakened = [f for f in payload["findings"]
                    if f["code"] == "policy-weakened"]
        self.assertEqual(len(weakened), 2)

    def test_service_level_changes_rop(self):
        _, low = check(wrap([base_item()], {"service_level_percent": 80}))
        _, high = check(wrap([base_item()], {"service_level_percent": 99}))
        self.assertLess(low["items"][0]["reorder_point"],
                        high["items"][0]["reorder_point"])

    def test_zero_unit_cost_warns(self):
        _, payload = check(wrap([base_item(unit_cost_cents=0)]))
        self.assertIn("zero-unit-cost", codes(payload))

    def test_reserved_plus_expired_exceeds(self):
        item = base_item(on_hand=100, reserved=80, lots=[
            {"lot_id": "A", "qty": 50, "expiry_date": "2026-12-01"},
            {"lot_id": "B", "qty": 50, "expiry_date": "2027-12-01"}])
        proc, payload = check(wrap([item]))
        self.assertIn("reserved-plus-expired-exceeds-stock", codes(payload))
        self.assertEqual(payload["items"][0]["available"], 0)
        self.assertEqual(proc.returncode, 3)

    def test_fail_on_warning(self):
        proc = run(wrap([base_item(demand_history_days=5)]),
                   "check", "--fail-on-warning")
        self.assertEqual(proc.returncode, 3)


class TestPlanExplainShareable(unittest.TestCase):
    def test_plan_priority_and_budget_allocation(self):
        urgent = base_item(sku="URGENT", on_hand=50, unit_cost_cents=100)
        later = base_item(sku="LATER", on_hand=80, unit_cost_cents=100)
        data = wrap([later, urgent],
                    {"budget_cents_by_currency": {"USD": 10000}})
        proc = run(data, "plan", "--json")
        payload = json.loads(proc.stdout)
        self.assertEqual([r["sku"] for r in payload["plan"]],
                         ["URGENT", "LATER"])
        # URGENT: position 30, raw 111 -> 120 units x100 = 12000 > budget
        self.assertFalse(payload["plan"][0]["funded_within_budget"])
        # LATER: 90 x 100 = 9000 fits the untouched budget
        self.assertTrue(payload["plan"][1]["funded_within_budget"])
        self.assertEqual(payload["budget_remaining_cents"]["USD"], 1000)

    def test_plan_empty(self):
        proc = run(wrap([base_item()]), "plan")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("nothing to order", proc.stdout)

    def test_explain(self):
        proc = run(wrap([base_item()]), "explain", "SKU-1")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("ROP", proc.stdout)
        self.assertIn("69", proc.stdout)

    def test_explain_unknown_sku(self):
        proc = run(wrap([base_item()]), "explain", "NOPE")
        self.assertEqual(proc.returncode, 1)

    def test_shareable_masks_identifiers(self):
        item = base_item(on_hand=80)
        proc, payload = check(wrap([item],
                                   {"budget_cents_by_currency": {"USD": 999999}}),
                              "--shareable")
        blob = json.dumps(payload)
        self.assertNotIn("SKU-1", blob)
        self.assertNotIn("Acme", blob)
        self.assertNotIn("Widget", blob)
        self.assertIn("item-001", blob)

    def test_fingerprint_stable_and_sensitive(self):
        data = wrap([base_item()])
        a = run(data, "fingerprint").stdout.strip()
        b = run(copy.deepcopy(data), "fingerprint").stdout.strip()
        changed = wrap([base_item(on_hand=201)])
        c = run(changed, "fingerprint").stdout.strip()
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertEqual(len(a), 64)


class TestReviewerRegressions(unittest.TestCase):
    def test_overdue_delivery_does_not_suppress_order(self):
        item = base_item(on_hand=30, reserved=20, lead_time_days=14,
                         incoming=[{"qty": 1000, "eta_date": "2026-12-18"}])
        proc, payload = check(wrap([item],
                                   {"budget_cents_by_currency": {"USD": 99999999}}))
        self.assertEqual(proc.returncode, 3)
        self.assertIn("stockout-within-lead-time", codes(payload))
        self.assertGreater(payload["items"][0]["recommended_qty"], 0)
        self.assertNotIn("overstock", codes(payload))

    def test_far_future_delivery_still_gets_bridge_order(self):
        item = base_item(on_hand=30, reserved=20,
                         incoming=[{"qty": 10000, "eta_date": "2027-01-18"}])
        proc, payload = check(wrap([item],
                                   {"budget_cents_by_currency": {"USD": 99999999}}))
        self.assertEqual(proc.returncode, 3)
        self.assertIn("stockout-before-incoming", codes(payload))
        self.assertIn("expedite-bridge-order", codes(payload))
        # gap: exhaustion day 1, delivery day 30, mu=10 -> bridge 290
        self.assertEqual(payload["items"][0]["recommended_qty"], 290)

    def test_reorder_before_next_review(self):
        # mu=10 sd=0 L=5 R=7 -> ROP 50, S 120; position 51 empties in
        # 5.1 days, before the next weekly review.
        item = base_item(on_hand=71, daily_demand_stddev=0,
                         lead_time_stddev_days=0)
        proc, payload = check(wrap([item],
                                   {"budget_cents_by_currency": {"USD": 999999}}))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("reorder-before-next-review", codes(payload))
        self.assertEqual(payload["items"][0]["recommended_qty"], 70)

    def test_slack_before_delivery_warns(self):
        # available 95, mu=10 -> empties day 9.5; delivery day 9 (+5)
        item = base_item(on_hand=115, incoming=[
            {"qty": 5, "eta_date": "2026-12-28"}])
        _, payload = check(wrap([item],
                                {"budget_cents_by_currency": {"USD": 999999}}))
        self.assertIn("incoming-arrives-at-stockout", codes(payload))

    def test_long_review_period_weakens_policy(self):
        item = base_item(on_hand=80, review_period_days=365)
        _, payload = check(wrap([item],
                                {"budget_cents_by_currency": {"USD": 99999999}}))
        self.assertIn("policy-weakened", codes(payload))
        self.assertIn("recommended-order-exceeds-cover-cap", codes(payload))

    def test_delivery_today_is_warning_not_breaking(self):
        item = base_item(on_hand=20, incoming=[
            {"qty": 500, "eta_date": "2026-12-19"}])
        proc, payload = check(wrap([item],
                                   {"budget_cents_by_currency": {"USD": 999999}}))
        self.assertIn("out-of-stock-delivery-today", codes(payload))
        self.assertNotIn("out-of-stock", codes(payload))

    def test_huge_numbers_fail_cleanly(self):
        proc, _ = check(wrap([base_item(daily_demand_mean=1e308)]))
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)

    def test_explain_case_insensitive(self):
        proc = run(wrap([base_item()]), "explain", "sku-1")
        self.assertEqual(proc.returncode, 0)


class TestRound2Regressions(unittest.TestCase):
    def test_zero_cost_order_without_budget_no_crash(self):
        item = base_item(on_hand=80, unit_cost_cents=0)
        proc, payload = check(wrap([item]))  # no budget set
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("reorder-now", codes(payload))
        self.assertIn("zero-unit-cost", codes(payload))
        self.assertNotIn("Traceback", proc.stderr)

    def test_delivery_after_review_no_spurious_order(self):
        # avail 100, mu 10 sd 0 L 5 R 7: ROP 50 S 120; 1000 units day 8
        item = base_item(on_hand=120, daily_demand_stddev=0,
                         lead_time_stddev_days=0,
                         incoming=[{"qty": 1000, "eta_date": "2026-12-27"}])
        proc, payload = check(wrap([item],
                                   {"budget_cents_by_currency": {"USD": 999999}}))
        self.assertEqual(payload["items"][0]["recommended_qty"], 0)
        self.assertNotIn("reorder-before-next-review", codes(payload))

    def test_tiny_delivery_today_still_breaks(self):
        item = base_item(on_hand=20, incoming=[
            {"qty": 1, "eta_date": "2026-12-19"}])
        proc, payload = check(wrap([item],
                                   {"budget_cents_by_currency": {"USD": 999999}}))
        self.assertEqual(proc.returncode, 3)
        self.assertIn("out-of-stock", codes(payload))

    def test_implausibly_small_demand_rejected(self):
        proc, _ = check(wrap([base_item(daily_demand_mean=1e-320)]))
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)

    def test_zero_mean_positive_stddev_warns(self):
        item = base_item(on_hand=0, reserved=0, daily_demand_mean=0,
                         daily_demand_stddev=5, demand_history_days=0)
        proc, payload = check(wrap([item]))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("inconsistent-demand-data", codes(payload))

    def test_item_periods_capped(self):
        proc, _ = check(wrap([base_item(review_period_days=10 ** 12)]))
        self.assertEqual(proc.returncode, 1)
        proc, _ = check(wrap([base_item(lead_time_days=10 ** 12)]))
        self.assertEqual(proc.returncode, 1)

    def test_policy_sentinel_not_accepted(self):
        proc, _ = check({"policy": "__absent__", "items": [base_item()]})
        self.assertEqual(proc.returncode, 1)


class TestValidation(unittest.TestCase):
    def assert_input_error(self, data):
        proc, _ = check(data)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)

    def test_unknown_keys(self):
        self.assert_input_error(wrap([base_item(extra=1)]))
        self.assert_input_error({"items": [base_item()], "bogus": 1})
        self.assert_input_error(wrap([base_item()], {"bogus": 1}))

    def test_missing_required(self):
        item = base_item()
        del item["on_hand"]
        self.assert_input_error(wrap([item]))

    def test_duplicate_sku_case_insensitive(self):
        self.assert_input_error(wrap([base_item(sku="ABC"),
                                      base_item(sku="abc")]))

    def test_reserved_over_on_hand(self):
        self.assert_input_error(wrap([base_item(on_hand=10, reserved=11)]))

    def test_lots_must_sum_to_on_hand(self):
        item = base_item(on_hand=100, lots=[
            {"lot_id": "A", "qty": 90, "expiry_date": "2027-01-01"}])
        self.assert_input_error(wrap([item]))

    def test_duplicate_lot_id(self):
        item = base_item(on_hand=100, lots=[
            {"lot_id": "A", "qty": 50, "expiry_date": "2027-01-01"},
            {"lot_id": "a", "qty": 50, "expiry_date": "2027-02-01"}])
        self.assert_input_error(wrap([item]))

    def test_bool_is_not_int(self):
        self.assert_input_error(wrap([base_item(on_hand=True)]))

    def test_negative_and_bad_values(self):
        self.assert_input_error(wrap([base_item(daily_demand_mean=-1)]))
        self.assert_input_error(wrap([base_item(currency="usd")]))
        self.assert_input_error(wrap([base_item(criticality="urgent")]))
        self.assert_input_error(wrap([base_item(status="paused")]))
        self.assert_input_error(wrap([base_item(last_sale_date="2027-01-01")]))
        self.assert_input_error(wrap([base_item(pack_size=0)]))

    def test_bad_policy(self):
        self.assert_input_error(wrap([base_item()],
                                     {"service_level_percent": 100}))
        self.assert_input_error(wrap([base_item()],
                                     {"service_level_percent": 50}))
        self.assert_input_error(wrap([base_item()],
                                     {"expiry_waste_warn_percent": 30,
                                      "expiry_waste_break_percent": 20}))
        self.assert_input_error(wrap([base_item()],
                                     {"budget_cents_by_currency": {"USD": -5}}))

    def test_empty_items(self):
        self.assert_input_error({"items": []})

    def test_incoming_shape(self):
        self.assert_input_error(wrap([base_item(
            incoming=[{"qty": 0, "eta_date": "2027-01-01"}])]))
        self.assert_input_error(wrap([base_item(
            incoming=[{"qty": 5}])]))

    def test_examples(self):
        healthy = os.path.join(ROOT, "examples", "inventory-healthy.json")
        risk = os.path.join(ROOT, "examples", "inventory-at-risk.json")
        for path, expected in ((healthy, 0), (risk, 3)):
            proc = subprocess.run([sys.executable, SCRIPT, "check", path,
                                   "--as-of", AS_OF],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
