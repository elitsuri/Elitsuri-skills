import unittest

from helpers import (make_service, seed_catalog, seed_customer,
                     seed_inventory, seed_staff)
from keydesk import ConflictError, NotFoundError, ValidationError
from keydesk import domain as d


class DomainTests(unittest.TestCase):
    def test_bps_half_up(self):
        self.assertEqual(d.bps_of(10000, 5000), 5000)
        self.assertEqual(d.bps_of(1, 5000), 1)  # 0.5 rounds up
        self.assertEqual(d.bps_of(333, 3333), 111)

    def test_vat_split(self):
        self.assertEqual(d.vat_split(12000, 2000), (10000, 2000))
        self.assertEqual(d.vat_split(10000, 0), (10000, 0))
        net, vat = d.vat_split(9999, 2000)
        self.assertEqual(net + vat, 9999)

    def test_vin_rules(self):
        self.assertEqual(d.validate_vin("1hgcm82633a004352"),
                         "1HGCM82633A004352")
        for bad in ("1HGCM82633A00435", "1HGCM82633A0043522",
                    "IHGCM82633A004352", "1HGCM82633A00435O",
                    "1HGCM82633A00435Q"):
            with self.assertRaises(ValidationError):
                d.validate_vin(bad)
        self.assertEqual(d.validate_vin(""), "")

    def test_money_rejects_float_and_bool(self):
        for bad in (10.5, True, "100", None):
            with self.assertRaises(ValidationError):
                d.require_money(bad, "x")
        with self.assertRaises(ValidationError):
            d.require_money(-1, "x")

    def test_currency_and_code(self):
        self.assertEqual(d.validate_currency("usd"), "USD")
        with self.assertRaises(ValidationError):
            d.validate_currency("US")
        with self.assertRaises(ValidationError):
            d.validate_code("has space")

    def test_phone_normalization(self):
        self.assertEqual(d.normalize_phone("(555) 020-1"), "5550201")


class CustomerTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()

    def test_add_and_get(self):
        c = seed_customer(self.s)
        self.assertEqual(self.s.get_customer(c["id"])["name"],
                         "Emma Wilson")

    def test_contact_required(self):
        with self.assertRaises(ValidationError):
            self.s.add_customer("No Contact")

    def test_bad_email_and_phone(self):
        with self.assertRaises(ValidationError):
            self.s.add_customer("X", email="not-an-email")
        with self.assertRaises(ValidationError):
            self.s.add_customer("X", phone="12")

    def test_phone_unique_format_insensitive(self):
        seed_customer(self.s, phone="555-0201")
        with self.assertRaises(ConflictError):
            self.s.add_customer("Other", phone="(555) 0201")

    def test_email_unique_case_insensitive(self):
        seed_customer(self.s, email="emma@example.com")
        with self.assertRaises(ConflictError):
            self.s.add_customer("Other", email="EMMA@example.com")

    def test_update_and_credit_floor(self):
        c = seed_customer(self.s, credit_limit_cents=10000)
        updated = self.s.update_customer(c["id"], name="Emma W.")
        self.assertEqual(updated["name"], "Emma W.")
        with self.assertRaises(ValidationError):
            self.s.update_customer(c["id"], bogus=1)

    def test_deactivate_blocked_by_open_job(self):
        seed_catalog(self.s)
        c = seed_customer(self.s)
        from helpers import make_job
        make_job(self.s, c["id"])
        with self.assertRaises(ConflictError):
            self.s.deactivate_customer(c["id"])

    def test_deactivate_and_contact_reuse(self):
        c = seed_customer(self.s)
        self.s.deactivate_customer(c["id"])
        # Inactive customer's phone may be reused.
        c2 = self.s.add_customer("New Emma", phone="555-0201")
        self.assertNotEqual(c2["id"], c["id"])

    def test_search(self):
        seed_customer(self.s)
        seed_customer(self.s, name="Liam Carter", phone="555-9001",
                      email="liam@example.com")
        self.assertEqual(len(self.s.list_customers(search="liam")),
                         1)
        self.assertEqual(len(self.s.list_customers()), 2)

    def test_not_found(self):
        with self.assertRaises(NotFoundError):
            self.s.get_customer(999)

    def test_statement(self):
        seed_catalog(self.s)
        c = seed_customer(self.s)
        from helpers import make_job
        make_job(self.s, c["id"])
        statement = self.s.customer_statement(c["id"])
        self.assertEqual(len(statement["jobs"]), 1)
        self.assertEqual(
            statement["open_balance_by_currency"]["USD"], 1800)


class StaffTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.master, self.smith, self.counter = seed_staff(self.s)

    def test_roles_validated(self):
        with self.assertRaises(ValidationError):
            self.s.add_staff("X", role="wizard")

    def test_expiry_warnings_missing_and_expiring(self):
        # Counter has no licence/insurance on file; smith insurance
        # expires 2026-12-31 (within 60 days of 2026-03-02? no).
        warnings = self.s.staff_expiry_warnings()
        missing = [w for w in warnings if w["state"] == "missing"]
        self.assertEqual(len(missing), 2)  # counter licence+insurance
        self.s.clock.advance_days(300)  # 2026-12-27
        warnings = self.s.staff_expiry_warnings()
        states = {(w["name"], w["kind"]): w["state"]
                  for w in warnings}
        self.assertEqual(states[("Devon Price", "insurance")],
                         "expiring")
        self.s.clock.advance_days(30)
        warnings = self.s.staff_expiry_warnings()
        states = {(w["name"], w["kind"]): w["state"]
                  for w in warnings}
        self.assertEqual(states[("Devon Price", "insurance")],
                         "expired")

    def test_update_rates(self):
        updated = self.s.update_staff(self.smith["id"],
                                      hourly_rate_cents=3500)
        self.assertEqual(updated["hourly_rate_cents"], 3500)
        with self.assertRaises(ValidationError):
            self.s.update_staff(self.smith["id"],
                                licence_expires_on="not-a-date")

    def test_deactivate_blocked_by_assignment(self):
        seed_catalog(self.s)
        c = seed_customer(self.s)
        from helpers import make_job
        job = make_job(self.s, c["id"])
        self.s.assign_job(job["id"], self.smith["id"],
                          stage="key_cutting")
        with self.assertRaises(ConflictError):
            self.s.deactivate_staff(self.smith["id"])


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)

    def test_duplicate_code(self):
        with self.assertRaises(ConflictError):
            self.s.add_service("KEY-HOUSE", "Again", "key_cutting",
                               "key", 100, 0)

    def test_code_upper_cased(self):
        svc = self.s.add_service("key-safe", "Safe key",
                                 "key_cutting", "key", 1500, 1)
        self.assertEqual(svc["code"], "KEY-SAFE")
        self.assertEqual(
            self.s.get_service_by_code("key-safe")["id"], svc["id"])

    def test_retired_code_never_reused(self):
        svc = self.s.get_service_by_code("KEY-HOUSE")
        self.s.deactivate_service(svc["id"])
        with self.assertRaises(ConflictError):
            self.s.add_service("KEY-HOUSE", "New", "key_cutting",
                               "key", 100, 0)

    def test_price_change_does_not_rewrite_job(self):
        c = seed_customer(self.s)
        from helpers import make_job
        job = make_job(self.s, c["id"])
        svc = self.s.get_service_by_code("KEY-HOUSE")
        self.s.update_service(svc["id"], price_cents=5000)
        self.assertEqual(self.s.job_detail(job["id"])["total_cents"],
                         1800)

    def test_invalid_category_unit(self):
        with self.assertRaises(ValidationError):
            self.s.add_service("X1", "X", "nope", "key", 1, 0)
        with self.assertRaises(ValidationError):
            self.s.add_service("X1", "X", "other", "parsec", 1, 0)


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.kw1, self.restricted, self.padlock, self.lube = \
            seed_inventory(self.s)

    def test_blank_needs_keyway(self):
        with self.assertRaises(ValidationError):
            self.s.add_inventory_item("BLANK-X", "X", "key_blank")

    def test_duplicate_and_retired_sku(self):
        with self.assertRaises(ConflictError):
            self.s.add_inventory_item("BLANK-KW1", "Again")
        self.s.adjust_stock(self.lube["id"], -2, "adjust")
        self.s.deactivate_inventory_item(self.lube["id"])
        with self.assertRaises(ConflictError):
            self.s.add_inventory_item("LUBE", "New lube")

    def test_stock_never_negative(self):
        with self.assertRaises(ConflictError):
            self.s.adjust_stock(self.kw1["id"], -101, "adjust")
        self.assertEqual(
            self.s.get_inventory_item(self.kw1["id"])["quantity"],
            100)

    def test_moves_logged_with_balance(self):
        self.s.receive_stock(self.kw1["id"], 50)
        moves = self.s.list_stock_moves(item_id=self.kw1["id"])
        self.assertEqual(moves[-1]["balance_after"], 150)
        self.assertEqual(moves[-1]["reason"], "receive")

    def test_low_stock(self):
        low = {i["sku"] for i in self.s.low_stock()}
        self.assertIn("LUBE", low)
        self.assertNotIn("BLANK-KW1", low)

    def test_consume_on_job(self):
        c = seed_customer(self.s)
        from helpers import make_job
        job = make_job(self.s, c["id"])
        self.s.advance_job(job["id"], "assessed")
        self.s.consume_stock(self.kw1["id"], 2, job["id"])
        self.assertEqual(
            self.s.get_inventory_item(self.kw1["id"])["quantity"],
            98)

    def test_consume_blocked_before_work(self):
        c = seed_customer(self.s)
        from helpers import make_job
        job = make_job(self.s, c["id"])  # received
        with self.assertRaises(ConflictError):
            self.s.consume_stock(self.kw1["id"], 1, job["id"])

    def test_restricted_blank_needs_authorization(self):
        c = seed_customer(self.s)
        from helpers import make_job
        job = make_job(self.s, c["id"])
        self.s.advance_job(job["id"], "assessed")
        with self.assertRaises(ConflictError):
            self.s.consume_stock(self.restricted["id"], 1,
                                 job["id"])
        self.s.consume_stock(self.restricted["id"], 1, job["id"],
                             authorization_note="System HARBOR-01")
        self.assertEqual(self.s.get_inventory_item(
            self.restricted["id"])["quantity"], 19)

    def test_restricted_blank_ok_on_master_job(self):
        c = seed_customer(self.s)
        system = self.s.add_master_system("SYS-1", "Tower", levels=3)
        job = self.s.create_job(
            c["id"], "master_key",
            [{"service_code": "MASTER", "quantity": 2}],
            master_system_id=system["id"])
        self.s.advance_job(job["id"], "assessed")
        self.s.consume_stock(self.restricted["id"], 2, job["id"])
        self.assertEqual(self.s.get_inventory_item(
            self.restricted["id"])["quantity"], 18)


