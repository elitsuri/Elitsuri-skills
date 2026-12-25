"""Matrix tests: each generated case is an independent test method
covering a distinct combination of plan/duration, discount, tax,
late fee, transition or validation rule."""
import unittest
from datetime import timedelta

from helpers import (checked_out_rental, make_rental, make_service,
                     seed_customer, seed_equipment, seed_fleet,
                     seed_products, seed_staff)
from skidesk import ConflictError, ValidationError
from skidesk.domain import late_fee_cents, parse_datetime, percent_of


class PricingMatrix(unittest.TestCase):
    pass


def _pricing_case(plan, hours, rate, expected_units):
    def test(self):
        s = make_service()
        customer = seed_customer(s)
        equip = seed_equipment(
            s, rate_half_day_cents=rate, rate_day_cents=rate,
            rate_weekend_cents=rate, rate_week_cents=rate)
        rental = make_rental(s, customer["id"], equip["id"],
                             hours=hours, plan=plan)
        self.assertEqual(rental["items"][0]["units"], expected_units)
        self.assertEqual(rental["subtotal_cents"],
                         rate * expected_units)
    return test


for _plan, _hours, _units in [
        ("half_day", 1, 1), ("half_day", 6, 1), ("half_day", 12, 1),
        ("half_day", 18, 2), ("half_day", 24, 2), ("half_day", 36, 3),
        ("day", 1, 1), ("day", 12, 1), ("day", 24, 1), ("day", 30, 2),
        ("day", 48, 2), ("day", 72, 3), ("day", 96, 4),
        ("weekend", 24, 1), ("weekend", 48, 1), ("weekend", 72, 2),
        ("weekend", 96, 2), ("weekend", 120, 3),
        ("week", 24, 1), ("week", 168, 1), ("week", 192, 2),
        ("week", 336, 2), ("week", 504, 3)]:
    setattr(PricingMatrix, f"test_price_{_plan}_{_hours}h",
            _pricing_case(_plan, _hours, 1000, _units))


class TaxDiscountMatrix(unittest.TestCase):
    pass


def _tax_case(tax_bps, subtotal_rate, discount_bps, expected_total):
    def test(self):
        s = make_service()
        s.set_setting("tax_bps", tax_bps)
        customer = seed_customer(s)
        equip = seed_equipment(s, rate_day_cents=subtotal_rate)
        kwargs = {}
        if discount_bps:
            kwargs = {"discount_bps": discount_bps,
                      "discount_reason": "matrix"}
        rental = make_rental(s, customer["id"], equip["id"], **kwargs)
        self.assertEqual(rental["total_cents"], expected_total)
    return test


for _idx, (_tax, _rate, _disc, _total) in enumerate([
        (0, 4000, 0, 4000), (500, 4000, 0, 4200),
        (1000, 4000, 0, 4400), (2000, 4000, 0, 4800),
        (1000, 4000, 1000, 3960), (1000, 4000, 2500, 3300),
        (500, 10000, 5000, 5250), (0, 3333, 1000, 3000),
        (825, 10000, 0, 10825), (1000, 1, 0, 1),
        (1000, 9999, 333, 10633), (2500, 8000, 0, 10000)]):
    setattr(TaxDiscountMatrix, f"test_tax_{_idx}",
            _tax_case(_tax, _rate, _disc, _total))


class LateFeeMatrix(unittest.TestCase):
    pass


def _late_case(hours_late, per_hour, cap, expected):
    def test(self):
        s = make_service()
        s.set_setting("late_fee_per_hour_cents", per_hour)
        s.set_setting("late_fee_cap_cents", cap)
        customer = seed_customer(s)
        equip = seed_equipment(s)
        rental = checked_out_rental(s, customer["id"], equip["id"],
                                    hours=24)
        s.clock.advance(hours=24 + hours_late)
        returned = s.return_rental(rental["id"])
        self.assertEqual(returned["late_fee_cents"], expected)
    return test


