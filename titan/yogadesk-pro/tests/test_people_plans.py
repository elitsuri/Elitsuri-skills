"""Members, instructors, rooms, plans, memberships, freeze, credits."""
from helpers import (ConflictError, NotFoundError, ValidationError,
                     YogaTestCase)


class MemberTests(YogaTestCase):
    def test_add_and_get(self):
        member = self.member("Dana Levi", level="advanced")
        self.assertEqual(member["name"], "Dana Levi")
        self.assertEqual(member["joined_on"], "2026-02-02")
        self.assertEqual(self.svc.get_member(member["id"])["level"],
                         "advanced")

    def test_level_all_levels_alias(self):
        member = self.member(level="all-levels")
        self.assertEqual(member["level"], "all_levels")

    def test_bad_level(self):
        with self.assertRaises(ValidationError):
            self.member(level="expert")

    def test_bad_email_and_phone(self):
        with self.assertRaises(ValidationError):
            self.member(email="nope")
        with self.assertRaises(ValidationError):
            self.member(phone="123")

    def test_future_birthdate(self):
        with self.assertRaises(ValidationError):
            self.member(birthdate="2027-01-01")

    def test_minor_needs_guardian(self):
        with self.assertRaises(ValidationError):
            self.member(birthdate="2015-06-01")
        kid = self.member(birthdate="2015-06-01",
                          guardian_name="Mom", guardian_phone="050-1112223")
        self.assertEqual(kid["guardian_name"], "Mom")

    def test_minor_guardian_enforced_on_update(self):
        member = self.member()
        with self.assertRaises(ValidationError):
            self.svc.update_member(member["id"], birthdate="2016-01-01")

    def test_health_flag_needs_notes(self):
        with self.assertRaises(ValidationError):
            self.member(health_flag=True)
        member = self.member(health_flag=True,
                             health_notes="Knee injury, no kneeling.")
        self.assertEqual(member["health_flag"], 1)

    def test_waiver_expiry_needs_signature(self):
        with self.assertRaises(ValidationError):
            self.member(waiver_signed=False, waiver_expires="2028-01-01")

    def test_emergency_contact_pair(self):
        with self.assertRaises(ValidationError):
            self.member(emergency_name="Tom")
        member = self.member(emergency_name="Tom",
                             emergency_phone="050-9998887")
        self.assertEqual(member["emergency_name"], "Tom")

    def test_duplicate_member(self):
        self.member("Dana Levi", email="dana@example.com")
        with self.assertRaises(ConflictError):
            self.member("Dana Levi", email="dana@example.com")
        # Same name, different contact is a different person.
        other = self.member("Dana Levi", email="dana2@example.com")
        self.assertTrue(other["id"])

    def test_update_member_unknown_field(self):
        member = self.member()
        with self.assertRaises(ValidationError):
            self.svc.update_member(member["id"], nickname="D")

    def test_list_members_filters(self):
        self.member(level="beginner")
        self.member(level="advanced", status="paused")
        self.assertEqual(len(self.svc.list_members(level="beginner")), 1)
        self.assertEqual(len(self.svc.list_members(status="paused")), 1)
        self.assertEqual(len(self.svc.list_members(search="member")), 2)

    def test_missing_member(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_member(9999)


class InstructorTests(YogaTestCase):
    def test_specialties_required(self):
        with self.assertRaises(ValidationError):
            self.svc.add_instructor("X", [])
        with self.assertRaises(ValidationError):
            self.svc.add_instructor("X", ["ballet"])

    def test_specialties_deduped_and_normalized(self):
        inst = self.svc.add_instructor("X", "yin, Yin, pilates-mat")
        self.assertEqual(inst["specialties"], ["pilates_mat", "yin"])

    def test_pay_percent_cap(self):
        with self.assertRaises(ValidationError):
            self.svc.add_instructor("X", ["yin"], pay_percent_bps=10001)
        with self.assertRaises(ValidationError):
            self.svc.add_instructor("X", ["yin"],
                                    pay_per_class_cents=-1)

    def test_update_specialties(self):
        updated = self.svc.update_instructor(
            self.maya["id"], specialties=["yin"])
        self.assertEqual(updated["specialties"], ["yin"])

    def test_certification_lifecycle(self):
        cert = self.svc.add_certification(
            self.maya["id"], "RYT-200", issued_on="2020-01-01",
            expires_on="2027-01-01")
        self.assertEqual(
            len(self.svc.get_instructor(self.maya["id"])
                ["certifications"]), 1)
        self.svc.remove_certification(cert["id"])
        self.assertEqual(
            len(self.svc.get_instructor(self.maya["id"])
                ["certifications"]), 0)

    def test_certification_expiry_before_issue(self):
        with self.assertRaises(ValidationError):
            self.svc.add_certification(
                self.maya["id"], "X", issued_on="2027-01-01",
                expires_on="2026-01-01")

    def test_availability_replace_and_clear(self):
        updated = self.svc.set_availability(self.maya["id"], [
            {"weekday": "monday", "start_time": "06:00",
             "end_time": "12:00"}])
        self.assertEqual(len(updated["availability"]), 1)
        cleared = self.svc.set_availability(self.maya["id"], [])
        self.assertEqual(cleared["availability"], [])

    def test_availability_validation(self):
        for windows in (
                [{"weekday": 7, "start_time": "06:00",
                  "end_time": "12:00"}],
                [{"weekday": "funday", "start_time": "06:00",
                  "end_time": "12:00"}],
                [{"weekday": 0, "start_time": "12:00",
                  "end_time": "06:00"}],
                [{"weekday": 0, "start_time": "06:00",
                  "end_time": "12:00"},
                 {"weekday": 0, "start_time": "11:00",
                  "end_time": "13:00"}]):
            with self.assertRaises(ValidationError):
                self.svc.set_availability(self.maya["id"], windows)

    def test_list_by_specialty(self):
        rows = self.svc.list_instructors(specialty="aerial")
        self.assertEqual([r["name"] for r in rows], ["Adam Rosen"])


class RoomTests(YogaTestCase):
    def test_duplicate_room_name(self):
        with self.assertRaises(ConflictError):
            self.svc.add_room("Sun Room", 10)

    def test_room_validation(self):
        with self.assertRaises(ValidationError):
            self.svc.add_room("New", 0)
        with self.assertRaises(ValidationError):
            self.svc.add_room("New", 10, reformers=-1)

    def test_update_room(self):
        updated = self.svc.update_room(self.plain["id"], heated=True,
                                       capacity=15)
        self.assertEqual(updated["heated"], 1)
        self.assertEqual(updated["capacity"], 15)


class PlanTests(YogaTestCase):
    def test_plan_kind_rules(self):
        with self.assertRaises(ValidationError):
            self.svc.add_plan("Bad", "unlimited", 100, credits_included=5)
        with self.assertRaises(ValidationError):
            self.svc.add_plan("Bad", "pack", 100, credits_included=0)
        with self.assertRaises(ValidationError):
            self.svc.add_plan("Bad", "drop_in", 100, credits_included=3)
        drop = self.svc.add_plan("Drop", "drop_in", 7000)
        self.assertEqual(drop["credits_included"], 1)

    def test_plan_restrictions_validated(self):
        with self.assertRaises(ValidationError):
            self.svc.add_plan("Bad", "pack", 100, credits_included=1,
                              specialty_restriction="ballet")
        plan = self.svc.add_plan(
            "Reformer Pack", "pack", 100, credits_included=5,
            specialty_restriction="pilates-reformer")
        self.assertEqual(plan["specialty_restriction"],
                         "pilates_reformer")

    def test_negative_price(self):
        with self.assertRaises(ValidationError):
            self.svc.add_plan("Bad", "pack", -5, credits_included=1)


class MembershipTests(YogaTestCase):
    def test_enroll_pack_grants_credits_and_invoice(self):
        member, membership = self.enrolled()
        self.assertEqual(membership["credits_remaining"], 10)
        self.assertEqual(membership["expires_on"], "2026-12-31")
        invoice = self.svc.get_invoice(membership["invoice_id"])
        self.assertEqual(invoice["total_cents"], 45000)
        self.assertEqual(invoice["kind"], "membership")
        ledger = self.svc.credit_ledger(
            membership_id=membership["id"])
        self.assertEqual([(e["kind"], e["delta"], e["balance_after"])
                          for e in ledger], [("grant", 10, 10)])

    def test_enroll_unlimited_no_credits(self):
        _member, membership = self.enrolled(plan=self.unlimited)
        self.assertEqual(membership["credits_remaining"], 0)
        self.assertEqual(self.svc.credit_ledger(
            membership_id=membership["id"]), [])

    def test_enroll_inactive_plan_and_left_member(self):
        plan = self.svc.add_plan("Old", "pack", 100, credits_included=1,
                                 active=False)
        member = self.member()
        with self.assertRaises(ConflictError):
            self.svc.enroll(member["id"], plan["id"])
        left = self.member(status="left")
        with self.assertRaises(ConflictError):
            self.svc.enroll(left["id"], self.pack["id"])

    def test_intro_offer_once_per_member(self):
        member, _m = self.enrolled(plan=self.intro)
        with self.assertRaises(ConflictError):
            self.svc.enroll(member["id"], self.intro["id"])

    def test_adjust_credits(self):
        _member, membership = self.enrolled()
        adjusted = self.svc.adjust_credits(membership["id"], 2,
                                           reason="goodwill")
        self.assertEqual(adjusted["credits_remaining"], 12)
        adjusted = self.svc.adjust_credits(membership["id"], -12)
        self.assertEqual(adjusted["credits_remaining"], 0)
        with self.assertRaises(ConflictError):
            self.svc.adjust_credits(membership["id"], -1)
        with self.assertRaises(ValidationError):
            self.svc.adjust_credits(membership["id"], 0)

    def test_adjust_unlimited_rejected(self):
        _member, membership = self.enrolled(plan=self.unlimited)
        with self.assertRaises(ConflictError):
            self.svc.adjust_credits(membership["id"], 1)

    def test_freeze_and_unfreeze_extends_expiry(self):
        _member, membership = self.enrolled()
        frozen = self.svc.freeze_membership(
            membership["id"], 10, today="2026-02-02")
        self.assertEqual(frozen["status"], "frozen")
        self.assertEqual(frozen["freeze_ends_on"], "2026-02-11")
        thawed = self.svc.unfreeze_membership(
            membership["id"], today="2026-02-12")
        self.assertEqual(thawed["status"], "active")
        self.assertEqual(thawed["freeze_days_used"], 10)
        self.assertEqual(thawed["expires_on"], "2027-01-10")

    def test_early_unfreeze_counts_actual_days(self):
        _member, membership = self.enrolled()
        self.svc.freeze_membership(membership["id"], 10,
                                   today="2026-02-02")
        thawed = self.svc.unfreeze_membership(membership["id"],
                                              today="2026-02-05")
        self.assertEqual(thawed["freeze_days_used"], 3)
        self.assertEqual(thawed["expires_on"], "2027-01-03")

    def test_freeze_allowance_enforced(self):
        _member, membership = self.enrolled(plan=self.unlimited)
        with self.assertRaises(ConflictError):
            self.svc.freeze_membership(membership["id"], 15,
                                       today="2026-02-02")
        self.svc.freeze_membership(membership["id"], 14,
                                   today="2026-02-02")
        self.svc.unfreeze_membership(membership["id"],
                                     today="2026-02-16")
        with self.assertRaises(ConflictError):
            self.svc.freeze_membership(membership["id"], 1,
                                       today="2026-02-17")

    def test_freeze_no_allowance_plan(self):
        _member, membership = self.enrolled(plan=self.intro)
        with self.assertRaises(ConflictError):
            self.svc.freeze_membership(membership["id"], 1,
                                       today="2026-02-02")

    def test_cancel_membership_forfeits_and_voids_unpaid(self):
        _member, membership = self.enrolled()
        result = self.svc.cancel_membership(membership["id"])
        self.assertEqual(result["credits_forfeited"], 10)
        self.assertEqual(result["invoice"], "voided_unpaid")
        self.assertEqual(
            self.svc.get_membership(membership["id"])
            ["credits_remaining"], 0)
        ledger = self.svc.credit_ledger(membership_id=membership["id"])
        self.assertEqual(ledger[-1]["kind"], "forfeit")
        self.assertEqual(ledger[-1]["balance_after"], 0)
        with self.assertRaises(ConflictError):
            self.svc.cancel_membership(membership["id"])

    def test_cancel_paid_membership_stays_refundable(self):
        _member, membership = self.enrolled()
        self.svc.record_payment(membership["invoice_id"], 45000)
        result = self.svc.cancel_membership(membership["id"])
        self.assertEqual(result["invoice"], "paid_refundable")
        refund = self.svc.refund_payment(membership["invoice_id"], 45000)
        self.assertEqual(refund["invoice"]["balance_cents"], 45000)

    def test_cancel_partially_paid_writes_off_remainder(self):
        _member, membership = self.enrolled()
        self.svc.record_payment(membership["invoice_id"], 10000)
        result = self.svc.cancel_membership(membership["id"])
        self.assertEqual(result["invoice"], "written_off_remainder")
        invoice = self.svc.get_invoice(membership["invoice_id"])
        self.assertEqual(invoice["status"], "written_off")
        self.assertEqual(invoice["refundable_cents"], 10000)

    def test_expire_memberships(self):
        member = self.member()
        membership = self.svc.enroll(member["id"], self.intro["id"],
                                     starts_on="2026-01-01")
        result = self.svc.expire_memberships(today="2026-04-01")
        self.assertIn(membership["id"], result["expired_membership_ids"])
        expired = self.svc.get_membership(membership["id"])
        self.assertEqual(expired["status"], "expired")
        self.assertEqual(expired["credits_remaining"], 0)
        ledger = self.svc.credit_ledger(membership_id=membership["id"])
        self.assertEqual(ledger[-1]["kind"], "expire")
        # Idempotent.
        self.assertEqual(self.svc.expire_memberships(
            today="2026-04-02")["count"], 0)

    def test_settings_roundtrip_and_validation(self):
        settings = self.svc.update_settings({"tax_rate_bps": "1700",
                                             "studio_name": "Lotus"})
        self.assertEqual(settings["tax_rate_bps"], "1700")
        with self.assertRaises(ValidationError):
            self.svc.update_settings({"open_time": "23:00"})
        with self.assertRaises(ValidationError):
            self.svc.update_settings({"unknown_key": "1"})
