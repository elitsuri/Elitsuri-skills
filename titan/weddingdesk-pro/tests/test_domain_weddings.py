"""Domain validation, settings, weddings pipeline, vendors."""
from datetime import date

from helpers import (ConflictError, NotFoundError, ValidationError,
                     WeddingTestCase)
from weddingdesk import domain as d


class TestDomain(WeddingTestCase):
    def test_percent_of_half_up(self):
        self.assertEqual(d.percent_of(10001, 30), 3000)
        self.assertEqual(d.percent_of(10005, 10), 1001)  # 1000.5 -> up

    def test_percent_of_negative(self):
        self.assertEqual(d.percent_of(-10005, 10), -1001)

    def test_bps_of(self):
        self.assertEqual(d.bps_of(600000, 500), 30000)
        self.assertEqual(d.bps_of(333, 333), 11)

    def test_vat_split_zero(self):
        self.assertEqual(d.vat_split(12345, 0), (12345, 0))

    def test_vat_split_20_percent(self):
        net, vat = d.vat_split(12000, 2000)
        self.assertEqual((net, vat), (10000, 2000))

    def test_add_vat(self):
        self.assertEqual(d.add_vat(10000, 2000), (12000, 2000))

    def test_parse_money_plain(self):
        self.assertEqual(d.parse_money("1250"), 125000)

    def test_parse_money_decimal(self):
        self.assertEqual(d.parse_money("1250.5"), 125050)
        self.assertEqual(d.parse_money("1,250.56"), 125056)

    def test_parse_money_negative(self):
        self.assertEqual(d.parse_money("-3.25"), -325)

    def test_parse_money_int_passthrough(self):
        self.assertEqual(d.parse_money(42), 42)

    def test_parse_money_rejects_float_text(self):
        for bad in ("1.234", "abc", "", "1.2.3", "$5"):
            with self.assertRaises(ValidationError):
                d.parse_money(bad)

    def test_format_money(self):
        self.assertEqual(d.format_money(125056, "USD"), "USD 1,250.56")
        self.assertEqual(d.format_money(-325, "EUR"), "-EUR 3.25")

    def test_refund_tiers(self):
        self.assertEqual(d.refund_percent(365), 100)
        self.assertEqual(d.refund_percent(180), 100)
        self.assertEqual(d.refund_percent(179), 75)
        self.assertEqual(d.refund_percent(90), 75)
        self.assertEqual(d.refund_percent(89), 50)
        self.assertEqual(d.refund_percent(60), 50)
        self.assertEqual(d.refund_percent(59), 25)
        self.assertEqual(d.refund_percent(30), 25)
        self.assertEqual(d.refund_percent(29), 10)
        self.assertEqual(d.refund_percent(14), 10)
        self.assertEqual(d.refund_percent(13), 0)
        self.assertEqual(d.refund_percent(-5), 0)

    def test_months_before(self):
        self.assertEqual(d.months_before(date(2026, 9, 12), 12),
                         date(2025, 9, 12))
        self.assertEqual(d.months_before(date(2026, 3, 31), 1),
                         date(2026, 2, 28))

    def test_parse_date_rejects_garbage(self):
        with self.assertRaises(ValidationError):
            d.parse_date("12/09/2026")

    def test_parse_timestamp_naive_gets_utc(self):
        parsed = d.parse_timestamp("2026-09-12T16:00:00")
        self.assertEqual(parsed.utcoffset().total_seconds(), 0)

    def test_parse_timestamp_z(self):
        self.assertEqual(
            d.parse_timestamp("2026-09-12T16:00:00Z").hour, 16)

    def test_time_of_day(self):
        self.assertEqual(d.parse_time_of_day("16:30"), 990)
        self.assertEqual(d.format_time_of_day(990), "16:30")
        with self.assertRaises(ValidationError):
            d.parse_time_of_day("24:00")

    def test_require_int_rejects_bool_and_float(self):
        for bad in (True, 1.5, "3"):
            with self.assertRaises(ValidationError):
                d.require_int(bad, "x")

    def test_validate_currency(self):
        self.assertEqual(d.validate_currency("eur"), "EUR")
        with self.assertRaises(ValidationError):
            d.validate_currency("EURO")

    def test_error_codes_stable(self):
        try:
            d.require_text("", "name")
        except ValidationError as exc:
            self.assertEqual(exc.code, "REQUIRED")
        else:
            self.fail("expected ValidationError")


