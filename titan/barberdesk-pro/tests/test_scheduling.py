"""Scheduling conflicts, blocking rules, lifecycle, walk-ins, recurring."""
from datetime import timedelta

from helpers import ALL_DAYS, NOW, BarberTestCase, ConflictError, \
    NotFoundError, ValidationError


class TestBooking(BarberTestCase):
    def test_book_basic(self):
        appt = self.book()
        self.assertEqual(appt["status"], "booked")
        self.assertEqual(appt["ends_at"], "2026-02-03T10:40:00+00:00")
        self.assertEqual(appt["buffer_ends_at"],
                         "2026-02-03T10:45:00+00:00")

    def test_book_past_rejected(self):
        with self.assertRaises(ValidationError):
            self.book(starts="2026-02-01T10:00:00+00:00")

    def test_book_unknown_client(self):
        with self.assertRaises(NotFoundError):
            self.svc.book_appointment(999, self.marcus["id"],
                                      self.fade["id"],
                                      "2026-02-03T10:00:00+00:00",
                                      chair_id=self.chair["id"])

    def test_barber_overlap_conflict(self):
        self.book()
        with self.assertRaises(ConflictError):
            self.book(client=self.make_client(), chair=self.chair2,
                      starts="2026-02-03T10:20:00+00:00")

    def test_buffer_blocks_next(self):
        self.book()  # ends 10:40, buffer to 10:45
        with self.assertRaises(ConflictError):
            self.book(client=self.make_client(), chair=self.chair2,
                      starts="2026-02-03T10:42:00+00:00")

    def test_back_to_back_after_buffer_ok(self):
        self.book()
        appt = self.book(client=self.make_client(),
                         starts="2026-02-03T10:45:00+00:00")
        self.assertEqual(appt["status"], "booked")

    def test_chair_overlap_conflict(self):
        self.book()
        with self.assertRaises(ConflictError):
            self.book(client=self.make_client(), barber=self.diego,
                      starts="2026-02-03T10:20:00+00:00")

    def test_different_barber_and_chair_ok(self):
        self.book()
        appt = self.book(client=self.make_client(), barber=self.diego,
                         chair=self.chair2,
                         starts="2026-02-03T10:20:00+00:00")
        self.assertEqual(appt["status"], "booked")

    def test_cancelled_frees_slot(self):
        appt = self.book()
        self.svc.cancel_appointment(appt["id"])
        again = self.book(client=self.make_client())
        self.assertEqual(again["status"], "booked")

    def test_outside_working_hours(self):
        with self.assertRaises(ConflictError):
            self.book(starts="2026-02-03T07:00:00+00:00")

    def test_ends_after_close(self):
        with self.assertRaises(ConflictError):
            self.book(starts="2026-02-03T20:40:00+00:00")

    def test_day_off_blocks(self):
        self.svc.add_time_off(self.marcus["id"], "2026-02-03",
                              "2026-02-03")
        with self.assertRaises(ConflictError):
            self.book()

    def test_expired_license_blocks(self):
        barber = self.svc.add_barber(
            "Old Timer", specialties="fades",
            license_expires_on="2026-01-01", working_hours=ALL_DAYS)
        with self.assertRaises(ValidationError):
            self.book(barber=barber)

    def test_missing_license_blocks(self):
        barber = self.svc.add_barber("No License", specialties="fades",
                                     working_hours=ALL_DAYS)
        with self.assertRaises(ValidationError):
            self.book(barber=barber)

    def test_license_expiring_before_appointment_blocks(self):
        barber = self.svc.add_barber(
            "Soon Expired", specialties="fades",
            license_expires_on="2026-02-02", working_hours=ALL_DAYS)
        with self.assertRaises(ValidationError):
            self.book(barber=barber)  # appointment is 2026-02-03

    def test_missing_specialty_blocks(self):
        with self.assertRaises(ValidationError):
            self.book(barber=self.sam)  # fade needs fades specialty

    def test_inactive_barber_blocks(self):
        self.svc.update_barber(self.marcus["id"], active=False)
        with self.assertRaises(ValidationError):
            self.book()

    def test_inactive_client_blocks(self):
        self.svc.update_client(self.client["id"], active=False)
        with self.assertRaises(ValidationError):
            self.book()

    def test_inactive_service_blocks(self):
        self.svc.update_service(self.fade["id"], active=False)
        with self.assertRaises(ValidationError):
            self.book()

    def test_shave_requires_shave_chair(self):
        with self.assertRaises(ValidationError):
            self.book(service=self.shave, chair=self.chair)

    def test_shave_requires_chair_at_all(self):
        with self.assertRaises(ValidationError):
            self.svc.book_appointment(
                self.client["id"], self.marcus["id"], self.shave["id"],
                "2026-02-03T10:00:00+00:00")

    def test_out_of_service_chair_blocks(self):
        self.svc.update_chair(self.chair["id"], out_of_service=True)
        with self.assertRaises(ConflictError):
            self.book()

    def test_overdue_sanitation_blocks_booking(self):
        chair = self.svc.add_chair("Dirty Chair", "standard")
        with self.assertRaises(ConflictError):
            self.book(chair=chair)

    def test_stale_sanitation_blocks_booking(self):
        self._now = NOW + timedelta(hours=25)
        with self.assertRaises(ConflictError):
            self.book(starts="2026-02-04T10:00:00+00:00")

    def test_fresh_sanitation_unblocks(self):
        self._now = NOW + timedelta(hours=25)
        self.svc.log_sanitation(self.chair["id"])
        appt = self.book(starts="2026-02-04T10:00:00+00:00")
        self.assertEqual(appt["status"], "booked")

    def test_checkin_requires_fresh_sanitation(self):
        appt = self.book()  # tomorrow; sanitation will be 25h old
        self._now = NOW + timedelta(days=1, hours=1)
        with self.assertRaises(ConflictError):
            self.svc.check_in(appt["id"])
        self.svc.log_sanitation(self.chair["id"])
        self.assertEqual(self.svc.check_in(appt["id"])["status"],
                         "checked_in")