for _idx, (_late, _rate, _cap, _expected) in enumerate([
        (0, 500, 0, 0), (1, 500, 0, 500), (2, 500, 0, 1000),
        (5, 300, 0, 1500), (10, 500, 2000, 2000),
        (100, 500, 20000, 20000), (3, 0, 0, 0), (24, 100, 0, 2400),
        (48, 1000, 10000, 10000), (1, 1, 0, 1)]):
    setattr(LateFeeMatrix, f"test_late_{_idx}",
            _late_case(_late, _rate, _cap, _expected))


class PercentMatrix(unittest.TestCase):
    pass


for _idx, (_amount, _bps, _expected) in enumerate([
        (10000, 100, 100), (10000, 250, 250), (333, 3333, 111),
        (1, 5000, 1), (1, 4999, 0), (99999, 1, 10),
        (50000, 10000, 50000), (12345, 678, 837), (0, 9999, 0),
        (777, 777, 60)]):
    def _make(amount=_amount, bps=_bps, expected=_expected):
        def test(self):
            self.assertEqual(percent_of(amount, bps), expected)
        return test
    setattr(PercentMatrix, f"test_percent_{_idx}", _make())


class JobTransitionMatrix(unittest.TestCase):
    """Every illegal pipeline jump must be rejected."""
    PATH = ["received", "in_progress", "quality_check", "ready",
            "picked_up"]
    LEGAL = {("received", "in_progress"), ("received", "cancelled"),
             ("in_progress", "quality_check"),
             ("in_progress", "cancelled"),
             ("quality_check", "ready"),
             ("quality_check", "in_progress"),
             ("ready", "picked_up")}


def _transition_case(from_status, to_status):
    def test(self):
        s = make_service()
        customer = seed_customer(s)
        tech, _ = seed_staff(s)
        s.seed_service_catalog()
        job = s.create_job(customer_id=customer["id"],
                           customer_equipment="Skis",
                           services=[{"code": "WAX"}],
                           technician_id=tech["id"])
        # Walk to from_status.
        steps = {"received": [],
                 "in_progress": ["in_progress"],
                 "quality_check": ["in_progress", "quality_check"],
                 "ready": ["in_progress", "quality_check", "ready"],
                 "picked_up": ["in_progress", "quality_check",
                               "ready", "picked_up"],
                 "cancelled": ["cancelled"]}
        if from_status == "picked_up":
            s.record_payment("job", job["id"], job["total_cents"])
        for step in steps[from_status]:
            if step == "picked_up" and from_status != "picked_up":
                s.record_payment("job", job["id"], job["total_cents"])
            s.advance_job(job["id"], step)
        if to_status == "picked_up":
            balance = s.get_job(job["id"])["balance_cents"]
            if balance and from_status != "cancelled":
                s.record_payment("job", job["id"], balance)
        if (from_status, to_status) in JobTransitionMatrix.LEGAL:
            result = s.advance_job(job["id"], to_status)
            self.assertEqual(result["status"], to_status)
        else:
            with self.assertRaises(ConflictError):
                s.advance_job(job["id"], to_status)
    return test


for _from in ("received", "in_progress", "quality_check", "ready",
              "picked_up", "cancelled"):
    for _to in ("received", "in_progress", "quality_check", "ready",
                "picked_up", "cancelled"):
        if _from == _to:
            continue
        setattr(JobTransitionMatrix,
                f"test_{_from}_to_{_to}",
                _transition_case(_from, _to))


class ValidationMatrix(unittest.TestCase):
    pass


def _bad_case(fn_builder):
    def test(self):
        s = make_service()
        customer = seed_customer(s)
        fleet = seed_fleet(s)
        seed_products(s)
        s.seed_service_catalog()
        with self.assertRaises(Exception):
            fn_builder(s, customer, fleet)
    return test


