import copy
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "discount_guard", ROOT / "scripts" / "discount_guard.py")
dg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dg)


def base():
    return {
        "schema_version": 1, "as_of": "2026-12-20",
        "price_book_updated_at": "2026-12-19",
        "products": [{"id": "prod-a", "cost_cents": 4000,
                      "cost_currency": "USD",
                      "prices": [{"channel": "web", "currency": "USD",
                                  "list_price_cents": 10000}]}],
        "promotions": [],
        "quotes": [{"id": "quote-1", "customer_id": "cust-a",
                    "date": "2026-12-19", "channel": "web",
                    "currency": "USD", "requester_id": "rep-1",
                    "lines": [{"product_id": "prod-a", "quantity": 1,
                               "promotion_ids": []}]}],
        "policy": {}, "waivers": [],
    }


def audit(data):
    return dg.audit(dg.validate(copy.deepcopy(data)))


def codes(result):
    return [f.code for f in result["findings"]]


def promo(pid="promo-1", kind="percent", **kw):
    p = {"id": pid, "kind": kind, "starts_on": "2026-01-01",
         "ends_on": "2027-12-31", "stackable": True}
    if kind == "percent":
        p["value_bps"] = kw.pop("value_bps", 1000)
    else:
        p["amount_cents"] = kw.pop("amount_cents", 500)
        p["currency"] = kw.pop("currency", "USD")
    p.update(kw)
    return p


def with_promo(data, p, declared=None):
    data["promotions"] = [p]
    data["quotes"][0]["lines"][0]["promotion_ids"] = [p["id"]]
    if declared is not None:
        data["quotes"][0]["lines"][0][
            "declared_effective_unit_price_cents"] = declared
    return data


def approve(data, approver="mgr-1", approved="2026-12-18",
            expires="2027-01-31"):
    data["quotes"][0]["approval"] = {
        "approver_id": approver, "approved_on": approved,
        "expires_on": expires}
    return data


class TestHealthyAndVerdicts(unittest.TestCase):
    def test_base_passes(self):
        r = audit(base())
        self.assertEqual(r["verdict"], "PASS")
        self.assertEqual(r["findings"], [])

    def test_healthy_example_passes(self):
        model = dg.load_export(str(ROOT / "examples/price-book-healthy.json"))
        r = dg.audit(model)
        self.assertEqual(r["verdict"], "PASS")
        usd = [b for b in r["per_currency"] if b["currency"] == "USD"][0]
        self.assertEqual(usd["effective_total_cents"], 81000)
        self.assertEqual(usd["discount_bps"], 1900)

    def test_unhealthy_example_fails_with_expected_codes(self):
        model = dg.load_export(str(ROOT / "examples/price-book-unhealthy.json"))
        r = dg.audit(model)
        self.assertEqual(r["verdict"], "FAIL")
        for code in ("below-cost", "self-approval", "policy-weakening",
                     "promo-expired", "promo-not-stackable",
                     "promo-redemptions-exceeded", "tax-inconsistent",
                     "tier-price-increase", "channel-parity",
                     "stale-price-book", "effective-price-mismatch"):
            self.assertIn(code, codes(r), code)
        # 20 unwaived FAIL + 5 warnings = 25 findings (includes the two
        # product-level below-cost tier prices and the list->first-tier
        # cliff; see examples/walkthrough.md).
        self.assertEqual(r["counts"]["unwaived_fail"], 20)
        self.assertEqual(r["counts"]["warnings"], 5)
        self.assertEqual(r["counts"]["findings"], 25)

    def test_template_passes_cleanly(self):
        model = dg.load_export(str(ROOT / "templates/price-book-template.json"))
        self.assertEqual(dg.audit(model)["verdict"], "PASS")

    def test_empty_export_warns_never_passes(self):
        d = base(); d["products"] = []; d["quotes"] = []
        r = audit(d)
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")
        self.assertIn("empty-export", codes(r))

    def test_currencies_never_summed(self):
        d = base()
        d["products"].append({"id": "prod-b", "cost_cents": 100,
                              "cost_currency": "EUR",
                              "prices": [{"channel": "web", "currency": "EUR",
                                          "list_price_cents": 5000}]})
        d["quotes"].append({"id": "quote-2", "customer_id": "cust-b",
                            "date": "2026-12-19", "channel": "web",
                            "currency": "EUR", "requester_id": "rep-1",
                            "lines": [{"product_id": "prod-b", "quantity": 1,
                                       "promotion_ids": []}]})
        r = audit(d)
        self.assertEqual([b["currency"] for b in r["per_currency"]],
                         ["EUR", "USD"])
        self.assertEqual(r["per_currency"][0]["list_total_cents"], 5000)
        self.assertEqual(r["per_currency"][1]["list_total_cents"], 10000)