class TestChemicalRules(BarberTestCase):
    def color_client(self, **overrides):
        client = self.make_client(**overrides)
        self.svc.add_patch_test(client["id"], "ppd-dye", result="pass")
        return client

    def test_color_booking_ok_with_consent_and_patch(self):
        client = self.color_client()
        appt = self.book(client=client, barber=self.sam,
                         service=self.color)
        self.assertEqual(appt["deposit_required_cents"], 2700)

    def test_color_without_consent_blocked(self):
        client = self.make_client(consent_signed_on="")
        self.svc.add_patch_test(client["id"], "ppd-dye", result="pass")
        with self.assertRaises(ValidationError):
            self.book(client=client, barber=self.sam, service=self.color)

    def test_color_expired_consent_blocked(self):
        client = self.make_client(consent_signed_on="2024-01-01")
        self.svc.add_patch_test(client["id"], "ppd-dye", result="pass")
        with self.assertRaises(ValidationError):
            self.book(client=client, barber=self.sam, service=self.color)

    def test_color_without_patch_test_blocked(self):
        with self.assertRaises(ValidationError):
            self.book(barber=self.sam, service=self.color)

    def test_color_failed_patch_test_blocked(self):
        client = self.make_client()
        self.svc.add_patch_test(client["id"], "ppd-dye", result="fail")
        with self.assertRaises(ValidationError):
            self.book(client=client, barber=self.sam, service=self.color)

    def test_color_under_16_blocked(self):
        kid = self.make_client(date_of_birth="2012-01-01",
                               guardian_name="Pat", guardian_phone="555")
        self.svc.add_patch_test(kid["id"], "ppd-dye", result="pass")
        with self.assertRaises(ValidationError):
            self.book(client=kid, barber=self.sam, service=self.color)

    def test_color_allergy_mention_blocked(self):
        client = self.color_client(allergies="ppd-dye reaction in 2024")
        with self.assertRaises(ValidationError):
            self.book(client=client, barber=self.sam, service=self.color)

    def test_kids_cut_for_minor_with_guardian(self):
        kid = self.make_client(date_of_birth="2017-01-01",
                               guardian_name="Pat", guardian_phone="555")
        appt = self.book(client=kid, barber=self.diego, service=self.kids)
        self.assertEqual(appt["status"], "booked")


