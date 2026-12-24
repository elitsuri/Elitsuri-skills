import unittest

from helpers import (advance_to_ready, make_job, make_service,
                     seed_bike, seed_catalog, seed_customer,
                     seed_parts, seed_staff)
from bikedesk.errors import BikeDeskError


class RetailBase(unittest.TestCase):
    def setUp(self):
        self.s = make_service()
        seed_catalog(self.s)
        self.chain, self.pads, self.tube, self.helmet = \
            seed_parts(self.s)
        seed_staff(self.s)
        self.customer = seed_customer(self.s)


class RetailTests(RetailBase):
    def test_sale_decrements_stock_and_totals(self):
        sale = self.s.create_sale(
            [{"sku": "CHAIN-11S", "quantity": 2},
             {"sku": "TUBE-700C", "quantity": 1}],
            customer_id=self.customer["id"])
        self.assertEqual(sale["total_cents"], 2 * 3499 + 899)
        self.assertEqual(self.s.get_part(self.chain["id"])["stock"],
                         22)

    def test_sale_insufficient_stock_all_or_nothing(self):
        with self.assertRaises(BikeDeskError):
            self.s.create_sale([{"sku": "CHAIN-11S", "quantity": 1},
                                {"sku": "HELMET-M", "quantity": 99}])
        self.assertEqual(self.s.get_part(self.chain["id"])["stock"],
                         24)
        self.assertEqual(self.s.list_sales(), [])

    def test_sale_discount_bps(self):
        sale = self.s.create_sale([{"sku": "HELMET-M", "quantity": 1}],
                                  discount_bps=1000)
        self.assertEqual(sale["discount_cents"], 800)  # 799.9 -> 800
        self.assertEqual(sale["total_cents"], 7199)

    def test_sale_discount_both_forms_rejected(self):
        with self.assertRaises(BikeDeskError):
            self.s.create_sale([{"sku": "HELMET-M", "quantity": 1}],
                               discount_cents=100, discount_bps=100)

    def test_sale_idempotent(self):
        first = self.s.create_sale([{"sku": "TUBE-700C",
                                     "quantity": 1}],
                                   idempotency_key="sale1")
        second = self.s.create_sale([{"sku": "TUBE-700C",
                                      "quantity": 1}],
                                    idempotency_key="sale1")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(self.s.get_part(self.tube["id"])["stock"],
                         59)

    def test_return_exact_discounted_share(self):
        sale = self.s.create_sale(
            [{"sku": "CHAIN-11S", "quantity": 3}],
            customer_id=self.customer["id"], discount_cents=1000)
        self.s.record_payment("sale", sale["id"], sale["total_cents"])
        line = sale["lines"][0]
        result = self.s.return_sale_line(sale["id"], line["id"], 1)
        # Net 9497 over 3 units: first share rounds to 3166.
        self.assertEqual(result["return_amount_cents"], 3166)
        result = self.s.return_sale_line(sale["id"], line["id"], 2)
        self.assertEqual(result["return_amount_cents"], 9497 - 3166)
        self.assertEqual(result["status"], "returned")
        self.assertEqual(result["total_cents"], 0)

    def test_return_restocks_unless_damaged(self):
        sale = self.s.create_sale([{"sku": "TUBE-700C",
                                    "quantity": 2}])
        line = sale["lines"][0]
        self.s.return_sale_line(sale["id"], line["id"], 1,
                                restock=False)
        self.assertEqual(self.s.get_part(self.tube["id"])["stock"],
                         58)
        self.s.return_sale_line(sale["id"], line["id"], 1)
        self.assertEqual(self.s.get_part(self.tube["id"])["stock"],
                         59)

    def test_return_more_than_sold_rejected(self):
        sale = self.s.create_sale([{"sku": "TUBE-700C",
                                    "quantity": 1}])
        with self.assertRaises(BikeDeskError):
            self.s.return_sale_line(sale["id"], sale["lines"][0]["id"],
                                    2)

    def test_return_unpaid_sale_no_refund(self):
        sale = self.s.create_sale([{"sku": "HELMET-M",
                                    "quantity": 1}])
        result = self.s.return_sale_line(sale["id"],
                                         sale["lines"][0]["id"], 1)
        self.assertEqual(result["refund_cents"], 0)
        self.assertEqual(result["balance_cents"], 0)

    def test_return_after_invoice_auto_credits(self):
        sale = self.s.create_sale(
            [{"sku": "HELMET-M", "quantity": 1}],
            customer_id=self.customer["id"])
        self.s.record_payment("sale", sale["id"], sale["total_cents"])
        self.s.issue_invoice("sale", sale["id"])
        self.s.return_sale_line(sale["id"], sale["lines"][0]["id"], 1)
        invoices = self.s.list_invoices(target_type="sale",
                                        target_id=sale["id"])
        self.assertEqual([i["kind"] for i in invoices],
                         ["invoice", "credit"])
        self.assertEqual(invoices[1]["gross_cents"], 7999)

    def test_sale_currency_mismatch_rejected(self):
        self.s.add_part("EUR-PART", "Euro part", stock=5,
                        price_cents=100, currency="EUR")
        with self.assertRaises(BikeDeskError):
            self.s.create_sale([{"sku": "EUR-PART", "quantity": 1}])