_BAD = [
    lambda s, c, f: s.add_customer("X", email="a@b"),
    lambda s, c, f: s.add_customer("X", height_cm=1000),
    lambda s, c, f: s.add_equipment("", "skis"),
    lambda s, c, f: s.add_equipment("A-1", "skis",
                                    deposit_cents=-1),
    lambda s, c, f: s.add_product("WAX-ALL", "dup"),
    lambda s, c, f: s.add_product("NEW-1", "x", stock=-1),
    lambda s, c, f: s.add_product("NEW-1", "x", price_cents=1.5),
    lambda s, c, f: s.add_service("WAX", "dup", 100),
    lambda s, c, f: s.add_service("NEW", "x", -100),
    lambda s, c, f: s.add_staff("X", hourly_rate_cents="3000"),
    lambda s, c, f: s.issue_gift_card(0),
    lambda s, c, f: s.issue_gift_card(-100),
    lambda s, c, f: s.set_setting("tax_bps", "high"),
    lambda s, c, f: s.record_payment("rental", 999, 100),
    lambda s, c, f: s.create_sale([{"sku": "GLV-M",
                                    "quantity": 100}]),
    lambda s, c, f: s.create_job(customer_equipment="Skis",
                                 services=[{"code": "WAX",
                                            "quantity": 0}]),
    lambda s, c, f: s.adjust_stock(1, -1000),
    lambda s, c, f: s.get_rental(4242),
    lambda s, c, f: s.get_job(4242),
    lambda s, c, f: s.get_sale(4242),
    lambda s, c, f: s.get_invoice(4242),
    lambda s, c, f: s.void_gift_card("GIFT-000001", ""),
    lambda s, c, f: s.check_availability(
        f["skis"]["id"], s.now(), s.now()),
    lambda s, c, f: s.search_availability(
        s.now() + timedelta(days=1), s.now()),
]
for _idx, _fn in enumerate(_BAD):
    setattr(ValidationMatrix, f"test_bad_{_idx}", _bad_case(_fn))


class OverlapMatrix(unittest.TestCase):
    """Overlap truth table against a 09:00-17:00 booking."""
    pass


def _overlap_case(start_hour, end_hour, should_conflict):
    def test(self):
        s = make_service()
        customer = seed_customer(s)
        equip = seed_equipment(s)
        base = parse_datetime("2026-12-21T09:00", "base")
        s.create_rental(customer["id"],
                        [{"equipment_id": equip["id"]}],
                        base, base + timedelta(hours=8))
        start = base + timedelta(hours=start_hour - 9)
        end = base + timedelta(hours=end_hour - 9)
        if should_conflict:
            with self.assertRaises(ConflictError):
                s.create_rental(customer["id"],
                                [{"equipment_id": equip["id"]}],
                                start, end)
        else:
            rental = s.create_rental(
                customer["id"], [{"equipment_id": equip["id"]}],
                start, end)
            self.assertEqual(rental["status"], "reserved")
    return test


for _idx, (_start, _end, _conflict) in enumerate([
        (5, 8, False), (5, 9, False), (5, 10, True), (8, 10, True),
        (9, 17, True), (10, 12, True), (16, 20, True),
        (17, 20, False), (18, 20, False), (0, 23, True)]):
    setattr(OverlapMatrix, f"test_overlap_{_idx}",
            _overlap_case(_start, _end, _conflict))


class FleetTypeMatrix(unittest.TestCase):
    pass


def _fleet_case(equip_type):
    def test(self):
        s = make_service()
        customer = seed_customer(s)
        equip = seed_equipment(s, f"EQ-{equip_type[:3].upper()}",
                               equip_type, rate_day_cents=2000)
        rental = checked_out_rental(s, customer["id"], equip["id"])
        self.assertEqual(rental["status"], "checked_out")
        returned = s.return_rental(rental["id"])
        self.assertEqual(returned["total_cents"], 2000)
    return test


for _type in ("skis", "snowboard", "boots", "poles", "helmet",
              "other"):
    setattr(FleetTypeMatrix, f"test_type_{_type}",
            _fleet_case(_type))


if __name__ == "__main__":
    unittest.main()
