"""Additional coverage: payment methods, conditions, deposits,
gift-card amounts, sale-return shares and report windows."""
import unittest
from datetime import timedelta

from helpers import (checked_out_rental, make_rental, make_service,
                     seed_customer, seed_equipment, seed_fleet,
                     seed_products, seed_staff)
from skidesk import ConflictError, Reports, ValidationError


class PaymentMethodMatrix(unittest.TestCase):
    pass


def _method_case(method):
    def test(self):
        s = make_service()
        customer = seed_customer(s)
        equip = seed_equipment(s)
        rental = make_rental(s, customer["id"], equip["id"])
        payment = s.record_payment("rental", rental["id"], 1000,
                                   method=method)
        self.assertEqual(payment["method"], method)
        refund = s.refund_payment("rental", rental["id"], 400,
                                  method=method)
        self.assertEqual(refund["amount_cents"], -400)
        self.assertEqual(s.get_rental(rental["id"])["paid_cents"],
                         600)
    return test


for _method in ("cash", "card", "bank", "other"):
    setattr(PaymentMethodMatrix, f"test_method_{_method}",
            _method_case(_method))


class ConditionMatrix(unittest.TestCase):
    pass


def _condition_case(condition, expected_status):
    def test(self):
        s = make_service()
        customer = seed_customer(s)
        equip = seed_equipment(s)
        rental = checked_out_rental(s, customer["id"], equip["id"])
        s.return_rental(rental["id"], condition=condition)
        self.assertEqual(s.get_equipment(equip["id"])["status"],
                         expected_status)
        self.assertEqual(s.get_equipment(equip["id"])["condition"],
                         condition)
    return test


for _cond, _status in [("excellent", "available"), ("good",
                       "available"), ("fair", "available"),
                       ("poor", "available"),
                       ("damaged", "maintenance")]:
    setattr(ConditionMatrix, f"test_condition_{_cond}",
            _condition_case(_cond, _status))


class DepositMatrix(unittest.TestCase):
    pass


def _deposit_case(deposit, damage, expected_released,
                  expected_balance):
    def test(self):
        s = make_service()
        customer = seed_customer(s)
        equip = seed_equipment(s, deposit_cents=deposit)
        rental = checked_out_rental(s, customer["id"], equip["id"])
        kwargs = {}
        if damage:
            kwargs = {"condition": "damaged", "damage_cents": damage,
                      "damage_notes": "matrix damage"}
        s.return_rental(rental["id"], **kwargs)
        released = s.release_deposit(rental["id"])
        self.assertEqual(released["deposit_released_cents"],
                         expected_released)
        self.assertEqual(released["balance_cents"], expected_balance)
    return test


# Rental total is 4000 (+damage). Deposit first covers the balance.
for _idx, (_dep, _dmg, _rel, _bal) in enumerate([
        (20000, 0, 16000, 0), (4000, 0, 0, 0), (3000, 0, 0, 1000),
        (20000, 3000, 13000, 0), (5000, 3000, 0, 2000),
        (100000, 0, 96000, 0)]):
    setattr(DepositMatrix, f"test_deposit_{_idx}",
            _deposit_case(_dep, _dmg, _rel, _bal))


class GiftAmountMatrix(unittest.TestCase):
    pass


def _gift_case(issue, redeem):
    def test(self):
        s = make_service()
        customer = seed_customer(s)
        equip = seed_equipment(s, rate_day_cents=100000)
        rental = make_rental(s, customer["id"], equip["id"])
        card = s.issue_gift_card(issue)
        s.redeem_gift_card(card["code"], "rental", rental["id"],
                           redeem)
        self.assertEqual(s.get_gift_card(card["code"])
                         ["balance_cents"], issue - redeem)
    return test


for _idx, (_issue, _redeem) in enumerate([
        (1000, 1000), (1000, 1), (50000, 49999), (2500, 1250),
        (100, 100), (9999, 3333)]):
    setattr(GiftAmountMatrix, f"test_gift_{_idx}",
            _gift_case(_issue, _redeem))


class SaleReturnMatrix(unittest.TestCase):
    pass


def _sale_return_case(qty, return_qty, unit_price):
    def test(self):
        s = make_service()
        s.add_product("ITEM-1", "Item", stock=qty + 5,
                      price_cents=unit_price)
        sale = s.create_sale([{"sku": "ITEM-1", "quantity": qty}])
        s.record_payment("sale", sale["id"], sale["total_cents"])
        result = s.return_sale_items(
            sale["id"], [{"sku": "ITEM-1", "quantity": return_qty}])
        self.assertEqual(result["refund_cents"],
                         return_qty * unit_price)
        self.assertEqual(s.find_product("ITEM-1")["stock"],
                         5 + return_qty)
    return test


for _idx, (_qty, _ret, _price) in enumerate([
        (1, 1, 1500), (5, 2, 999), (10, 10, 100), (3, 1, 4999),
        (4, 3, 250), (2, 2, 1)]):
    setattr(SaleReturnMatrix, f"test_sale_return_{_idx}",
            _sale_return_case(_qty, _ret, _price))