class TestPricingMath(unittest.TestCase):
    def price(self, tiers=None, lst=10000):
        return {"channel": "web", "currency": "USD",
                "list_price_cents": lst, "tiers": tiers or []}

    def test_percent_floor_per_step_one_cent(self):
        # 9999 * 1000bps = 999.9 -> floor 999 -> 9000
        p = {"kind": "percent", "value_bps": 1000}
        self.assertEqual(
            dg.effective_unit_price(self.price(lst=9999), 1, [p], "USD"), 9000)

    def test_stacking_order_percent_then_fixed(self):
        promos = [{"kind": "fixed", "amount_cents": 1000, "currency": "USD"},
                  {"kind": "percent", "value_bps": 1000}]
        # percent first regardless of declared mix: 10000-1000-1000=8000
        self.assertEqual(
            dg.effective_unit_price(self.price(), 1, promos, "USD"), 8000)

    def test_percent_order_matters_with_floor(self):
        promos = [{"kind": "percent", "value_bps": 3333},
                  {"kind": "percent", "value_bps": 3333}]
        # 10001-3333=6668; 6668*3333//10000=2222; 6668-2222=4446
        self.assertEqual(
            dg.effective_unit_price(self.price(lst=10001), 1, promos, "USD"),
            4446)

    def test_fixed_floors_at_zero(self):
        p = {"kind": "fixed", "amount_cents": 99999, "currency": "USD"}
        self.assertEqual(
            dg.effective_unit_price(self.price(), 1, [p], "USD"), 0)

    def test_fixed_other_currency_not_applied(self):
        p = {"kind": "fixed", "amount_cents": 500, "currency": "EUR"}
        self.assertEqual(
            dg.effective_unit_price(self.price(), 1, [p], "USD"), 10000)

    def test_tier_selection_boundary(self):
        tiers = [{"min_qty": 1, "unit_price_cents": 10000},
                 {"min_qty": 10, "unit_price_cents": 9000}]
        self.assertEqual(dg.tier_unit_price(self.price(tiers), 9), 10000)
        self.assertEqual(dg.tier_unit_price(self.price(tiers), 10), 9000)
        self.assertEqual(dg.tier_unit_price(self.price(tiers), 500), 9000)

    def test_tier_below_first_falls_back_to_list(self):
        tiers = [{"min_qty": 5, "unit_price_cents": 7000}]
        self.assertEqual(dg.tier_unit_price(self.price(tiers), 3), 10000)

    def test_margin_bps_exact(self):
        self.assertEqual(dg.margin_bps(8100, 4000), 5061)

    def test_margin_zero_cost_not_computable(self):
        self.assertIsNone(dg.margin_bps(10000, 0))

    def test_margin_zero_price_not_computable(self):
        self.assertIsNone(dg.margin_bps(0, 0))

    def test_min_price_for_margin_ceil(self):
        # cost 4000, 1000bps: smallest p with (p-4000)/p>=0.1 -> 4445
        self.assertEqual(dg.min_price_for_margin(4000, 1000), 4445)
        self.assertGreaterEqual(dg.margin_bps(4445, 4000), 1000)
        self.assertLess(dg.margin_bps(4444, 4000), 1000)

    def test_discount_bps_zero_list(self):
        self.assertIsNone(dg.discount_bps(0, 0))


class TestMarginAndDiscount(unittest.TestCase):
    def test_below_cost_fail_nonwaivable(self):
        d = with_promo(base(), promo(value_bps=7000))
        approve(d)
        r = audit(d)
        self.assertIn("below-cost", codes(r))
        self.assertEqual(r["verdict"], "FAIL")

    def test_below_cost_money_at_risk(self):
        d = base(); d["quotes"][0]["lines"][0]["quantity"] = 3
        with_promo(d, promo(value_bps=7000))  # eff 3000, cost 4000
        approve(d)
        f = [x for x in audit(d)["findings"] if x.code == "below-cost"][0]
        self.assertEqual(f.money_at_risk_cents, 3000)

    def test_exactly_at_cost_is_below_min_margin_not_below_cost(self):
        d = with_promo(base(), promo(value_bps=6000))  # eff 4000 = cost
        approve(d)
        r = audit(d)
        self.assertNotIn("below-cost", codes(r))
        self.assertIn("below-min-margin", codes(r))

    def test_below_min_margin(self):
        d = base(); d["products"][0]["cost_cents"] = 9500
        r = audit(d)  # margin 500bps < 1000
        self.assertIn("below-min-margin", codes(r))

    def test_margin_exactly_at_policy_passes(self):
        d = base(); d["products"][0]["cost_cents"] = 9000  # margin 1000bps
        self.assertEqual(audit(d)["verdict"], "PASS")

    def test_zero_cost_margin_not_computable_warns(self):
        d = base(); d["products"][0]["cost_cents"] = 0
        r = audit(d)
        self.assertIn("margin-not-computable", codes(r))
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")

    def test_cost_currency_mismatch_not_computable(self):
        d = base(); d["products"][0]["cost_currency"] = "EUR"
        self.assertIn("margin-not-computable", codes(audit(d)))

    def test_discount_over_cap(self):
        d = base(); d["products"][0]["cost_cents"] = 100
        with_promo(d, promo(value_bps=5000))  # 50% > 40% cap
        approve(d)
        self.assertIn("discount-over-cap", codes(audit(d)))

    def test_discount_exactly_at_cap_passes(self):
        d = base(); d["products"][0]["cost_cents"] = 100
        with_promo(d, promo(value_bps=4000))
        approve(d)
        self.assertNotIn("discount-over-cap", codes(audit(d)))

    def test_declared_effective_mismatch(self):
        d = with_promo(base(), promo(), declared=9001)  # recomputed 9000
        approve(d)
        self.assertIn("effective-price-mismatch", codes(audit(d)))

    def test_declared_effective_match_ok(self):
        d = with_promo(base(), promo(), declared=9000)
        approve(d)
        self.assertEqual(audit(d)["verdict"], "PASS")

    def test_declared_line_total_mismatch(self):
        d = base()
        d["quotes"][0]["lines"][0]["declared_line_total_cents"] = 9999
        self.assertIn("line-total-mismatch", codes(audit(d)))


class TestPolicyHardFloors(unittest.TestCase):
    def test_min_margin_weakening_clamped(self):
        d = base(); d["policy"] = {"min_margin_bps": 100}
        r = audit(d)
        self.assertIn("policy-weakening", codes(r))
        self.assertEqual(r["policy"]["min_margin_bps"], 500)
        self.assertEqual(r["verdict"], "FAIL")

    def test_max_discount_weakening_clamped(self):
        d = base(); d["policy"] = {"max_total_discount_bps": 9000}
        r = audit(d)
        self.assertEqual(r["policy"]["max_total_discount_bps"], 7000)

    def test_approval_threshold_weakening(self):
        d = base(); d["policy"] = {"approval_required_above_bps": 9000}
        self.assertIn("policy-weakening", codes(audit(d)))

    def test_parity_tolerance_weakening(self):
        d = base(); d["policy"] = {"channel_parity_tolerance_bps": 5000}
        self.assertIn("policy-weakening", codes(audit(d)))

    def test_price_book_age_weakening(self):
        d = base(); d["policy"] = {"max_price_book_age_days": 365}
        self.assertIn("policy-weakening", codes(audit(d)))

    def test_tightening_policy_allowed(self):
        d = base(); d["policy"] = {"min_margin_bps": 2000,
                                   "max_total_discount_bps": 2000}
        self.assertEqual(audit(d)["verdict"], "PASS")

    def test_policy_at_hard_limit_allowed(self):
        d = base(); d["policy"] = {"min_margin_bps": 500,
                                   "max_total_discount_bps": 7000}
        self.assertNotIn("policy-weakening", codes(audit(d)))


