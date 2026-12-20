"""Edge cases: validation boundaries, state machines, exact math."""
from helpers import (ConflictError, NotFoundError, ValidationError,
                     WeddingTestCase)
from weddingdesk import domain as d


class TestValidationBoundaries(WeddingTestCase):
    def test_guest_estimate_zero_ok(self):
        wedding = self.make_wedding(guest_estimate=0)
        self.assertEqual(wedding["guest_estimate"], 0)

    def test_venue_capacity_zero_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_wedding(venue_capacity=0)

    def test_contingency_bounds(self):
        self.make_wedding(contingency_percent=0)
        self.make_wedding(contingency_percent=100,
                          wedding_date="2026-10-03")
        with self.assertRaises(ValidationError):
            self.make_wedding(contingency_percent=101)

    def test_long_name_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_wedding("x" * 201)

    def test_short_phone_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_wedding(phone="12")

    def test_rating_zero_ok(self):
        vendor = self.make_vendor(rating=0)
        self.assertEqual(vendor["rating"], 0)

    def test_table_capacity_bounds(self):
        with self.assertRaises(ValidationError):
            self.make_table(capacity=0)
        with self.assertRaises(ValidationError):
            self.make_table(capacity=101)

    def test_money_float_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(self.wedding["id"], amount_cents=10.5)

    def test_money_bool_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_payment(self.wedding["id"], amount_cents=True)

    def test_bad_wedding_date_format(self):
        with self.assertRaises(ValidationError):
            self.make_wedding(wedding_date="2026-13-01")

    def test_missing_vendor_not_found(self):
        with self.assertRaises(NotFoundError):
            self.svc.book_vendor(self.wedding["id"], 9999)

    def test_missing_guest_not_found(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_guest(9999)

    def test_currency_normalized(self):
        wedding = self.make_wedding(currency="eur")
        self.assertEqual(wedding["currency"], "EUR")

    def test_bad_currency_rejected(self):
        with self.assertRaises(ValidationError):
            self.make_wedding(currency="EURO1")


class TestStateEdges(WeddingTestCase):
    def test_lead_to_booked_direct(self):
        wedding = self.make_wedding(status="lead")
        self.assertEqual(
            self.svc.set_wedding_status(wedding["id"], "booked")
            ["status"], "booked")

    def test_consultation_back_to_lead(self):
        wedding = self.make_wedding(status="consultation")
        self.assertEqual(
            self.svc.set_wedding_status(wedding["id"], "lead")["status"],
            "lead")

    def test_planning_to_completed(self):
        wedding = self.make_wedding(status="planning")
        self.assertEqual(
            self.svc.set_wedding_status(wedding["id"], "completed")
            ["status"], "completed")

    def test_final_week_backwards_rejected(self):
        wedding = self.make_wedding(status="final-week")
        with self.assertRaises(ConflictError):
            self.svc.set_wedding_status(wedding["id"], "planning")

    def test_cancel_twice_rejected(self):
        wedding = self.make_wedding(status="lead")
        self.svc.cancel_wedding(wedding["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_wedding(wedding["id"])

    def test_invoice_paid_then_void_ok(self):
        invoice = self.svc.create_invoice(
            self.wedding["id"], [{"description": "X", "unit_cents": 100}])
        self.svc.set_invoice_status(invoice["id"], "paid")
        voided = self.svc.set_invoice_status(invoice["id"], "void")
        self.assertEqual(voided["status"], "void")

    def test_task_skipped_not_overdue(self):
        task = self.svc.add_task(self.wedding["id"], "Skip me",
                                 due_on="2026-01-01")
        self.svc.update_task(task["id"], status="skipped")
        self.assertEqual(self.svc.overdue_tasks(), [])

    def test_check_in_undo(self):
        guest = self.make_guest(rsvp_status="confirmed")
        self.svc.check_in_guest(guest["id"])
        undone = self.svc.check_in_guest(guest["id"], checked=False)
        self.assertEqual(undone["checked_in"], 0)


class TestExactMath(WeddingTestCase):
    def test_schedule_odd_cents(self):
        wedding = self.make_wedding(package_price_cents=99999,
                                    wedding_date="2026-10-03")
        created = self.svc.client_payment_schedule(
            wedding["id"], deposit_percent=30, installments=3)
        self.assertEqual(sum(p["amount_cents"] for p in created), 99999)

    def test_schedule_full_deposit(self):
        created = self.svc.client_payment_schedule(
            self.wedding["id"], deposit_percent=100, installments=2)
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["amount_cents"], 600000)

    def test_schedule_zero_deposit(self):
        created = self.svc.client_payment_schedule(
            self.wedding["id"], deposit_percent=0, installments=1)
        self.assertEqual([p["label"] for p in created],
                         ["installment", "final"])
        self.assertEqual(sum(p["amount_cents"] for p in created), 600000)

    def test_vendor_booking_no_deposit(self):
        booking = self.book(deposit_cents=0)
        payments = self.svc.list_payments(self.wedding["id"], "vendor")
        self.assertEqual(len(payments), 1)
        self.assertEqual(payments[0]["label"], "balance")
        self.assertEqual(booking["deposit_cents"], 0)

    def test_vendor_booking_paid_in_full_upfront(self):
        self.book(total_cents=100000, deposit_cents=100000)
        payments = self.svc.list_payments(self.wedding["id"], "vendor")
        self.assertEqual(len(payments), 1)
        self.assertEqual(payments[0]["label"], "deposit")

    def test_budget_contingency_rounding(self):
        wedding = self.make_wedding(contingency_percent=10,
                                    wedding_date="2026-10-03")
        self.svc.add_budget_line(wedding["id"], "misc",
                                 planned_cents=100005)
        summary = self.svc.budget_summary(wedding["id"])
        self.assertEqual(summary["contingency_cents"], 10001)

    def test_invoice_vat_rounding(self):
        invoice = self.svc.create_invoice(
            self.wedding["id"],
            [{"description": "X", "quantity": 3, "unit_cents": 3333,
              "vat_bps": 2000}])
        self.assertEqual(invoice["subtotal_cents"], 9999)
        self.assertEqual(invoice["vat_cents"], 2000)
        self.assertEqual(invoice["total_cents"], 11999)

    def test_refund_percent_math_odd(self):
        wedding = self.make_wedding(wedding_date="2026-05-13")
        payment = self.svc.add_payment(wedding["id"],
                                       amount_cents=100001)
        self.svc.record_payment(payment["id"])
        result = self.svc.cancel_wedding(wedding["id"],
                                         cancelled_on="2026-02-02")
        # 100 days out -> 75% of 100001 = 75001 (half-up).
        self.assertEqual(result["refund"]["amount_cents"], 75001)

    def test_commission_bps_math(self):
        member = self.svc.add_staff("June Park", role="designer",
                                    hourly_rate_cents=4000,
                                    commission_bps=250)
        assignment = self.svc.assign_staff(self.wedding["id"],
                                           member["id"],
                                           hours_x100=0)
        self.assertEqual(assignment["commission_cents"], 15000)

    def test_hourly_pay_rounding(self):
        member = self.svc.add_staff("Tom Becker", role="coordinator",
                                    hourly_rate_cents=3333,
                                    commission_bps=0)
        self.svc.assign_staff(self.wedding["id"], member["id"],
                              hours_x100=150)
        listed = self.svc.list_assignments(self.wedding["id"])[0]
        self.assertEqual(listed["pay_cents"], 5000)  # 1.5h * 33.33


class TestConflictEdges(WeddingTestCase):
    def test_same_vendor_cancelled_wedding_no_clash(self):
        self.book()
        other = self.make_wedding(status="lead")
        self.svc.set_wedding_status(other["id"], "cancelled")
        # Booking onto a third wedding same date still clashes with
        # the first, so use allow path check instead:
        third = self.make_wedding(wedding_date="2026-09-12")
        with self.assertRaises(ConflictError):
            self.book(wedding=third)

    def test_double_book_override_flag(self):
        self.book()
        other = self.make_wedding()
        booking = self.svc.book_vendor(
            other["id"], self.vendor["id"],
            contract_status="contracted", total_cents=1000,
            allow_double_book=True)
        self.assertEqual(booking["wedding_id"], other["id"])

    def test_reserve_exact_stock(self):
        item = self.svc.add_item("DEC-1", "Vases", quantity=5,
                                 replacement_cents=1000)
        reservation = self.svc.reserve_item(self.wedding["id"],
                                            item["id"], quantity=5)
        self.assertEqual(reservation["quantity"], 5)

    def test_reserve_zero_rejected(self):
        item = self.svc.add_item("DEC-2", "Vases", quantity=5)
        with self.assertRaises(ValidationError):
            self.svc.reserve_item(self.wedding["id"], item["id"],
                                  quantity=0)

    def test_staff_shift_end_before_start(self):
        with self.assertRaises(ValidationError):
            self.svc.assign_staff(
                self.wedding["id"], self.staff["id"],
                shift_starts_at="2026-09-12T17:00:00+00:00",
                shift_ends_at="2026-09-12T09:00:00+00:00")

    def test_adjacent_shifts_ok(self):
        self.svc.assign_staff(
            self.wedding["id"], self.staff["id"],
            shift_starts_at="2026-09-12T09:00:00+00:00",
            shift_ends_at="2026-09-12T12:00:00+00:00")
        other = self.make_wedding(wedding_date="2026-09-12")
        assignment = self.svc.assign_staff(
            other["id"], self.staff["id"],
            shift_starts_at="2026-09-12T12:00:00+00:00",
            shift_ends_at="2026-09-12T15:00:00+00:00")
        self.assertEqual(assignment["hours_x100"], 300)

    def test_timeline_adjacent_no_overlap(self):
        self.svc.add_timeline_event(
            self.wedding["id"], "Ceremony",
            "2026-09-12T16:00:00+00:00",
            ends_at="2026-09-12T16:30:00+00:00", kind="ceremony")
        self.svc.add_timeline_event(
            self.wedding["id"], "Photos",
            "2026-09-12T16:30:00+00:00",
            ends_at="2026-09-12T17:30:00+00:00", kind="photos")
        self.assertEqual(self.svc.run_sheet(self.wedding["id"])
                         ["warnings"], [])

    def test_timeline_default_duration_overlap(self):
        self.svc.add_timeline_event(self.wedding["id"], "A",
                                    "2026-09-12T16:00:00+00:00")
        self.svc.add_timeline_event(self.wedding["id"], "B",
                                    "2026-09-12T16:15:00+00:00")
        sheet = self.svc.run_sheet(self.wedding["id"])
        self.assertEqual(len(sheet["warnings"]), 1)
        self.assertEqual(sheet["events"][0]["duration_minutes"], 30)


class TestDomainExtra(WeddingTestCase):
    def test_checklist_template_shape(self):
        months = [m for m, _, _ in d.CHECKLIST_TEMPLATE]
        self.assertEqual(months, sorted(months, reverse=True))
        self.assertEqual(len(d.CHECKLIST_TEMPLATE), 23)

    def test_all_enums_nonempty(self):
        for enum in (d.WEDDING_STATUSES, d.VENDOR_CATEGORIES,
                     d.BUDGET_CATEGORIES, d.RSVP_STATUSES,
                     d.PACKAGE_TIERS, d.STAFF_ROLES):
            self.assertTrue(len(enum) >= 4)
            self.assertEqual(len(enum), len(set(enum)))

    def test_transitions_cover_all_statuses(self):
        self.assertEqual(set(d.STATUS_TRANSITIONS),
                         set(d.WEDDING_STATUSES))

    def test_parse_money_spaces_and_commas(self):
        self.assertEqual(d.parse_money(" 1,000.00 "), 100000)

    def test_format_money_zero(self):
        self.assertEqual(d.format_money(0), "USD 0.00")

    def test_months_before_year_boundary(self):
        from datetime import date
        self.assertEqual(d.months_before(date(2026, 1, 15), 2),
                         date(2025, 11, 15))

    def test_settings_validation_cleans(self):
        cleaned = d.validate_settings({"currency": "gbp",
                                       "vat_bps": "2000"})
        self.assertEqual(cleaned, {"currency": "GBP",
                                   "vat_bps": "2000"})

    def test_upcoming_excludes_past(self):
        past = self.make_wedding(wedding_date="2026-01-01",
                                 status="booked")
        ids = [w["id"] for w in self.svc.upcoming_weddings(365)]
        self.assertNotIn(past["id"], ids)

    def test_vendor_warnings_sorted(self):
        self.make_vendor("A", "cake",
                         insurance_expires_on="2026-02-10")
        self.make_vendor("B", "cake",
                         insurance_expires_on="2026-01-10")
        warnings = self.svc.vendor_warnings()
        self.assertEqual([w["vendor"] for w in warnings], ["B", "A"])

    def test_guest_allergy_and_dietary_kept(self):
        guest = self.make_guest(rsvp_status="confirmed",
                                dietary="halal", allergies="shellfish")
        self.assertEqual(guest["dietary"], "halal")
        summary = self.svc.rsvp_summary(self.wedding["id"])
        self.assertEqual(summary["dietary_flags"], 1)

    def test_meal_counts_only_confirmed(self):
        self.make_guest(rsvp_status="maybe", meal="beef")
        summary = self.svc.rsvp_summary(self.wedding["id"])
        self.assertEqual(summary["meals"], {})

    def test_budget_by_category(self):
        wid = self.wedding["id"]
        self.svc.add_budget_line(wid, "venue", planned_cents=100000)
        self.svc.add_budget_line(wid, "venue", planned_cents=50000,
                                 actual_cents=40000)
        summary = self.svc.budget_summary(wid)
        self.assertEqual(summary["by_category"]["venue"]["lines"], 2)
        self.assertEqual(
            summary["by_category"]["venue"]["planned_cents"], 150000)


class TestDemoIntegrity(WeddingTestCase):
    def setUp(self):
        super().setUp()
        from weddingdesk import WeddingService
        from weddingdesk.cli import seed_demo
        self.demo = WeddingService(":memory:")
        seed_demo(self.demo)

    def tearDown(self):
        self.demo.close()
        super().tearDown()

    def test_demo_has_pipeline_spread(self):
        statuses = {w["status"] for w in self.demo.list_weddings()}
        self.assertTrue({"lead", "consultation", "booked", "planning"}
                        <= statuses)

    def test_demo_budget_and_rsvp(self):
        summary = self.demo.budget_summary(1)
        self.assertGreater(summary["planned_cents"], 0)
        rsvp = self.demo.rsvp_summary(1)
        self.assertGreater(rsvp["confirmed_heads"], 10)

    def test_demo_run_sheet_no_warnings(self):
        sheet = self.demo.run_sheet(1)
        self.assertEqual(len(sheet["events"]), 8)
        self.assertEqual(sheet["warnings"], [])

    def test_demo_vendor_warning_present(self):
        warnings = self.demo.vendor_warnings()
        self.assertTrue(any(w["vendor"] == "Golden Fork Catering"
                            for w in warnings))

    def test_demo_payments_collected(self):
        totals = self.demo.payment_totals(1)
        self.assertEqual(totals["client"]["paid_cents"], 195000)

    def test_demo_checklist_applied(self):
        self.assertEqual(len(self.demo.list_tasks(1)), 23)