class TestSettings(WeddingTestCase):
    def test_defaults(self):
        settings = self.svc.settings()
        self.assertEqual(settings["currency"], "USD")
        self.assertEqual(settings["deposit_percent"], "30")

    def test_update_settings(self):
        self.svc.update_settings(currency="EUR", vat_bps="2000")
        self.assertEqual(self.svc.settings()["currency"], "EUR")
        self.assertEqual(self.svc.settings()["vat_bps"], "2000")

    def test_unknown_setting_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(nope="1")

    def test_setting_range_enforced(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(deposit_percent="101")

    def test_setting_not_integer_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_settings(vat_bps="lots")


class TestWeddings(WeddingTestCase):
    def test_add_wedding_defaults(self):
        wedding = self.svc.add_wedding("Alex Ray")
        self.assertEqual(wedding["status"], "lead")
        self.assertEqual(wedding["currency"], "USD")
        self.assertEqual(wedding["contingency_percent"], 10)

    def test_partner1_required(self):
        with self.assertRaises(ValidationError):
            self.svc.add_wedding("  ")

    def test_bad_email_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_wedding(email="not-an-email")

    def test_bad_status_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_wedding(status="maybe")

    def test_bad_package_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_wedding(package_tier="mega")

    def test_bad_source_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_wedding(source="telepathy")

    def test_negative_price_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_wedding(package_price_cents=-1)

    def test_guest_estimate_over_capacity_rejected(self):
        with self.assertRaises(ConflictError):
            self.make_wedding(guest_estimate=200, venue_capacity=180)

    def test_update_wedding(self):
        updated = self.svc.update_wedding(
            self.wedding["id"], venue_name="Lakeside", guest_estimate=150)
        self.assertEqual(updated["venue_name"], "Lakeside")
        self.assertEqual(updated["guest_estimate"], 150)

    def test_update_wedding_capacity_conflict(self):
        with self.assertRaises(ConflictError):
            self.svc.update_wedding(self.wedding["id"],
                                    guest_estimate=999)

    def test_update_wedding_unknown_field(self):
        with self.assertRaises(ValidationError):
            self.svc.update_wedding(self.wedding["id"], status="lead")

    def test_get_missing_wedding(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_wedding(9999)

    def test_status_pipeline_happy(self):
        wedding = self.make_wedding(status="lead")
        for status in ("consultation", "booked", "planning",
                       "final-week", "completed"):
            wedding = self.svc.set_wedding_status(wedding["id"], status)
        self.assertEqual(wedding["status"], "completed")

    def test_status_skip_rejected(self):
        wedding = self.make_wedding(status="lead")
        with self.assertRaises(ConflictError):
            self.svc.set_wedding_status(wedding["id"], "planning")

    def test_status_same_is_noop(self):
        wedding = self.svc.set_wedding_status(self.wedding["id"],
                                              "booked")
        self.assertEqual(wedding["status"], "booked")

    def test_booking_requires_date(self):
        wedding = self.make_wedding(status="lead", wedding_date="")
        with self.assertRaises(ValidationError):
            self.svc.set_wedding_status(wedding["id"], "booked")

    def test_completed_is_terminal(self):
        wedding = self.make_wedding(status="final-week")
        self.svc.set_wedding_status(wedding["id"], "completed")
        with self.assertRaises(ConflictError):
            self.svc.set_wedding_status(wedding["id"], "lead")

    def test_cancelled_can_reopen_as_lead(self):
        wedding = self.make_wedding(status="lead")
        self.svc.set_wedding_status(wedding["id"], "cancelled")
        reopened = self.svc.set_wedding_status(wedding["id"], "lead")
        self.assertEqual(reopened["status"], "lead")

    def test_list_weddings_filter(self):
        self.make_wedding(status="lead")
        leads = self.svc.list_weddings(status="lead")
        self.assertTrue(all(w["status"] == "lead" for w in leads))
        self.assertEqual(len(leads), 1)

    def test_upcoming_weddings(self):
        soon = self.make_wedding(wedding_date="2026-03-01",
                                 status="planning")
        self.make_wedding(wedding_date="2027-06-01", status="booked")
        self.make_wedding(wedding_date="2026-02-20", status="lead")
        upcoming = self.svc.upcoming_weddings(90)
        ids = [w["id"] for w in upcoming]
        self.assertIn(soon["id"], ids)
        self.assertEqual(len(ids), 1)
        self.assertEqual(upcoming[0]["days_until"], 27)

    def test_currency_locked_after_payment(self):
        self.svc.add_payment(self.wedding["id"], amount_cents=1000)
        with self.assertRaises(ConflictError):
            self.svc.update_wedding(self.wedding["id"], currency="EUR")


class TestVendors(WeddingTestCase):
    def test_add_vendor(self):
        vendor = self.make_vendor("Petal & Stem", "florist", rating=4)
        self.assertEqual(vendor["category"], "florist")

    def test_bad_category_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_vendor(category="fireworks")

    def test_rating_range(self):
        with self.assertRaises(ValidationError):
            self.make_vendor(rating=6)

    def test_update_vendor(self):
        updated = self.svc.update_vendor(self.vendor["id"], rating=3)
        self.assertEqual(updated["rating"], 3)

    def test_list_vendors_filter(self):
        venues = self.svc.list_vendors(category="venue")
        self.assertEqual(len(venues), 1)

    def test_inactive_vendor_hidden(self):
        self.svc.update_vendor(self.vendor["id"], active=False)
        self.assertNotIn(self.vendor["id"],
                         [v["id"] for v in self.svc.list_vendors()])
        self.assertIn(self.vendor["id"], [v["id"] for v in
                                          self.svc.list_vendors(
                                              include_inactive=True)])

    def test_insurance_warning_expiring(self):
        self.make_vendor("Soon Expired", "cake",
                         insurance_expires_on="2026-02-20")
        warnings = self.svc.vendor_warnings()
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]["level"], "expiring")
        self.assertEqual(warnings[0]["days_left"], 18)

    def test_insurance_warning_expired(self):
        self.make_vendor("Lapsed", "cake",
                         insurance_expires_on="2026-01-01",
                         license_expires_on="2025-12-01")
        warnings = self.svc.vendor_warnings()
        self.assertEqual(len(warnings), 2)
        self.assertTrue(all(w["level"] == "expired" for w in warnings))

    def test_no_warning_when_far_future(self):
        self.assertEqual(self.svc.vendor_warnings(), [])

    def test_book_vendor_creates_payment_schedule(self):
        booking = self.book()
        payments = self.svc.list_payments(self.wedding["id"], "vendor")
        self.assertEqual(len(payments), 2)
        self.assertEqual(payments[0]["label"], "deposit")
        self.assertEqual(payments[0]["amount_cents"], 60000)
        self.assertEqual(payments[1]["amount_cents"], 140000)
        self.assertEqual(booking["contract_status"], "contracted")

    def test_book_vendor_deposit_over_total(self):
        with self.assertRaises(ValidationError):
            self.book(total_cents=1000, deposit_cents=2000)

    def test_book_vendor_double_booked_same_date(self):
        self.book()
        other = self.make_wedding()  # same wedding_date
        with self.assertRaises(ConflictError):
            self.book(wedding=other)

    def test_book_vendor_other_date_ok(self):
        self.book()
        other = self.make_wedding(wedding_date="2026-10-03")
        booking = self.book(wedding=other)
        self.assertEqual(booking["wedding_id"], other["id"])

    def test_book_vendor_cancelled_booking_frees_date(self):
        booking = self.book()
        self.svc.update_vendor_booking(booking["id"],
                                       contract_status="cancelled")
        other = self.make_wedding()
        self.book(wedding=other)  # no conflict now

    def test_book_same_vendor_twice_same_wedding(self):
        self.book()
        with self.assertRaises(ValidationError):
            self.book()

    def test_book_inactive_vendor_rejected(self):
        self.svc.update_vendor(self.vendor["id"], active=False)
        with self.assertRaises(ConflictError):
            self.book()

    def test_book_bad_arrival_time(self):
        with self.assertRaises(ValidationError):
            self.book(arrival_time="25:00")

    def test_vendor_booking_paid_and_due(self):
        booking = self.book()
        payments = self.svc.list_payments(self.wedding["id"], "vendor")
        self.svc.record_payment(payments[0]["id"])
        listed = self.svc.list_vendor_bookings(self.wedding["id"])[0]
        self.assertEqual(listed["id"], booking["id"])
        self.assertEqual(listed["paid_cents"], 60000)
        self.assertEqual(listed["due_cents"], 140000)
        self.assertEqual(listed["vendor_name"], "Rosewood Manor")

    def test_update_booking_to_double_booked_rejected(self):
        self.book()
        other = self.make_wedding(wedding_date="2026-10-03")
        booking2 = self.book(wedding=other,
                             contract_status="cancelled")
        # Move other wedding onto the same date, then un-cancel.
        self.svc.update_wedding(other["id"], wedding_date="2026-09-12")
        with self.assertRaises(ConflictError):
            self.svc.update_vendor_booking(
                booking2["id"], contract_status="contracted")