class MasterKeyTests(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        self.customer = seed_customer(
            self.s, name="Harbor Property Group", phone="555-0210",
            email="ops@harbor.example.com")
        self.system = self.s.add_master_system(
            "HARBOR-01", "Harbor Apartments",
            customer_id=self.customer["id"], levels=3,
            restricted_blanks=True)

    def test_issue_levels(self):
        # levels=3 -> master, sub_master, change (no grand_master)
        with self.assertRaises(ValidationError):
            self.s.issue_key(self.system["id"], "grand_master",
                             "Manager")
        key = self.s.issue_key(self.system["id"], "master",
                               "Property Manager",
                               key_code_ref="MK-1")
        self.assertTrue(key["tag_code"].startswith("KEY-"))
        self.assertEqual(key["status"], "issued")

    def test_same_code_two_holders_blocked(self):
        self.s.issue_key(self.system["id"], "change", "Unit 1",
                         key_code_ref="C-101")
        with self.assertRaises(ConflictError):
            self.s.issue_key(self.system["id"], "change", "Unit 2",
                             key_code_ref="C-101")

    def test_return_lost_destroy_and_tag_retired(self):
        k1 = self.s.issue_key(self.system["id"], "change", "Unit 1")
        returned = self.s.return_key(k1["id"])
        self.assertEqual(returned["status"], "returned")
        with self.assertRaises(ConflictError):
            self.s.return_key(k1["id"])
        k2 = self.s.issue_key(self.system["id"], "change", "Unit 2")
        self.assertNotEqual(k1["tag_code"], k2["tag_code"])
        self.s.report_key_lost(k2["id"])
        self.assertEqual(len(self.s.outstanding_keys()), 0)
        lost = self.s.list_key_registry(status="lost")
        self.assertEqual(len(lost), 1)

    def test_deactivate_blocked_while_issued(self):
        self.s.issue_key(self.system["id"], "change", "Unit 1")
        with self.assertRaises(ConflictError):
            self.s.deactivate_master_system(self.system["id"])

    def test_shrink_hierarchy_blocked(self):
        self.s.issue_key(self.system["id"], "master", "Manager")
        with self.assertRaises(ConflictError):
            self.s.update_master_system(self.system["id"], levels=1)

    def test_duplicate_system_code(self):
        with self.assertRaises(ConflictError):
            self.s.add_master_system("HARBOR-01", "Again")


if __name__ == "__main__":
    unittest.main()