class TestApprovals(unittest.TestCase):
    def discounted(self, bps=2000):
        d = base(); d["products"][0]["cost_cents"] = 100
        return with_promo(d, promo(value_bps=bps))

    def test_missing_approval(self):
        self.assertIn("missing-approval", codes(audit(self.discounted())))

    def test_approval_present_ok(self):
        d = approve(self.discounted())
        self.assertEqual(audit(d)["verdict"], "PASS")

    def test_at_threshold_no_approval_needed(self):
        d = self.discounted(1500)  # exactly threshold: not above
        self.assertNotIn("missing-approval", codes(audit(d)))

    def test_self_approval_normalized(self):
        d = approve(self.discounted(), approver="Rep_1")
        r = audit(d)
        self.assertIn("self-approval", codes(r))
        self.assertEqual(r["verdict"], "FAIL")

    def test_expired_approval(self):
        d = approve(self.discounted(), expires="2026-12-01")
        self.assertIn("approval-expired", codes(audit(d)))

    def test_approval_expiring_on_quote_date_ok(self):
        d = approve(self.discounted(), expires="2026-12-19")
        self.assertNotIn("approval-expired", codes(audit(d)))

    def test_approval_after_quote(self):
        d = approve(self.discounted(), approved="2026-12-20")
        self.assertIn("approval-after-quote", codes(audit(d)))

    def test_senior_approval_required(self):
        d = self.discounted(3500)
        d["policy"] = {"senior_approver_ids": ["vp-1"]}
        approve(d, approver="mgr-1")
        self.assertIn("senior-approval-required", codes(audit(d)))

    def test_senior_approver_ok(self):
        d = self.discounted(3500)
        d["policy"] = {"senior_approver_ids": ["vp-1"]}
        approve(d, approver="vp-1")
        self.assertEqual(audit(d)["verdict"], "PASS")

    def test_no_senior_list_disables_senior_tier(self):
        d = approve(self.discounted(3500))
        self.assertNotIn("senior-approval-required", codes(audit(d)))


class TestPromotions(unittest.TestCase):
    def test_expired_promo(self):
        d = with_promo(base(), promo(ends_on="2026-06-30"))
        approve(d)
        self.assertIn("promo-expired", codes(audit(d)))

    def test_promo_ending_on_quote_date_ok(self):
        d = with_promo(base(), promo(ends_on="2026-12-19"))
        approve(d)
        self.assertNotIn("promo-expired", codes(audit(d)))

    def test_promo_not_started(self):
        d = with_promo(base(), promo(starts_on="2027-01-01"))
        approve(d)
        self.assertIn("promo-not-started", codes(audit(d)))

    def test_ineligible_product(self):
        d = with_promo(base(), promo(eligible_product_ids=["prod-other"]))
        approve(d)
        self.assertIn("promo-ineligible-product", codes(audit(d)))

    def test_ineligible_channel(self):
        d = with_promo(base(), promo(eligible_channels=["direct"]))
        approve(d)
        self.assertIn("promo-ineligible-channel", codes(audit(d)))

    def test_ineligible_currency(self):
        d = with_promo(base(), promo(eligible_currencies=["EUR"]))
        approve(d)
        self.assertIn("promo-ineligible-currency", codes(audit(d)))

    def test_fixed_promo_currency_mismatch(self):
        d = with_promo(base(), promo(kind="fixed", currency="EUR"))
        self.assertIn("promo-ineligible-currency", codes(audit(d)))

    def test_non_stackable_combined(self):
        d = base()
        d["promotions"] = [promo("promo-1", stackable=False), promo("promo-2")]
        d["quotes"][0]["lines"][0]["promotion_ids"] = ["promo-1", "promo-2"]
        approve(d)
        self.assertIn("promo-not-stackable", codes(audit(d)))

    def test_non_stackable_alone_ok(self):
        d = with_promo(base(), promo(stackable=False))
        approve(d)
        self.assertNotIn("promo-not-stackable", codes(audit(d)))

    def test_redemptions_exceeded(self):
        d = with_promo(base(), promo(max_redemptions=1, prior_redemptions=1))
        approve(d)
        self.assertIn("promo-redemptions-exceeded", codes(audit(d)))

    def test_redemptions_exactly_at_cap_ok(self):
        d = with_promo(base(), promo(max_redemptions=2, prior_redemptions=1))
        approve(d)
        self.assertNotIn("promo-redemptions-exceeded", codes(audit(d)))

    def test_min_subtotal_not_met(self):
        d = with_promo(base(), promo(min_subtotal_cents=20000,
                                     min_subtotal_currency="USD"))
        approve(d)
        self.assertIn("promo-min-subtotal-not-met", codes(audit(d)))

    def test_min_subtotal_met_exactly(self):
        d = with_promo(base(), promo(min_subtotal_cents=10000,
                                     min_subtotal_currency="USD"))
        approve(d)
        self.assertNotIn("promo-min-subtotal-not-met", codes(audit(d)))

    def test_min_subtotal_currency_mismatch(self):
        d = with_promo(base(), promo(min_subtotal_cents=1,
                                     min_subtotal_currency="EUR"))
        approve(d)
        self.assertIn("promo-min-subtotal-not-met", codes(audit(d)))


