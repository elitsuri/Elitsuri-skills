import unittest
from datetime import date, timedelta

from optidesk.errors import ConflictError, NotFoundError, ValidationError
from optidesk.services import OptiService
from optidesk.store import Store


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.svc = OptiService(self.store)

    def tearDown(self):
        self.store.close()


class CustomerTests(ServiceTestCase):
    def test_add_and_get(self):
        cid = self.svc.add_customer("Alice Example", phone="050-1234567",
                                    email="alice@example.com",
                                    birth_year=1990)
        row = self.svc.get_customer(cid)
        self.assertEqual(row["name"], "Alice Example")
        self.assertEqual(row["active"], 1)

    def test_name_required(self):
        for bad in ("", "   ", None, 42):
            with self.assertRaises(ValidationError):
                self.svc.add_customer(bad)

    def test_bad_phone_and_email(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("A", phone="call me")
        with self.assertRaises(ValidationError):
            self.svc.add_customer("A", email="not-an-email")

    def test_birth_year_bounds(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("A", birth_year=1899)
        with self.assertRaises(ValidationError):
            self.svc.add_customer("A", birth_year=date.today().year + 1)

    def test_search_and_active_filter(self):
        self.svc.add_customer("Alice Example")
        bob = self.svc.add_customer("Bob Example")
        self.svc.set_customer_active(bob, False)
        self.assertEqual(len(self.svc.list_customers(search="alice")), 1)
        self.assertEqual(
            len(self.svc.list_customers(active_only=True)), 1)

    def test_search_wildcards_are_literal(self):
        self.svc.add_customer("100% Optical Fan")
        self.svc.add_customer("Other Person")
        rows = self.svc.list_customers(search="100%")
        self.assertEqual(len(rows), 1)

    def test_get_missing(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_customer(999)

    def test_control_characters_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_customer("Bad\x01Name")


class CatalogTests(ServiceTestCase):
    def test_optometrist_default_hours(self):
        oid = self.svc.add_optometrist("Dr Example")
        row = self.svc.get_optometrist(oid)
        self.assertIn("6", row["working_hours"])
        self.assertNotIn("5", row["working_hours"])

    def test_optometrist_custom_hours(self):
        oid = self.svc.add_optometrist(
            "Dr Example", working_hours={"0": "08:00-12:00"})
        self.assertEqual(self.svc.get_optometrist(oid)["working_hours"],
                         {"0": "08:00-12:00"})

    def test_exam_type_validation(self):
        with self.assertRaises(ValidationError):
            self.svc.add_exam_type("Exam", 0, 1000)
        with self.assertRaises(ValidationError):
            self.svc.add_exam_type("Exam", 30, -1)

    def test_supplier_kind_validation(self):
        with self.assertRaises(ValidationError):
            self.svc.add_supplier("Lab", kind="spaceship")
        sid = self.svc.add_supplier("Lab", kind="lab")
        self.assertEqual(self.svc.get_supplier(sid)["kind"], "lab")

    def test_lens_type_and_index_validation(self):
        with self.assertRaises(ValidationError):
            self.svc.add_lens("Lens", 1000, lens_type="magic")
        with self.assertRaises(ValidationError):
            self.svc.add_lens("Lens", 1000, refractive_index="abc")
        with self.assertRaises(ValidationError):
            self.svc.add_lens("Lens", 1000, refractive_index="3.00")
        lid = self.svc.add_lens("Progressive", 1000,
                                lens_type="progressive",
                                refractive_index="1.67")
        self.assertEqual(self.svc.get_lens(lid)["lens_type"],
                         "progressive")


class PrescriptionTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.customer = self.svc.add_customer("Alice Example")

    def test_add_and_decorate(self):
        rid = self.svc.add_prescription(
            self.customer, "-2.50", "-2.75", r_cyl="-0.75", r_axis=180,
            l_cyl="-0.50", l_axis=175, pd_mm="63.5",
            issued_on="2026-01-15")
        row = self.svc.get_prescription(rid)
        self.assertEqual(row["r_sph"], "-2.50")
        self.assertEqual(row["r_sph_q"], -10)
        self.assertEqual(row["pd_mm"], "63.5")
        self.assertEqual(row["expires_on"], "2028-01-15")

    def test_axis_rules_enforced(self):
        with self.assertRaises(ValidationError):
            self.svc.add_prescription(self.customer, "-2.50", "-2.50",
                                      r_cyl="-0.75")
        with self.assertRaises(ValidationError):
            self.svc.add_prescription(self.customer, "-2.50", "-2.50",
                                      r_axis=90)

    def test_off_step_power_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_prescription(self.customer, "-2.30", "-2.50")

    def test_negative_add_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_prescription(self.customer, "0", "0",
                                      r_add="-1.00")

    def test_expiry_before_issue_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_prescription(
                self.customer, "0", "0", issued_on="2026-06-01",
                expires_on="2026-01-01")

    def test_custom_valid_months(self):
        rid = self.svc.add_prescription(
            self.customer, "0", "0", issued_on="2026-01-31",
            valid_months=12)
        self.assertEqual(self.svc.get_prescription(rid)["expires_on"],
                         "2027-01-31")

    def test_missing_customer(self):
        with self.assertRaises(NotFoundError):
            self.svc.add_prescription(999, "0", "0")

    def test_history_newest_first_and_latest(self):
        self.svc.add_prescription(self.customer, "-1.00", "-1.00",
                                  issued_on="2024-01-01")
        newest = self.svc.add_prescription(
            self.customer, "-1.50", "-1.50", issued_on="2026-01-01")
        history = self.svc.list_prescriptions(self.customer)
        self.assertEqual([r["id"] for r in history],
                         [newest, history[1]["id"]])
        self.assertEqual(
            self.svc.latest_prescription(self.customer)["id"], newest)

    def test_latest_none_without_prescription(self):
        other = self.svc.add_customer("Bob Example")
        self.assertIsNone(self.svc.latest_prescription(other))

    def test_recall_only_latest_per_customer(self):
        today = date.today()
        old = (today - timedelta(days=800)).isoformat()
        self.svc.add_prescription(self.customer, "-1.00", "-1.00",
                                  issued_on=old)  # expired, superseded
        self.svc.add_prescription(
            self.customer, "-1.25", "-1.25",
            issued_on=(today - timedelta(days=10)).isoformat())
        self.assertEqual(self.svc.expiring_prescriptions(30), [])

    def test_recall_includes_expired_and_soon(self):
        today = date.today()
        self.svc.add_prescription(
            self.customer, "-1.00", "-1.00",
            issued_on=(today - timedelta(days=740)).isoformat())
        other = self.svc.add_customer("Bob Example")
        self.svc.add_prescription(
            other, "-1.00", "-1.00",
            issued_on=(today - timedelta(days=720)).isoformat())
        rows = self.svc.expiring_prescriptions(within_days=30)
        self.assertEqual(len(rows), 2)
        self.assertLess(rows[0]["days_until_expiry"], 0)
        self.assertGreaterEqual(rows[1]["days_until_expiry"], 0)

    def test_recall_skips_inactive_customers(self):
        today = date.today()
        self.svc.add_prescription(
            self.customer, "-1.00", "-1.00",
            issued_on=(today - timedelta(days=740)).isoformat())
        self.svc.set_customer_active(self.customer, False)
        self.assertEqual(self.svc.expiring_prescriptions(30), [])


class FrameStockTests(ServiceTestCase):
    def test_add_frame_records_opening_stock(self):
        fid = self.svc.add_frame("Brand", "Model", 50000, stock_qty=3)
        movements = self.svc.list_stock_movements(fid)
        self.assertEqual(len(movements), 1)
        self.assertEqual(movements[0]["reason"], "initial")
        self.assertEqual(movements[0]["delta"], 3)

    def test_add_frame_zero_stock_no_movement(self):
        fid = self.svc.add_frame("Brand", "Model", 50000)
        self.assertEqual(self.svc.list_stock_movements(fid), [])

    def test_adjust_stock_audited(self):
        fid = self.svc.add_frame("Brand", "Model", 50000, stock_qty=2)
        row = self.svc.adjust_stock(fid, 5, reason="restock",
                                    note="Delivery")
        self.assertEqual(row["stock_qty"], 7)
        reasons = [m["reason"] for m in self.svc.list_stock_movements(fid)]
        self.assertEqual(reasons, ["initial", "restock"])

    def test_adjust_stock_cannot_go_negative(self):
        fid = self.svc.add_frame("Brand", "Model", 50000, stock_qty=1)
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(fid, -2, reason="damage")
        self.assertEqual(self.svc.get_frame(fid)["stock_qty"], 1)

    def test_adjust_stock_zero_delta_rejected(self):
        fid = self.svc.add_frame("Brand", "Model", 50000)
        with self.assertRaises(ValidationError):
            self.svc.adjust_stock(fid, 0)

    def test_adjust_stock_bad_reason(self):
        fid = self.svc.add_frame("Brand", "Model", 50000)
        with self.assertRaises(ValidationError):
            self.svc.adjust_stock(fid, 1, reason="magic")

    def test_low_stock(self):
        self.svc.add_frame("A", "One", 1000, stock_qty=1, reorder_level=2)
        self.svc.add_frame("B", "Two", 1000, stock_qty=9, reorder_level=2)
        rows = self.svc.low_stock_frames()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["brand"], "A")

    def test_frame_missing_supplier(self):
        with self.assertRaises(NotFoundError):
            self.svc.add_frame("A", "One", 1000, supplier_id=999)

    def test_frame_negative_price_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_frame("A", "One", -100)


if __name__ == "__main__":
    unittest.main()