class ClaimTests(RetailBase):
    def setUp(self):
        super().setUp()
        self.bike = seed_bike(self.s, self.customer["id"],
                              declared_value_cents=100000)
        self.job = make_job(self.s, self.customer["id"],
                            self.bike["id"])

    def test_claim_cap_from_frozen_declared_value(self):
        claim = self.s.file_claim(self.job["id"], "damage", 50000)
        self.assertEqual(claim["cap_cents"], 100000)
        self.assertEqual(claim["frozen_declared_cents"], 100000)

    def test_claim_cap_multiplier_setting_frozen(self):
        self.s.update_settings(claim_cap_multiplier_bps=5000)
        bike = seed_bike(self.s, self.customer["id"], serial="CAP1",
                         declared_value_cents=100000)
        job = make_job(self.s, self.customer["id"], bike["id"])
        claim = self.s.file_claim(job["id"], "loss", 90000)
        self.assertEqual(claim["cap_cents"], 50000)
        # Changing the setting later does not move the frozen cap.
        self.s.update_settings(claim_cap_multiplier_bps=20000)
        self.assertEqual(self.s.get_claim(claim["id"])["cap_cents"],
                         50000)

    def test_zero_cap_stays_zero(self):
        self.s.update_settings(claim_cap_multiplier_bps=0)
        bike = seed_bike(self.s, self.customer["id"], serial="ZERO1",
                         declared_value_cents=100000)
        job = make_job(self.s, self.customer["id"], bike["id"])
        claim = self.s.file_claim(job["id"], "damage", 1000)
        self.assertEqual(claim["cap_cents"], 0)
        with self.assertRaises(BikeDeskError):
            self.s.approve_claim(claim["id"], 1)

    def test_aggregate_cap_across_claims(self):
        first = self.s.file_claim(self.job["id"], "damage", 70000)
        second = self.s.file_claim(self.job["id"], "damage", 70000)
        self.s.approve_claim(first["id"], 70000)
        with self.assertRaises(BikeDeskError):
            self.s.approve_claim(second["id"], 30001)
        self.s.approve_claim(second["id"], 30000)

    def test_approve_cannot_exceed_claimed(self):
        claim = self.s.file_claim(self.job["id"], "damage", 1000)
        with self.assertRaises(BikeDeskError):
            self.s.approve_claim(claim["id"], 1001)

    def test_pay_claim_capped_at_approved(self):
        claim = self.s.file_claim(self.job["id"], "damage", 5000)
        self.s.approve_claim(claim["id"], 5000)
        with self.assertRaises(BikeDeskError):
            self.s.pay_claim(claim["id"], 5001)
        self.s.pay_claim(claim["id"], 2000)
        paid = self.s.pay_claim(claim["id"], 3000)
        self.assertEqual(paid["status"], "paid")

    def test_partially_paid_claim_cannot_be_rejected(self):
        claim = self.s.file_claim(self.job["id"], "damage", 5000)
        self.s.approve_claim(claim["id"], 5000)
        self.s.pay_claim(claim["id"], 1000)
        with self.assertRaises(BikeDeskError):
            self.s.reject_claim(claim["id"])
        with self.assertRaises(BikeDeskError):
            self.s.investigate_claim(claim["id"])

    def test_reject_open_claim(self):
        claim = self.s.file_claim(self.job["id"], "theft", 5000)
        rejected = self.s.reject_claim(claim["id"])
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(rejected["approved_cents"], 0)

    def test_claim_on_cancelled_job_rejected(self):
        self.s.cancel_job(self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.file_claim(self.job["id"], "damage", 1000)


class UnclaimedTests(RetailBase):
    def setUp(self):
        super().setUp()
        self.bike = seed_bike(self.s, self.customer["id"])
        self.job = make_job(self.s, self.customer["id"],
                            self.bike["id"])
        advance_to_ready(self.s, self.job["id"])

    def test_storage_free_period(self):
        self.s.clock.advance_days(14)
        result = self.s.accrue_storage(self.job["id"])
        self.assertEqual(result["accrued_cents"], 0)

    def test_storage_accrues_per_day_after_free(self):
        self.s.clock.advance_days(20)
        result = self.s.accrue_storage(self.job["id"])
        self.assertEqual(result["accrued_cents"], 6 * 500)
        self.assertEqual(result["storage_cents"], 3000)

    def test_storage_accrual_idempotent_per_day(self):
        self.s.clock.advance_days(20)
        self.s.accrue_storage(self.job["id"])
        result = self.s.accrue_storage(self.job["id"])
        self.assertEqual(result["accrued_cents"], 0)
        self.s.clock.advance_days(1)
        result = self.s.accrue_storage(self.job["id"])
        self.assertEqual(result["accrued_cents"], 500)

    def test_mark_unclaimed_after_free_period(self):
        with self.assertRaises(BikeDeskError):
            self.s.mark_unclaimed(self.job["id"])
        self.s.clock.advance_days(15)
        job = self.s.mark_unclaimed(self.job["id"])
        self.assertEqual(job["status"], "unclaimed")
        self.assertEqual(job["storage_cents"], 500)

    def test_deliver_unclaimed_after_paying_storage(self):
        self.s.clock.advance_days(20)
        self.s.mark_unclaimed(self.job["id"])
        balance = self.s.get_job(self.job["id"])["balance_cents"]
        self.s.record_payment("job", self.job["id"], balance)
        job = self.s.deliver_job(self.job["id"])
        self.assertEqual(job["status"], "delivered")

    def test_disposal_requires_notice_warnings_grace(self):
        self.s.clock.advance_days(15)
        self.s.mark_unclaimed(self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.dispose_job(self.job["id"])
        # Warnings after the free period, then wait out notice+grace.
        for _ in range(3):
            self.s.warn_customer(self.job["id"], channel="email")
        self.s.clock.advance_days(50)  # day 65 from ready
        job = self.s.dispose_job(self.job["id"])
        self.assertEqual(job["status"], "disposed")
        self.assertEqual(job["balance_cents"], 0)
        self.assertGreater(job["write_off_cents"], 0)
        self.assertEqual(self.s.get_bike(self.bike["id"])["status"],
                         "disposed")

    def test_warnings_inside_free_period_do_not_count(self):
        for _ in range(3):
            self.s.warn_customer(self.job["id"], channel="email")
        self.s.clock.advance_days(70)
        self.s.mark_unclaimed(self.job["id"])
        with self.assertRaises(BikeDeskError):
            self.s.dispose_job(self.job["id"])

    def test_disposal_grace_after_final_warning(self):
        self.s.clock.advance_days(15)
        self.s.mark_unclaimed(self.job["id"])
        self.s.clock.advance_days(50)
        for _ in range(3):
            self.s.warn_customer(self.job["id"], channel="letter")
        with self.assertRaises(BikeDeskError):
            self.s.dispose_job(self.job["id"])  # grace not elapsed
        self.s.clock.advance_days(14)
        self.s.dispose_job(self.job["id"])

    def test_storage_status_counts(self):
        self.s.clock.advance_days(20)
        self.s.warn_customer(self.job["id"])
        status = self.s.storage_status(self.job["id"])
        self.assertEqual(status["counting_warnings"], 1)
        self.assertEqual(status["due_days_as_of"], 6)


class ReminderTests(RetailBase):
    def setUp(self):
        super().setUp()
        self.bike = seed_bike(self.s, self.customer["id"])

    def test_create_and_due(self):
        self.s.create_reminder(self.bike["id"], "2026-03-20")
        due = self.s.due_reminders()
        self.assertEqual(len(due), 1)
        self.assertFalse(due[0]["overdue"])

    def test_overdue_reminder(self):
        self.s.create_reminder(self.bike["id"], "2026-02-01")
        due = self.s.due_reminders()
        self.assertTrue(due[0]["overdue"])
        self.assertLess(due[0]["days_until_due"], 0)

    def test_far_future_not_due(self):
        self.s.create_reminder(self.bike["id"], "2027-03-02")
        self.assertEqual(self.s.due_reminders(), [])

    def test_complete_and_dismiss(self):
        first = self.s.create_reminder(self.bike["id"], "2026-03-10")
        second = self.s.create_reminder(self.bike["id"], "2026-03-11",
                                        kind="chain")
        self.s.complete_reminder(first["id"])
        self.s.complete_reminder(second["id"], dismiss=True)
        self.assertEqual(self.s.due_reminders(), [])
        with self.assertRaises(BikeDeskError):
            self.s.complete_reminder(first["id"])

    def test_bad_reminder_kind(self):
        with self.assertRaises(BikeDeskError):
            self.s.create_reminder(self.bike["id"], "2026-03-10",
                                   kind="wash")


if __name__ == "__main__":
    unittest.main()