class TestTiersParityTaxFreshness(unittest.TestCase):
    def tiers(self, tiers, lst=10000):
        d = base()
        d["products"][0]["prices"][0]["list_price_cents"] = lst
        d["products"][0]["prices"][0]["tiers"] = tiers
        return d

    def test_tier_price_increase(self):
        d = self.tiers([{"min_qty": 1, "unit_price_cents": 9000},
                        {"min_qty": 10, "unit_price_cents": 9500}])
        self.assertIn("tier-price-increase", codes(audit(d)))

    def test_tier_equal_prices_ok(self):
        d = self.tiers([{"min_qty": 1, "unit_price_cents": 10000},
                        {"min_qty": 10, "unit_price_cents": 10000}])
        self.assertEqual(audit(d)["verdict"], "PASS")

    def test_tier_total_cliff(self):
        d = self.tiers([{"min_qty": 1, "unit_price_cents": 10000},
                        {"min_qty": 10, "unit_price_cents": 8000}])
        # 10*8000=80000 < 9*10000=90000
        self.assertIn("tier-total-cliff", codes(audit(d)))

    def test_tier_no_cliff_at_exact_boundary(self):
        d = self.tiers([{"min_qty": 1, "unit_price_cents": 10000},
                        {"min_qty": 10, "unit_price_cents": 9000}])
        self.assertNotIn("tier-total-cliff", codes(audit(d)))

    def test_tier_gap_warns(self):
        d = self.tiers([{"min_qty": 5, "unit_price_cents": 9000}])
        self.assertIn("tier-gap", codes(audit(d)))

    def test_tier_above_list(self):
        d = self.tiers([{"min_qty": 1, "unit_price_cents": 11000}])
        self.assertIn("tier-above-list", codes(audit(d)))

    def test_duplicate_tier_threshold_rejected(self):
        d = self.tiers([{"min_qty": 5, "unit_price_cents": 9000},
                        {"min_qty": 5, "unit_price_cents": 8000}])
        with self.assertRaises(dg.InputError):
            dg.validate(d)

    def test_unsorted_tiers_rejected(self):
        d = self.tiers([{"min_qty": 10, "unit_price_cents": 9000},
                        {"min_qty": 5, "unit_price_cents": 9500}])
        with self.assertRaises(dg.InputError):
            dg.validate(d)

    def test_channel_parity_flagged_with_denominator(self):
        d = base()
        d["products"][0]["prices"].append(
            {"channel": "direct", "currency": "USD",
             "list_price_cents": 12000})
        r = audit(d)
        self.assertIn("channel-parity", codes(r))
        self.assertEqual(r["counts"]["channel_parity_pairs_checked"], 1)
        self.assertEqual(r["counts"]["channel_parity_pairs_flagged"], 1)

    def test_channel_parity_within_tolerance(self):
        d = base()
        d["products"][0]["prices"].append(
            {"channel": "direct", "currency": "USD",
             "list_price_cents": 10400})
        self.assertNotIn("channel-parity", codes(audit(d)))

    def test_parity_different_currencies_not_compared(self):
        d = base()
        d["products"][0]["prices"].append(
            {"channel": "direct", "currency": "EUR",
             "list_price_cents": 99999})
        r = audit(d)
        self.assertEqual(r["counts"]["channel_parity_pairs_checked"], 0)

    def tax(self, **kw):
        d = base()
        d["products"][0]["prices"][0].update(kw)
        return d

    def test_tax_exclusive_consistent(self):
        d = self.tax(tax_inclusive=False, tax_bps=1000,
                     declared_net_cents=10000, declared_gross_cents=11000)
        r = audit(d)
        self.assertEqual(r["counts"]["tax_entries_checked"], 1)
        self.assertEqual(r["verdict"], "PASS")

    def test_tax_inclusive_consistent(self):
        # gross 10000, tax 25%: net = 10000*10000//12500 = 8000
        d = self.tax(tax_inclusive=True, tax_bps=2500,
                     declared_net_cents=8000, declared_gross_cents=10000)
        self.assertEqual(audit(d)["verdict"], "PASS")

    def test_tax_inconsistent(self):
        d = self.tax(tax_inclusive=True, tax_bps=2000,
                     declared_net_cents=9000)
        self.assertIn("tax-inconsistent", codes(audit(d)))

    def test_tax_incomplete_warns(self):
        d = self.tax(tax_bps=1000)
        r = audit(d)
        self.assertIn("tax-incomplete", codes(r))
        self.assertEqual(r["counts"]["tax_entries_checked"], 0)

    def test_no_tax_fields_not_checked(self):
        r = audit(base())
        self.assertEqual(r["counts"]["tax_entries_checked"], 0)
        self.assertEqual(r["verdict"], "PASS")

    def test_stale_price_book_warns_then_fails(self):
        d = base(); d["price_book_updated_at"] = "2026-11-10"  # 40 days
        f = [x for x in audit(d)["findings"] if x.code == "stale-price-book"]
        self.assertEqual(f[0].severity, "WARN")
        d["price_book_updated_at"] = "2026-10-01"  # 80 days
        f = [x for x in audit(d)["findings"] if x.code == "stale-price-book"]
        self.assertEqual(f[0].severity, "FAIL")

    def test_future_price_book_fails(self):
        d = base(); d["price_book_updated_at"] = "2026-12-21"
        self.assertIn("future-price-book", codes(audit(d)))

    def test_future_quote_warns(self):
        d = base(); d["quotes"][0]["date"] = "2026-12-25"
        self.assertIn("future-quote", codes(audit(d)))

    def test_zero_list_price_warns(self):
        d = base()
        d["products"][0]["prices"][0]["list_price_cents"] = 0
        d["products"][0]["cost_cents"] = 0
        self.assertIn("zero-price", codes(audit(d)))