class ReportWindowMatrix(unittest.TestCase):
    pass


def _window_case(days):
    def test(self):
        s = make_service()
        rows = Reports(s).daily_revenue(days=days)
        self.assertEqual(len(rows), days)
        self.assertTrue(all(r["total_cents"] == 0 for r in rows))
    return test


for _days in (1, 7, 14, 30, 90):
    setattr(ReportWindowMatrix, f"test_window_{_days}",
            _window_case(_days))


class AbilityMatrix(unittest.TestCase):
    pass


def _ability_case(level):
    def test(self):
        s = make_service()
        customer = s.add_customer("X", ability_level=level)
        self.assertEqual(customer["ability_level"], level)
    return test


for _level in ("beginner", "intermediate", "advanced", "expert",
               "unknown"):
    setattr(AbilityMatrix, f"test_ability_{_level}",
            _ability_case(_level))


class StaffRoleMatrix(unittest.TestCase):
    pass


def _role_case(role):
    def test(self):
        s = make_service()
        member = s.add_staff("X", role=role, hourly_rate_cents=2000)
        self.assertEqual(member["role"], role)
    return test


for _role in ("technician", "senior_technician", "rental_agent",
              "sales", "manager"):
    setattr(StaffRoleMatrix, f"test_role_{_role}", _role_case(_role))


class ServiceCatalogMatrix(unittest.TestCase):
    """Each seeded service can be booked and priced."""

    def test_each_service_books(self):
        s = make_service()
        customer = seed_customer(s)
        tech, _ = seed_staff(s)
        s.seed_service_catalog()
        for service in s.list_services():
            job = s.create_job(customer_id=customer["id"],
                               customer_equipment="Skis",
                               services=[{"code": service["code"]}],
                               technician_id=tech["id"])
            self.assertEqual(job["total_cents"],
                             service["price_cents"], service["code"])
            self.assertEqual(job["estimated_minutes"],
                             service["estimated_minutes"])


class MultiItemMatrix(unittest.TestCase):
    pass


def _multi_case(count):
    def test(self):
        s = make_service()
        customer = seed_customer(s)
        items = []
        for idx in range(count):
            equip = seed_equipment(s, f"EQ-{idx:03d}",
                                   rate_day_cents=1000,
                                   deposit_cents=500)
            items.append({"equipment_id": equip["id"]})
        start = s.now()
        rental = s.create_rental(customer["id"], items, start,
                                 start + timedelta(hours=24))
        self.assertEqual(rental["subtotal_cents"], 1000 * count)
        self.assertEqual(rental["deposit_required_cents"],
                         500 * count)
        s.record_payment("rental", rental["id"], 500 * count,
                         kind="deposit")
        s.checkout_rental(rental["id"])
        returned = s.return_rental(rental["id"])
        self.assertEqual(returned["unreturned_items"], 0)
    return test


for _count in (1, 2, 3, 5, 8):
    setattr(MultiItemMatrix, f"test_items_{_count}",
            _multi_case(_count))


class DiscountCapMatrix(unittest.TestCase):
    pass


def _cap_case(cap_bps, discount_bps, ok):
    def test(self):
        s = make_service()
        s.set_setting("max_discount_bps", cap_bps)
        customer = seed_customer(s)
        equip = seed_equipment(s)
        if ok:
            rental = make_rental(s, customer["id"], equip["id"],
                                 discount_bps=discount_bps,
                                 discount_reason="cap test")
            self.assertGreaterEqual(rental["total_cents"], 0)
        else:
            with self.assertRaises(ValidationError):
                make_rental(s, customer["id"], equip["id"],
                            discount_bps=discount_bps,
                            discount_reason="cap test")
    return test


for _idx, (_cap, _disc, _ok) in enumerate([
        (5000, 5000, True), (5000, 5100, False), (1000, 1000, True),
        (1000, 2000, False), (0, 100, False), (10000, 10000, True)]):
    setattr(DiscountCapMatrix, f"test_cap_{_idx}",
            _cap_case(_cap, _disc, _ok))


class ExtensionMatrix(unittest.TestCase):
    pass


def _extension_case(extra_hours, expected_subtotal):
    def test(self):
        s = make_service()
        customer = seed_customer(s)
        equip = seed_equipment(s)  # day rate 4000
        rental = make_rental(s, customer["id"], equip["id"],
                             hours=24)
        extended = s.extend_rental(
            rental["id"],
            s.now() + timedelta(hours=24 + extra_hours))
        self.assertEqual(extended["subtotal_cents"],
                         expected_subtotal)
    return test


for _idx, (_extra, _subtotal) in enumerate([
        (1, 8000), (24, 8000), (25, 12000), (48, 12000),
        (72, 16000)]):
    setattr(ExtensionMatrix, f"test_extend_{_idx}",
            _extension_case(_extra, _subtotal))


if __name__ == "__main__":
    unittest.main()