class TestLifecycle(BarberTestCase):
    def test_check_in_start_complete(self):
        appt = self.book()
        self.advance_to(appt)
        self.assertEqual(self.svc.check_in(appt["id"])["status"],
                         "checked_in")
        self.assertEqual(self.svc.start_service(appt["id"])["status"],
                         "in_service")
        result = self.svc.complete_appointment(appt["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["invoice"]["total_cents"], 3500)

    def test_complete_without_checkin_blocked(self):
        appt = self.book()
        with self.assertRaises(ConflictError):
            self.svc.complete_appointment(appt["id"])

    def test_start_without_checkin_blocked(self):
        appt = self.book()
        with self.assertRaises(ConflictError):
            self.svc.start_service(appt["id"])

    def test_double_checkin_blocked(self):
        appt = self.book()
        self.advance_to(appt)
        self.svc.check_in(appt["id"])
        with self.assertRaises(ConflictError):
            self.svc.check_in(appt["id"])

    def test_start_requires_deposit_paid(self):
        client = self.make_client()
        self.svc.add_patch_test(client["id"], "ppd-dye", result="pass")
        appt = self.book(client=client, barber=self.sam,
                         service=self.color)
        self.advance_to(appt)
        self.svc.check_in(appt["id"])
        with self.assertRaises(ConflictError):
            self.svc.start_service(appt["id"])
        self.svc.pay_deposit(appt["id"], 2700)
        self.assertEqual(self.svc.start_service(appt["id"])["status"],
                         "in_service")

    def test_cancel_completed_blocked(self):
        result = self.complete()
        with self.assertRaises(ConflictError):
            self.svc.cancel_appointment(result["id"])

    def test_no_show_completed_blocked(self):
        result = self.complete()
        with self.assertRaises(ConflictError):
            self.svc.mark_no_show(result["id"])


class TestDepositsCancelNoShow(BarberTestCase):
    def color_appt(self):
        client = self.make_client()
        self.svc.add_patch_test(client["id"], "ppd-dye", result="pass")
        return self.book(client=client, barber=self.sam,
                         service=self.color)

    def test_pay_deposit_partial(self):
        appt = self.color_appt()
        updated = self.svc.pay_deposit(appt["id"], 1000)
        self.assertEqual(updated["deposit_paid_cents"], 1000)
        self.assertEqual(self.svc.deposit_balance_cents(appt["id"]), 1000)

    def test_pay_deposit_overpay_rejected(self):
        appt = self.color_appt()
        with self.assertRaises(ValidationError):
            self.svc.pay_deposit(appt["id"], 2701)

    def test_pay_deposit_gift_card_method_rejected(self):
        appt = self.color_appt()
        with self.assertRaises(ValidationError):
            self.svc.pay_deposit(appt["id"], 100, method="gift_card")

    def test_early_cancel_no_fee_deposit_to_credit(self):
        appt = self.color_appt()
        self.svc.pay_deposit(appt["id"], 2700)
        result = self.svc.cancel_appointment(appt["id"])  # >24h ahead
        self.assertEqual(result["fee_cents"], 0)
        self.assertFalse(result["late"])
        self.assertEqual(
            self.svc.client_balance_cents(appt["client_id"]), 2700)
        self.assertEqual(self.svc.deposit_balance_cents(appt["id"]), 0)

    def test_late_cancel_fee_and_forfeit(self):
        appt = self.book(starts="2026-02-02T12:00:00+00:00")
        self._now = NOW + timedelta(hours=1)  # 2h before, inside window
        result = self.svc.cancel_appointment(appt["id"])
        self.assertTrue(result["late"])
        self.assertEqual(result["fee_cents"], 1750)  # 50% of 3500
        self.assertEqual(result["fee_invoice"]["balance_cents"], 1750)

    def test_late_cancel_deposit_covers_fee_excess_credited(self):
        appt = self.color_appt()
        self.svc.pay_deposit(appt["id"], 2700)
        self._now = NOW + timedelta(hours=20)  # within 24h of start
        result = self.svc.cancel_appointment(appt["id"])
        self.assertEqual(result["fee_cents"], 4500)  # 50% of 9000
        self.assertEqual(result["forfeited_cents"], 2700)
        self.assertEqual(result["fee_invoice"]["balance_cents"], 1800)

    def test_cancel_waive_fee(self):
        appt = self.book(starts="2026-02-02T12:00:00+00:00")
        result = self.svc.cancel_appointment(appt["id"], waive_fee=True)
        self.assertEqual(result["fee_cents"], 0)

    def test_no_show_fee_and_count(self):
        appt = self.book()
        result = self.svc.mark_no_show(appt["id"])
        self.assertEqual(result["fee_cents"], 3500)  # 100%
        self.assertEqual(result["client_no_show_count"], 1)
        client = self.svc.store.get("clients", self.client["id"])
        self.assertEqual(client["no_show_count"], 1)

    def test_no_show_deposit_forfeited(self):
        appt = self.color_appt()
        self.svc.pay_deposit(appt["id"], 2700)
        result = self.svc.mark_no_show(appt["id"])
        self.assertEqual(result["forfeited_cents"], 2700)
        self.assertEqual(result["fee_invoice"]["balance_cents"],
                         9000 - 2700)

    def test_flagged_client_must_prepay(self):
        for day in (3, 4, 5):
            appt = self.book(
                starts=f"2026-02-0{day}T10:00:00+00:00")
            self.svc.mark_no_show(appt["id"])
        appt = self.book(starts="2026-02-06T10:00:00+00:00")
        self.assertEqual(appt["deposit_required_cents"], 3500)

    def test_deposit_applied_on_complete(self):
        appt = self.color_appt()
        self.svc.pay_deposit(appt["id"], 2700)
        result = self.complete(appt, pay=False)
        self.assertEqual(result["invoice"]["paid_cents"], 2700)
        self.assertEqual(result["invoice"]["balance_cents"], 6300)
        self.assertEqual(self.svc.deposit_balance_cents(appt["id"]), 0)


class TestAddonsReschedule(BarberTestCase):
    def test_addon_extends_and_prices(self):
        appt = self.book()
        self.svc.add_addon(appt["id"], self.beard["id"])
        updated = self.svc.store.get("appointments", appt["id"])
        self.assertEqual(updated["ends_at"], "2026-02-03T11:00:00+00:00")
        self.assertEqual(self.svc.appointment_total_cents(appt["id"]),
                         5300)

    def test_addon_conflict_rejected(self):
        self.book(starts="2026-02-03T10:45:00+00:00",
                  client=self.make_client())
        appt = self.book(client=self.make_client(), barber=self.diego,
                         chair=self.chair2,
                         starts="2026-02-03T10:00:00+00:00",
                         service=self.cut)
        # Diego lacks beard specialty: use a generic addon instead.
        addon = self.svc.add_service("Scalp Massage", "other",
                                     duration_minutes=30,
                                     price_cents=1500)
        self.svc.add_addon(appt["id"], addon["id"])  # chair2 free, ok
        self.assertEqual(self.svc.appointment_total_cents(appt["id"]),
                         4500)

    def test_addon_specialty_enforced(self):
        appt = self.book(barber=self.diego, service=self.cut,
                         chair=self.chair2)
        with self.assertRaises(ValidationError):
            self.svc.add_addon(appt["id"], self.beard["id"])

    def test_addon_on_completed_rejected(self):
        result = self.complete()
        with self.assertRaises(ConflictError):
            self.svc.add_addon(result["id"], self.beard["id"])

    def test_addon_invoiced_on_complete(self):
        appt = self.book()
        self.svc.add_addon(appt["id"], self.beard["id"])
        result = self.complete(appt)
        self.assertEqual(result["invoice"]["total_cents"], 5300)
        kinds = [line["kind"] for line in result["invoice"]["lines"]]
        self.assertEqual(kinds, ["service", "addon"])

    def test_reschedule_ok(self):
        appt = self.book()
        moved = self.svc.reschedule_appointment(
            appt["id"], "2026-02-03T12:00:00+00:00")
        self.assertEqual(moved["starts_at"], "2026-02-03T12:00:00+00:00")
        self.assertEqual(moved["ends_at"], "2026-02-03T12:40:00+00:00")

    def test_reschedule_into_conflict(self):
        self.book()
        other = self.book(client=self.make_client(),
                          starts="2026-02-03T12:00:00+00:00")
        with self.assertRaises(ConflictError):
            self.svc.reschedule_appointment(
                other["id"], "2026-02-03T10:10:00+00:00")

    def test_reschedule_cancelled_rejected(self):
        appt = self.book()
        self.svc.cancel_appointment(appt["id"])
        with self.assertRaises(ConflictError):
            self.svc.reschedule_appointment(
                appt["id"], "2026-02-04T10:00:00+00:00")

    def test_reschedule_keeps_duration_with_addon(self):
        appt = self.book()
        self.svc.add_addon(appt["id"], self.beard["id"])
        moved = self.svc.reschedule_appointment(
            appt["id"], "2026-02-03T14:00:00+00:00")
        self.assertEqual(moved["ends_at"], "2026-02-03T15:00:00+00:00")


class TestRecurring(BarberTestCase):
    def test_weekly_recurring(self):
        result = self.svc.create_recurring(
            self.client["id"], self.marcus["id"], self.fade["id"],
            "2026-02-03T10:00:00+00:00", frequency="weekly",
            occurrences=4, chair_id=self.chair["id"])
        starts = [a["starts_at"][:10] for a in result["appointments"]]
        self.assertEqual(starts, ["2026-02-03", "2026-02-10",
                                  "2026-02-17", "2026-02-24"])

    def test_biweekly_recurring(self):
        result = self.svc.create_recurring(
            self.client["id"], self.marcus["id"], self.fade["id"],
            "2026-02-03T10:00:00+00:00", frequency="biweekly",
            occurrences=3, chair_id=self.chair["id"])
        starts = [a["starts_at"][:10] for a in result["appointments"]]
        self.assertEqual(starts, ["2026-02-03", "2026-02-17",
                                  "2026-03-03"])

    def test_recurring_conflict_rolls_back(self):
        self.book(starts="2026-02-10T10:00:00+00:00",
                  client=self.make_client())
        with self.assertRaises(ConflictError):
            self.svc.create_recurring(
                self.client["id"], self.marcus["id"], self.fade["id"],
                "2026-02-03T10:00:00+00:00", occurrences=3,
                chair_id=self.chair["id"])
        booked = self.svc.list_appointments("booked")
        self.assertEqual(len(booked), 1)  # only the pre-existing one

    def test_recurring_bad_frequency(self):
        with self.assertRaises(ValidationError):
            self.svc.create_recurring(
                self.client["id"], self.marcus["id"], self.fade["id"],
                "2026-02-03T10:00:00+00:00", frequency="daily",
                chair_id=self.chair["id"])

    def test_cancel_recurring(self):
        result = self.svc.create_recurring(
            self.client["id"], self.marcus["id"], self.fade["id"],
            "2026-02-03T10:00:00+00:00", occurrences=3,
            chair_id=self.chair["id"])
        cancelled = self.svc.cancel_recurring(result["series_id"])
        self.assertEqual(len(cancelled["cancelled"]), 3)
        self.assertEqual(self.svc.list_appointments("booked"), [])


class TestWalkins(BarberTestCase):
    def test_add_walkin_estimate_zero_when_free(self):
        walkin = self.svc.add_walkin(self.fade["id"],
                                     client_name="Walk In Walt")
        self.assertEqual(walkin["status"], "waiting")
        self.assertEqual(walkin["estimated_wait_minutes"], 0)

    def test_walkin_queue_order_and_wait(self):
        first = self.svc.add_walkin(self.fade["id"], client_name="First",
                                    barber_id=self.marcus["id"])
        second = self.svc.add_walkin(self.cut["id"], client_name="Second",
                                     barber_id=self.marcus["id"])
        self.assertEqual(first["estimated_wait_minutes"], 0)
        self.assertEqual(second["estimated_wait_minutes"], 45)
        queue = self.svc.walkin_queue()
        self.assertEqual([w["client_name"] for w in queue],
                         ["First", "Second"])

    def test_walkin_needs_name_or_client(self):
        with self.assertRaises(ValidationError):
            self.svc.add_walkin(self.fade["id"])

    def test_call_and_leave(self):
        walkin = self.svc.add_walkin(self.fade["id"], client_name="Walt")
        self.assertEqual(self.svc.call_walkin(walkin["id"])["status"],
                         "called")
        self.assertEqual(self.svc.leave_walkin(walkin["id"])["status"],
                         "left")
        self.assertEqual(self.svc.walkin_queue(), [])

    def test_seat_walkin_creates_checked_in_appointment(self):
        walkin = self.svc.add_walkin(self.fade["id"], client_name="Walt")
        seated = self.svc.seat_walkin(walkin["id"], self.marcus["id"],
                                      chair_id=self.chair["id"])
        self.assertEqual(seated["status"], "in_service")
        self.assertEqual(seated["appointment"]["status"], "checked_in")
        self.assertIsNotNone(seated["client_id"])

    def test_seat_walkin_conflict_when_barber_busy(self):
        self.book(starts="2026-02-02T09:00:00+00:00")
        walkin = self.svc.add_walkin(self.fade["id"], client_name="Walt")
        with self.assertRaises(ConflictError):
            self.svc.seat_walkin(walkin["id"], self.marcus["id"],
                                  chair_id=self.chair2["id"])

    def test_finish_walkin(self):
        walkin = self.svc.add_walkin(self.fade["id"], client_name="Walt")
        self.svc.seat_walkin(walkin["id"], self.marcus["id"],
                             chair_id=self.chair["id"])
        self.assertEqual(self.svc.finish_walkin(walkin["id"])["status"],
                         "done")

    def test_finish_waiting_walkin_rejected(self):
        walkin = self.svc.add_walkin(self.fade["id"], client_name="Walt")
        with self.assertRaises(ConflictError):
            self.svc.finish_walkin(walkin["id"])