class TestWaivers(unittest.TestCase):
    def waivable(self):
        d = base(); d["products"][0]["cost_cents"] = 9500  # below min margin
        return d

    def waiver(self, **kw):
        w = {"id": "waiver-1", "code": "below-min-margin",
             "subject_id": "quote-1/prod-a", "requester_id": "rep-1",
             "approver_id": "mgr-1", "reason_code": "clearance",
             "expires_on": "2027-02-01"}
        w.update(kw)
        return w

    def test_waiver_applies_never_clean_pass(self):
        # cost 9500 / list 10000 is below min margin at BOTH the quote
        # line and the product list-price point; each needs its own
        # exact-subject waiver.
        d = self.waivable()
        d["waivers"] = [self.waiver(),
                        self.waiver(id="waiver-2",
                                    subject_id="prod-a/web/USD")]
        r = audit(d)
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")
        self.assertEqual(r["counts"]["waived"], 2)
        self.assertEqual(r["counts"]["unwaived_fail"], 0)

    def test_waiver_expired_not_applied(self):
        d = self.waivable()
        d["waivers"] = [self.waiver(expires_on="2026-12-20")]
        r = audit(d)
        self.assertIn("waiver-expired", codes(r))
        self.assertEqual(r["verdict"], "FAIL")

    def test_waiver_too_long_not_applied(self):
        d = self.waivable()
        d["waivers"] = [self.waiver(expires_on="2027-12-31")]
        r = audit(d)
        self.assertIn("waiver-invalid", codes(r))
        self.assertEqual(r["verdict"], "FAIL")

    def test_waiver_exactly_180_days_ok(self):
        d = self.waivable()
        d["waivers"] = [self.waiver(expires_on="2027-06-18")]
        self.assertEqual(audit(d)["counts"]["waived"], 1)

    def test_waiver_self_approved_not_applied(self):
        d = self.waivable()
        d["waivers"] = [self.waiver(approver_id="Rep_1")]
        r = audit(d)
        self.assertIn("waiver-invalid", codes(r))
        self.assertEqual(r["counts"]["waived"], 0)

    def test_waiver_wrong_subject_unused(self):
        d = self.waivable()
        d["waivers"] = [self.waiver(subject_id="quote-1/prod-other")]
        self.assertIn("waiver-unused", codes(audit(d)))

    def test_below_cost_non_waivable(self):
        d = with_promo(base(), promo(value_bps=7000))
        approve(d)
        d["waivers"] = [self.waiver(code="below-cost")]
        r = audit(d)
        self.assertIn("waiver-invalid", codes(r))
        self.assertEqual(r["verdict"], "FAIL")

    def test_self_approval_non_waivable(self):
        d = base(); d["products"][0]["cost_cents"] = 100
        with_promo(d, promo(value_bps=2000))
        approve(d, approver="rep-1")
        d["waivers"] = [self.waiver(code="self-approval",
                                    subject_id="quote-1")]
        self.assertEqual(audit(d)["verdict"], "FAIL")

    def test_waiver_unknown_code_rejected(self):
        d = base(); d["waivers"] = [self.waiver(code="not-a-code")]
        with self.assertRaises(dg.InputError):
            dg.validate(d)

    def test_waiver_free_text_reason_rejected(self):
        d = base(); d["waivers"] = [self.waiver(reason_code="because")]
        with self.assertRaises(dg.InputError):
            dg.validate(d)


class TestStrictSchema(unittest.TestCase):
    def bad(self, mutate):
        d = base(); mutate(d)
        with self.assertRaises(dg.InputError):
            dg.validate(d)

    def test_unknown_top_key(self):
        self.bad(lambda d: d.update(extra=1))

    def test_unknown_nested_key(self):
        self.bad(lambda d: d["products"][0].update(name="Widget"))

    def test_secret_like_key(self):
        self.bad(lambda d: d["products"][0].update(api_key="x"))

    def test_float_cents_rejected(self):
        self.bad(lambda d: d["products"][0].update(cost_cents=40.5))

    def test_bool_as_int_rejected(self):
        self.bad(lambda d: d["products"][0].update(cost_cents=True))

    def test_string_cents_rejected(self):
        self.bad(lambda d: d["products"][0].update(cost_cents="4000"))

    def test_negative_cost_rejected(self):
        self.bad(lambda d: d["products"][0].update(cost_cents=-1))

    def test_absurd_amount_rejected(self):
        self.bad(lambda d: d["products"][0].update(cost_cents=10 ** 16))

    def test_email_id_rejected(self):
        self.bad(lambda d: d["quotes"][0].update(customer_id="a@b.example"))

    def test_space_id_rejected(self):
        self.bad(lambda d: d["products"][0].update(id="prod a"))

    def test_lowercase_currency_rejected(self):
        self.bad(lambda d: d["quotes"][0].update(currency="usd"))

    def test_datetime_rejected(self):
        self.bad(lambda d: d.update(as_of="2026-12-20T10:00:00"))

    def test_fake_date_rejected(self):
        self.bad(lambda d: d.update(as_of="2026-02-30"))

    def test_duplicate_product_id(self):
        def m(d):
            d["products"].append(copy.deepcopy(d["products"][0]))
        self.bad(m)

    def test_duplicate_quote_id(self):
        def m(d):
            d["quotes"].append(copy.deepcopy(d["quotes"][0]))
        self.bad(m)

    def test_unknown_product_reference(self):
        self.bad(lambda d: d["quotes"][0]["lines"][0].update(
            product_id="prod-x"))

    def test_unknown_promo_reference(self):
        self.bad(lambda d: d["quotes"][0]["lines"][0].update(
            promotion_ids=["promo-x"]))

    def test_unknown_channel_reference(self):
        self.bad(lambda d: d["quotes"][0].update(channel="retail"))

    def test_currency_mismatch_reference(self):
        self.bad(lambda d: d["quotes"][0].update(currency="EUR"))

    def test_schema_version_must_be_1(self):
        self.bad(lambda d: d.update(schema_version=2))

    def test_zero_quantity_rejected(self):
        self.bad(lambda d: d["quotes"][0]["lines"][0].update(quantity=0))

    def test_percent_promo_with_amount_rejected(self):
        def m(d):
            d["promotions"] = [promo(amount_cents=100)]
        self.bad(m)

    def test_fixed_promo_without_currency_rejected(self):
        def m(d):
            p = promo(kind="fixed"); del p["currency"]
            d["promotions"] = [p]
        self.bad(m)

    def test_promo_ends_before_starts_rejected(self):
        def m(d):
            d["promotions"] = [promo(starts_on="2027-01-01",
                                     ends_on="2026-01-01")]
        self.bad(m)

    def test_duplicate_json_keys_rejected(self):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as fh:
            fh.write('{"schema_version": 1, "schema_version": 1}')
            path = fh.name
        try:
            with self.assertRaises(dg.InputError):
                dg.load_export(path)
        finally:
            os.unlink(path)


class TestCliMaskingFingerprint(unittest.TestCase):
    def run_cli(self, args, data=None, env=None):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as fh:
            if data is not None:
                json.dump(data, fh)
            path = fh.name
        try:
            full_env = dict(os.environ)
            full_env.pop("DISCOUNT_GUARD_SALT", None)
            if env:
                full_env.update(env)
            return subprocess.run(
                [sys.executable, str(ROOT / "scripts/discount_guard.py")]
                + args + [path],
                capture_output=True, text=True, env=full_env)
        finally:
            os.unlink(path)

    def test_exit_pass(self):
        self.assertEqual(self.run_cli(["check"], base()).returncode, 0)

    def test_exit_warnings(self):
        d = base(); d["products"][0]["cost_cents"] = 0
        self.assertEqual(self.run_cli(["check"], d).returncode, 2)

    def test_exit_fail(self):
        d = base(); d["products"][0]["cost_cents"] = 9500
        self.assertEqual(self.run_cli(["check"], d).returncode, 3)

    def test_exit_input_error(self):
        d = base(); d["extra"] = 1
        self.assertEqual(self.run_cli(["check"], d).returncode, 1)

    def test_report_exit_zero_even_on_fail(self):
        d = base(); d["products"][0]["cost_cents"] = 9500
        p = self.run_cli(["report"], d)
        self.assertEqual(p.returncode, 0)
        self.assertIn("FAIL", p.stdout)

    def test_json_output(self):
        p = self.run_cli(["check", "--json"], base())
        out = json.loads(p.stdout)
        self.assertEqual(out["verdict"], "PASS")
        self.assertFalse(out["masked"])

    def test_validate_and_validate_template(self):
        self.assertEqual(self.run_cli(["validate"], base()).returncode, 0)
        self.assertEqual(
            self.run_cli(["validate-template"], base()).returncode, 0)

    def test_fingerprint_stable_and_sensitive(self):
        p1 = self.run_cli(["fingerprint"], base())
        p2 = self.run_cli(["fingerprint"], base())
        self.assertEqual(p1.stdout, p2.stdout)
        self.assertEqual(len(p1.stdout.strip()), 64)
        d = base(); d["products"][0]["cost_cents"] = 4001
        p3 = self.run_cli(["fingerprint"], d)
        self.assertNotEqual(p1.stdout, p3.stdout)

    def test_masked_hides_ids(self):
        d = base(); d["products"][0]["cost_cents"] = 9500
        p = self.run_cli(["check", "--masked", "--salt", "s3cret-salt"], d)
        self.assertNotIn("prod-a", p.stdout)
        self.assertNotIn("quote-1", p.stdout)
        self.assertIn("below-min-margin", p.stdout)

    def test_masked_json_hides_ids(self):
        d = base(); d["products"][0]["cost_cents"] = 9500
        p = self.run_cli(["check", "--json", "--masked", "--salt", "x"], d)
        self.assertNotIn("prod-a", p.stdout)
        self.assertTrue(json.loads(p.stdout)["masked"])

    def test_masked_without_salt_refused(self):
        p = self.run_cli(["check", "--masked"], base())
        self.assertEqual(p.returncode, 1)

    def test_masked_salt_from_env(self):
        p = self.run_cli(["check", "--masked"], base(),
                         env={"DISCOUNT_GUARD_SALT": "env-salt"})
        self.assertEqual(p.returncode, 0)

    def test_masked_input_error_scrubbed(self):
        d = base(); d["quotes"][0]["customer_id"] = "leak-me@example.com"
        p = self.run_cli(["check", "--masked", "--salt", "x"], d)
        self.assertEqual(p.returncode, 1)
        self.assertNotIn("leak-me", p.stderr)

    def test_masked_on_fingerprint_is_error(self):
        p = self.run_cli(["fingerprint", "--masked"], base())
        self.assertEqual(p.returncode, 1)

    def test_usage_error_exit_1_not_2(self):
        p = subprocess.run(
            [sys.executable, str(ROOT / "scripts/discount_guard.py"),
             "check", "--nope", "x.json"],
            capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)


class TestReviewRound1(unittest.TestCase):
    """Regression tests for the independent-review findings F1-F9."""

    def discounted(self, bps, policy=None):
        d = base(); d["products"][0]["cost_cents"] = 100
        with_promo(d, promo(value_bps=bps))
        if policy is not None:
            d["policy"] = policy
        return d

    # F1: senior tier independent of approval threshold + incoherence
    def test_f1_senior_below_approval_no_approval(self):
        d = self.discounted(3500, {"approval_required_above_bps": 4000,
                                   "senior_approver_ids": ["vp-1"]})
        r = audit(d)  # senior default 3000 < approval 4000, no approval
        self.assertIn("senior-approval-required", codes(r))
        self.assertIn("policy-incoherent", codes(r))
        self.assertEqual(r["verdict"], "FAIL")

    def test_f1_senior_below_approval_non_senior_approver(self):
        d = self.discounted(2000, {"approval_required_above_bps": 4000,
                                   "senior_approval_above_bps": 1000,
                                   "senior_approver_ids": ["vp-1"]})
        approve(d, approver="mgr-1")
        r = audit(d)
        self.assertIn("senior-approval-required", codes(r))
        self.assertIn("policy-incoherent", codes(r))

    def test_f1_coherent_tiers_no_incoherence(self):
        d = self.discounted(2000, {"approval_required_above_bps": 1500,
                                   "senior_approval_above_bps": 1500,
                                   "senior_approver_ids": ["vp-1"]})
        approve(d, approver="vp-1")
        self.assertNotIn("policy-incoherent", codes(audit(d)))

    def test_f1_policy_incoherent_non_waivable(self):
        d = self.discounted(2000, {"approval_required_above_bps": 4000,
                                   "senior_approver_ids": ["vp-1"]})
        approve(d, approver="vp-1")
        d["waivers"] = [{"id": "waiver-1", "code": "policy-incoherent",
                         "subject_id": "policy", "requester_id": "rep-1",
                         "approver_id": "mgr-1",
                         "reason_code": "clearance",
                         "expires_on": "2027-02-01"}]
        r = audit(d)
        self.assertIn("waiver-invalid", codes(r))
        self.assertEqual(r["verdict"], "FAIL")

    # F2: product-level margin on list + tier prices, quoted or not
    def test_f2_unquoted_list_below_cost_fails(self):
        d = base(); d["quotes"] = []
        d["products"][0]["cost_cents"] = 9000
        d["products"][0]["prices"][0]["list_price_cents"] = 5000
        r = audit(d)
        f = [x for x in r["findings"] if x.code == "below-cost"]
        self.assertEqual([x.subject_id for x in f], ["prod-a/web/USD"])
        self.assertEqual(f[0].money_at_risk_cents, 4000)  # per unit
        self.assertEqual(r["counts"]["price_points_below_cost"], 1)
        self.assertEqual(r["counts"]["price_points_checked"], 1)
        self.assertEqual(r["verdict"], "FAIL")

    def test_f2_unquoted_zero_tier_below_cost_fails(self):
        d = base(); d["quotes"] = []
        d["products"][0]["prices"][0]["tiers"] = [
            {"min_qty": 10, "unit_price_cents": 0}]
        r = audit(d)
        f = [x for x in r["findings"] if x.code == "below-cost"]
        self.assertEqual([x.subject_id for x in f],
                         ["prod-a/web/USD/tier-10"])
        self.assertEqual(r["counts"]["price_points_checked"], 2)

    def test_f2_unquoted_below_min_margin_waivable_exact_subject(self):
        d = base(); d["quotes"] = []
        d["products"][0]["cost_cents"] = 9500
        d["waivers"] = [{"id": "waiver-1", "code": "below-min-margin",
                         "subject_id": "prod-a/web/USD",
                         "requester_id": "rep-1", "approver_id": "mgr-1",
                         "reason_code": "clearance",
                         "expires_on": "2027-02-01"}]
        r = audit(d)
        self.assertEqual(r["counts"]["waived"], 1)
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")
        d["waivers"][0]["subject_id"] = "quote-1/prod-a"  # wrong scope
        r = audit(d)
        self.assertIn("waiver-unused", codes(r))
        self.assertEqual(r["verdict"], "FAIL")

    def test_f2_price_point_denominators_healthy(self):
        model = dg.load_export(str(ROOT / "examples/price-book-healthy.json"))
        r = dg.audit(model)
        self.assertEqual(r["verdict"], "PASS")
        self.assertEqual(r["counts"]["price_points_checked"], 5)
        self.assertEqual(r["counts"]["price_points_below_cost"], 0)

    # F3: masked ids colliding with synthetic labels still mask
    def test_f3_sentinel_colliding_ids_masked(self):
        d = base()
        d["products"][0]["id"] = "policy"
        d["products"][0]["cost_cents"] = 9500
        d["quotes"][0]["id"] = "export"
        d["quotes"][0]["lines"][0]["product_id"] = "policy"
        d["policy"] = {"min_margin_bps": 100}  # synthetic "policy" finding
        out = dg.result_to_dict(audit(d), dg.make_mask("salt"))
        subjects = [f["subject_id"] for f in out["findings"]]
        self.assertIn("policy", subjects)  # synthetic label, structural
        for s in subjects:
            if s != "policy":
                for part in s.split("/"):
                    self.assertTrue(part.startswith("id-"), s)
        self.assertNotIn("export", subjects)

    def test_f3_mask_currency_component_consistent(self):
        mask = dg.make_mask("salt")
        a = mask("prod-a/web/USD").split("/")[2]
        b = mask("prod-a/USD").split("/")[1]
        self.assertEqual(a, b)
        self.assertTrue(a.startswith("id-"))

    # F4: fingerprint canonicalization
    def test_f4_fingerprint_order_insensitive_collections(self):
        d = base()
        d["products"][0]["prices"].append(
            {"channel": "direct", "currency": "USD",
             "list_price_cents": 10100})
        d["products"].append({"id": "prod-b", "cost_cents": 100,
                              "cost_currency": "USD",
                              "prices": [{"channel": "web",
                                          "currency": "USD",
                                          "list_price_cents": 5000}]})
        d["promotions"] = [promo(eligible_product_ids=["prod-a", "prod-b"],
                                 eligible_channels=["web", "direct"],
                                 eligible_currencies=["USD", "EUR"])]
        d["quotes"][0]["lines"].append(
            {"product_id": "prod-b", "quantity": 1, "promotion_ids": []})
        d["policy"] = {"senior_approver_ids": ["vp-1", "vp-2"]}
        fp1 = dg.canonical_fingerprint(dg.validate(copy.deepcopy(d)))
        d["products"][0]["prices"].reverse()
        d["products"].reverse()
        d["promotions"][0]["eligible_product_ids"].reverse()
        d["promotions"][0]["eligible_channels"].reverse()
        d["promotions"][0]["eligible_currencies"].reverse()
        d["quotes"][0]["lines"].reverse()
        d["policy"]["senior_approver_ids"].reverse()
        fp2 = dg.canonical_fingerprint(dg.validate(copy.deepcopy(d)))
        self.assertEqual(fp1, fp2)

    def test_f4_fingerprint_promotion_order_is_significant(self):
        d = base()
        d["promotions"] = [promo("promo-1"), promo("promo-2")]
        d["quotes"][0]["lines"][0]["promotion_ids"] = ["promo-1", "promo-2"]
        fp1 = dg.canonical_fingerprint(dg.validate(copy.deepcopy(d)))
        d["quotes"][0]["lines"][0]["promotion_ids"] = ["promo-2", "promo-1"]
        fp2 = dg.canonical_fingerprint(dg.validate(copy.deepcopy(d)))
        self.assertNotEqual(fp1, fp2)

    # F5: hostile JSON -> clean input error, masked scrubbing intact
    def run_raw(self, text, args):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as fh:
            fh.write(text)
            path = fh.name
        try:
            return subprocess.run(
                [sys.executable, str(ROOT / "scripts/discount_guard.py")]
                + args + [path], capture_output=True, text=True)
        finally:
            os.unlink(path)

    def test_f5_huge_int_literal_clean_error(self):
        p = self.run_raw('{"schema_version": 1, "x": ' + "9" * 5000 + "}",
                         ["check"])
        self.assertEqual(p.returncode, 1)
        self.assertNotIn("Traceback", p.stderr)

    def test_f5_deep_nesting_clean_error_masked(self):
        p = self.run_raw("[" * 10000 + "]" * 10000,
                         ["check", "--masked", "--salt", "x"])
        self.assertEqual(p.returncode, 1)
        self.assertNotIn("Traceback", p.stderr)
        self.assertIn("scrubbed", p.stderr)

    # F6: explicit types; null never silently defaults
    def test_f6_policy_non_object_rejected(self):
        for bad in (False, 0, None, "x", []):
            d = base(); d["policy"] = bad
            with self.assertRaises(dg.InputError, msg=repr(bad)):
                dg.validate(d)

    def test_f6_null_arrays_and_approval_rejected(self):
        mutators = [
            lambda d: d["quotes"][0]["lines"][0].update(promotion_ids=None),
            lambda d: d.update(policy={"senior_approver_ids": None}),
            lambda d: d.update(promotions=[promo(
                eligible_product_ids=None)]),
            lambda d: d["quotes"][0].update(approval=None),
            lambda d: d.update(waivers=None),
            lambda d: d["products"][0]["prices"][0].update(tiers=None),
        ]
        for m in mutators:
            d = base(); m(d)
            with self.assertRaises(dg.InputError):
                dg.validate(d)

    # F7: exact threshold comparisons, no floored-bps slack
    def fixed_discount(self, list_cents, amount):
        d = base(); d["products"][0]["cost_cents"] = 100
        d["products"][0]["prices"][0]["list_price_cents"] = list_cents
        return with_promo(d, promo(kind="fixed", amount_cents=amount))

    def test_f7_discount_cap_sub_bps_slack_closed(self):
        # 4001/10001 = 4000.6 bps: floored 4000 == cap, exact exceeds.
        d = approve(self.fixed_discount(10001, 4001))
        self.assertIn("discount-over-cap", codes(audit(d)))

    def test_f7_approval_threshold_sub_bps_slack_closed(self):
        # 1501/10001 = 1500.85 bps: floored 1500 == threshold.
        d = self.fixed_discount(10001, 1501)
        self.assertIn("missing-approval", codes(audit(d)))

    def test_f7_senior_threshold_sub_bps_slack_closed(self):
        # 3001/10001 = 3000.7 bps: floored 3000 == senior threshold.
        d = self.fixed_discount(10001, 3001)
        d["policy"] = {"senior_approver_ids": ["vp-1"]}
        approve(d, approver="mgr-1")
        self.assertIn("senior-approval-required", codes(audit(d)))

    def test_f7_exact_helpers_boundaries(self):
        self.assertFalse(dg.discount_exceeds(10000, 6000, 4000))
        self.assertTrue(dg.discount_exceeds(10001, 6000, 4000))
        self.assertFalse(dg.margin_below(10000, 9000, 1000))
        self.assertTrue(dg.margin_below(10001, 9001, 1000))
        self.assertFalse(dg.margin_below(10001, 9000, 1000))
        self.assertFalse(dg.spread_exceeds(10000, 10500, 500))
        self.assertTrue(dg.spread_exceeds(10001, 10502, 500))

    def test_f7_parity_sub_bps_slack_closed(self):
        d = base()
        d["products"][0]["prices"][0]["list_price_cents"] = 10001
        d["products"][0]["prices"].append(
            {"channel": "direct", "currency": "USD",
             "list_price_cents": 10502})  # spread 500.95 bps, floored 500
        self.assertIn("channel-parity", codes(audit(d)))

    # F8: list -> first-tier total-price cliff
    def test_f8_first_tier_cliff_vs_list(self):
        d = base()
        d["products"][0]["prices"][0]["tiers"] = [
            {"min_qty": 10, "unit_price_cents": 8000}]
        r = audit(d)  # 10*8000=80000 < 9*10000 list=90000
        f = [x for x in r["findings"] if x.code == "tier-total-cliff"]
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0].money_at_risk_cents, 10000)
        self.assertIn("tier-gap", codes(r))

    def test_f8_first_tier_no_cliff_at_boundary(self):
        d = base()
        d["products"][0]["prices"][0]["tiers"] = [
            {"min_qty": 10, "unit_price_cents": 9000}]  # 90000 == 9*list
        self.assertNotIn("tier-total-cliff", codes(audit(d)))

    # F9: stale quote, ghost references, unused expired promo, subjects
    def test_f9_stale_quote_warns(self):
        d = base(); d["quotes"][0]["date"] = "2026-11-01"  # 49 days
        r = audit(d)
        self.assertIn("stale-quote", codes(r))
        self.assertEqual(r["verdict"], "PASS_WITH_WARNINGS")
        d["quotes"][0]["date"] = "2026-11-20"  # exactly 30 days: ok
        self.assertNotIn("stale-quote", codes(audit(d)))
        d["quotes"][0]["date"] = "2026-11-01"
        d["policy"] = {"max_quote_age_days": 60}
        self.assertNotIn("stale-quote", codes(audit(d)))

    def test_f9_max_quote_age_weakening_clamped(self):
        d = base(); d["policy"] = {"max_quote_age_days": 365}
        r = audit(d)
        self.assertIn("policy-weakening", codes(r))
        self.assertEqual(r["policy"]["max_quote_age_days"], 90)

    def test_f9_ghost_eligibility_references_flagged(self):
        d = base()
        d["promotions"] = [promo(eligible_product_ids=["prod-ghost"],
                                 eligible_channels=["retail"],
                                 eligible_currencies=["EUR"])]
        r = audit(d)
        for code in ("promo-eligible-unknown-product",
                     "promo-eligible-unknown-channel",
                     "promo-eligible-unknown-currency"):
            self.assertIn(code, codes(r), code)

    def test_f9_unused_expired_promo_flagged(self):
        d = base()
        d["promotions"] = [promo(ends_on="2026-06-30")]
        self.assertIn("promo-unused-expired", codes(audit(d)))
        d2 = with_promo(base(), promo(ends_on="2026-06-30"))
        approve(d2)
        r = audit(d2)
        self.assertIn("promo-expired", codes(r))
        self.assertNotIn("promo-unused-expired", codes(r))

    def test_f9_waiver_subject_control_chars_rejected(self):
        for bad in ("quote-1/prod-a\n", "quote-1\t/prod-a",
                    "quote-1/prod-a\x01", "quote-1 /prod-a",
                    "quote-1//prod-a", "/quote-1"):
            d = base()
            d["waivers"] = [{"id": "waiver-1", "code": "below-min-margin",
                             "subject_id": bad, "requester_id": "rep-1",
                             "approver_id": "mgr-1",
                             "reason_code": "clearance",
                             "expires_on": "2027-02-01"}]
            with self.assertRaises(dg.InputError, msg=repr(bad)):
                dg.validate(d)

    def test_minor_masked_usage_error_scrubbed(self):
        p = subprocess.run(
            [sys.executable, str(ROOT / "scripts/discount_guard.py"),
             "check", "--masked", "--bogus-secret-arg", "x.json"],
            capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertNotIn("bogus-secret-arg", p.stderr)


if __name__ == "__main__":
    unittest.main()
