"""Regression tests for the independent adversarial review.

One test (or more) per finding C1-C4, M1-M11, m1-m11 in
docs/REVIEW.md, exercising the cross-feature sequences the original
suite missed (excused->studio-cancel, freeze->expire,
no-show->correct->no-show, cancel-membership->waitlist, ...).
"""
import copy
import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

from helpers import ConflictError, ValidationError, YogaTestCase

from yogadesk import YogaService, io_csv
from yogadesk.cli import main as cli_main
from yogadesk.errors import YogaError
from yogadesk.web import make_handler, render_overview


class CriticalTests(YogaTestCase):
    def test_c1_excused_then_studio_cancel_mints_no_credit(self):
        member, membership = self.enrolled()
        session = self.session()
        booking = self.svc.book(session["id"], member["id"])
        self.svc.mark_attendance(booking["id"], "excused",
                                 now=datetime(2026, 2, 3, 12, 0))
        self.assertEqual(self.svc.get_membership(membership["id"])
                         ["credits_remaining"], 10)
        result = self.svc.cancel_session(
            session["id"], now=datetime(2026, 2, 3, 13, 0))
        self.assertEqual(result["credits_refunded"], 0)
        after = self.svc.get_membership(membership["id"])
        self.assertEqual(after["credits_remaining"], 10)
        self.assertEqual(after["credits_used"], 0)
        kinds = [e["kind"] for e in
                 self.svc.credit_ledger(membership_id=membership["id"])]
        self.assertEqual(kinds, ["grant", "consume", "refund"])
        self.assertEqual(self.svc.get_booking(booking["id"])
                         ["settlement"], "excused_credit_refunded")

    def test_c1_no_show_then_studio_cancel_no_refund_fee_stands(self):
        self.svc.update_settings({"no_show_fee_cents": "2000"})
        member, membership = self.enrolled()
        session = self.session()
        booking = self.svc.book(session["id"], member["id"])
        marked = self.svc.mark_attendance(
            booking["id"], "no_show", now=datetime(2026, 2, 3, 19, 30))
        result = self.svc.cancel_session(
            session["id"], now=datetime(2026, 2, 3, 20, 0))
        self.assertEqual(result["credits_refunded"], 0)
        self.assertEqual(self.svc.get_membership(membership["id"])
                         ["credits_remaining"], 9)
        self.assertEqual(self.svc.get_invoice(marked["fee_invoice_id"])
                         ["status"], "open")

    def test_c1_present_then_studio_cancel_no_refund(self):
        member, membership = self.enrolled()
        session = self.session()
        booking = self.svc.book(session["id"], member["id"])
        self.svc.mark_attendance(booking["id"], "present",
                                 now=datetime(2026, 2, 3, 18, 5))
        result = self.svc.cancel_session(
            session["id"], now=datetime(2026, 2, 3, 18, 30))
        self.assertEqual(result["credits_refunded"], 0)
        self.assertEqual(self.svc.get_membership(membership["id"])
                         ["credits_remaining"], 9)

    def test_c2_expire_never_expires_frozen_membership(self):
        plan = self.svc.add_plan("Short Pack", "pack", 10000,
                                 credits_included=5, validity_days=41,
                                 max_freeze_days=30)
        member = self.member()
        membership = self.svc.enroll(member["id"], plan["id"],
                                     starts_on="2026-01-01")
        self.assertEqual(membership["expires_on"], "2026-02-10")
        self.svc.freeze_membership(membership["id"], 30,
                                   today="2026-02-09")
        result = self.svc.expire_memberships(today="2026-02-15")
        self.assertNotIn(membership["id"],
                         result["expired_membership_ids"])
        frozen = self.svc.get_membership(membership["id"])
        self.assertEqual(frozen["status"], "frozen")
        self.assertEqual(frozen["credits_remaining"], 5)
        # Unfreezing after the freeze extends expiry by frozen days.
        unfrozen = self.svc.unfreeze_membership(membership["id"],
                                                today="2026-03-11")
        self.assertEqual(unfrozen["status"], "active")
        self.assertGreater(unfrozen["expires_on"], "2026-02-10")
        self.assertEqual(unfrozen["credits_remaining"], 5)

    def _backup_base(self):
        member, membership = self.enrolled()
        session = self.session()
        booking = self.svc.book(session["id"], member["id"])
        workshop = self.svc.add_workshop(
            "WS", self.maya["id"], self.sun["id"], "2026-02-07T10:00",
            price_cents=10000, capacity=5)
        self.svc.sell_workshop_tickets(workshop["id"], 1,
                                       buyer_name="Walk In")
        return io_csv.backup_dict(self.svc), member, membership, booking

    def test_c3_backup_validation_rejects_tampering(self):
        base, _member, _ms, _booking = self._backup_base()

        def tamper(fn):
            data = copy.deepcopy(base)
            fn(data["tables"])
            return data

        cases = {
            "empty prop_types": lambda t: t.update(prop_types=[]),
            "garbage membership expiry": lambda t: t["memberships"][0]
                .update(expires_on="not-a-date"),
            "garbage invoice issue": lambda t: t["invoices"][0]
                .update(issued_on="garbage"),
            "negative reformers": lambda t: t["rooms"][0]
                .update(reformers=-1),
            "negative plan credits": lambda t: t["plans"][0]
                .update(credits_included=-3),
            "negative validity": lambda t: t["plans"][0]
                .update(validity_days=-10),
            "negative freeze used": lambda t: t["memberships"][0]
                .update(freeze_days_used=-100),
            "freeze used over allowance": lambda t: t["memberships"][0]
                .update(freeze_days_used=31),
            "pay percent huge": lambda t: t["instructors"][0]
                .update(pay_percent_bps=999999),
            "capacity string": lambda t: t["rooms"][0]
                .update(capacity="abc"),
            "capacity bool": lambda t: t["rooms"][0]
                .update(capacity=True),
            "missing column": lambda t: t["members"][0].pop("name"),
            "extra column": lambda t: t["members"][0].update(x=1),
            "workshop class_type bogus": lambda t: t["workshops"][0]
                .update(class_type="bogus_type"),
            "workshop level bogus": lambda t: t["workshops"][0]
                .update(level="grandmaster"),
            "session level bogus": lambda t: t["class_sessions"][0]
                .update(level="grandmaster"),
            "dangling invoice membership": lambda t: t["invoices"][0]
                .update(membership_id=888),
            "dangling ledger booking": lambda t:
                t["credit_ledger"][0].update(booking_id=999),
            "settings open after close": lambda t: [
                r.update(value="22:00") for r in t["settings"]
                if r["key"] == "open_time"],
            "settings missing key": lambda t: t.update(
                settings=[r for r in t["settings"]
                          if r["key"] != "currency"]),
            "ledger balance mismatch": lambda t: t["credit_ledger"][0]
                .update(balance_after=7),
            "bookings over capacity": lambda t:
                t["class_sessions"][0].update(capacity=0),
            "duplicate room case": lambda t: t["rooms"].append(
                dict(t["rooms"][0], id=999,
                     name=t["rooms"][0]["name"].lower())),
            "zero invoice open": lambda t: t["invoices"][0].update(
                subtotal_cents=0, tax_cents=0, total_cents=0),
            "tax rate mismatch": lambda t: t["invoices"][0].update(
                tax_rate_bps=1700),
            "weekday out of range": lambda t:
                t["instructor_availability"].append(
                    {"id": 999, "instructor_id": 1, "weekday": 9,
                     "start_time": "06:00", "end_time": "07:00"}),
            "null name": lambda t: t["members"][0].update(name=None),
        }
        for name, fn in cases.items():
            with self.subTest(case=name):
                with self.assertRaises(ValidationError):
                    io_csv.restore_backup(self.svc, tamper(fn))
        # Overpaid invoice (payment sum beyond total).
        data = copy.deepcopy(base)
        invoice_id = data["tables"]["invoices"][0]["id"]
        data["tables"]["payments"].append({
            "id": 999, "invoice_id": invoice_id, "kind": "payment",
            "method": "cash", "amount_cents": 999999,
            "paid_on": "2026-02-02", "note": "",
            "created_at": "2026-02-02T09:00:00"})
        with self.assertRaises(ValidationError):
            io_csv.restore_backup(self.svc, data)
        # Live data untouched; the clean backup still restores.
        self.assertTrue(io_csv.restore_backup(
            self.svc, copy.deepcopy(base))["restored"])

    def test_c4_paid_no_show_fee_correction_refused_no_double(self):
        self.svc.update_settings({"no_show_fee_cents": "2000"})
        member, _ms = self.enrolled()
        session = self.session()
        booking = self.svc.book(session["id"], member["id"])
        marked = self.svc.mark_attendance(
            booking["id"], "no_show", now=datetime(2026, 2, 3, 19, 30))
        fee_id = marked["fee_invoice_id"]
        self.svc.record_payment(fee_id, 2000, paid_on="2026-02-03")
        with self.assertRaises(ConflictError):
            self.svc.mark_attendance(
                booking["id"], "present",
                now=datetime(2026, 2, 3, 19, 45))
        # Still exactly one fee invoice, paid, linked.
        fees = [i for i in self.svc.list_invoices(member_id=member["id"])
                if i["kind"] == "fee"]
        self.assertEqual(len(fees), 1)
        self.assertEqual(self.svc.get_booking(booking["id"])
                         ["fee_invoice_id"], fee_id)
        # absent <-> no_show rename keeps the same fee invoice.
        renamed = self.svc.mark_attendance(
            booking["id"], "absent", now=datetime(2026, 2, 3, 20, 0))
        self.assertEqual(renamed["fee_invoice_id"], fee_id)
        fees = [i for i in self.svc.list_invoices(member_id=member["id"])
                if i["kind"] == "fee"]
        self.assertEqual(len(fees), 1)

    def test_c4_unpaid_fee_correction_voids_then_recharges_once(self):
        self.svc.update_settings({"no_show_fee_cents": "2000"})
        member, _ms = self.enrolled()
        session = self.session()
        booking = self.svc.book(session["id"], member["id"])
        marked = self.svc.mark_attendance(
            booking["id"], "no_show", now=datetime(2026, 2, 3, 19, 30))
        self.svc.mark_attendance(booking["id"], "present",
                                 now=datetime(2026, 2, 3, 19, 45))
        self.assertEqual(self.svc.get_invoice(marked["fee_invoice_id"])
                         ["status"], "void")
        again = self.svc.mark_attendance(
            booking["id"], "no_show", now=datetime(2026, 2, 3, 20, 0))
        self.assertNotEqual(again["fee_invoice_id"],
                            marked["fee_invoice_id"])
        open_fees = [i for i in
                     self.svc.list_invoices(member_id=member["id"])
                     if i["kind"] == "fee" and i["status"] == "open"]
        self.assertEqual(len(open_fees), 1)


class MajorTests(YogaTestCase):
    def test_m1_cancel_membership_promotes_waitlist(self):
        session = self.session(capacity=1)
        member_a, membership_a = self.enrolled()
        member_b, _ms_b = self.enrolled()
        self.svc.book(session["id"], member_a["id"])
        self.svc.join_waitlist(session["id"], member_b["id"])
        result = self.svc.cancel_membership(membership_a["id"])
        self.assertEqual(len(result["promoted_booking_ids"]), 1)
        promoted = self.svc.get_booking(result["promoted_booking_ids"][0])
        self.assertEqual(promoted["member_id"], member_b["id"])
        self.assertEqual(self.svc.get_session(session["id"])
                         ["booked_count"], 1)

    def test_m2_expire_settles_bookings_and_waitlist(self):
        session = self.session(capacity=1)
        member_a, membership_a = self.enrolled(plan=self.intro)
        member_b, _ms_b = self.enrolled()
        booking = self.svc.book(session["id"], member_a["id"])
        self.svc.join_waitlist(session["id"], member_b["id"])
        result = self.svc.expire_memberships(today="2026-04-01")
        self.assertIn(membership_a["id"],
                      result["expired_membership_ids"])
        self.assertEqual(self.svc.get_booking(booking["id"])["status"],
                         "cancelled")
        self.assertEqual(self.svc.get_session(session["id"])
                         ["booked_count"], 0)
        waiting = self.svc.list_waitlist(session_id=session["id"],
                                         status="waiting")
        self.assertEqual(waiting, [])
        # Completing the session pays no revenue share on the
        # expired member's booking value.
        self.svc.complete_session(session["id"],
                                  now=datetime(2026, 2, 3, 19, 0))
        payroll = self.reports.instructor_payroll()
        self.assertEqual(payroll["lines"][0]["revenue_cents"], 0)

    def test_m3_private_overlap_and_past_rejected(self):
        member, _ms = self.enrolled()
        self.svc.book_private_session(
            member["id"], self.maya["id"], self.plain["id"],
            "2026-02-03T18:00", focus="hatha", price_cents=10000)
        with self.assertRaises(ConflictError):
            self.svc.book_private_session(
                member["id"], self.adam["id"], self.sun["id"],
                "2026-02-03T18:30", focus="hatha", price_cents=10000)
        with self.assertRaises(ConflictError):
            self.svc.book_private_session(
                member["id"], self.maya["id"], self.plain["id"],
                "2020-01-06T10:00", focus="hatha", price_cents=10000)

    def test_m4_workshop_sale_rechecks_safety_and_member(self):
        workshop = self.svc.add_workshop(
            "Reformer WS", self.noa["id"], self.reformer_room["id"],
            "2026-02-07T10:00", class_type="pilates_reformer",
            capacity=2, price_cents=10000)
        self.svc.update_room(self.reformer_room["id"], reformers=0)
        with self.assertRaises(ConflictError):
            self.svc.sell_workshop_tickets(workshop["id"], 1,
                                           buyer_name="Walk In")
        self.svc.update_room(self.reformer_room["id"], reformers=6)
        left = self.member(status="left")
        with self.assertRaises(ConflictError):
            self.svc.sell_workshop_tickets(workshop["id"], 1,
                                           member_id=left["id"])
        no_waiver = self.member(waiver_signed=False, waiver_expires="")
        with self.assertRaises(ConflictError):
            self.svc.sell_workshop_tickets(workshop["id"], 1,
                                           member_id=no_waiver["id"])
        advanced = self.svc.add_workshop(
            "Adv WS", self.maya["id"], self.sun["id"],
            "2026-02-08T10:00", level="advanced", capacity=5,
            price_cents=10000)
        beginner = self.member(level="beginner")
        with self.assertRaises(ConflictError):
            self.svc.sell_workshop_tickets(advanced["id"], 1,
                                           member_id=beginner["id"])
        with self.assertRaises(ConflictError):
            self.svc.sell_workshop_tickets(
                advanced["id"], 1, buyer_name="Late",
                now=datetime(2026, 2, 8, 10, 30))

    def test_m5_prenatal_cert_strict_match(self):
        sara = self.svc.add_instructor("Sara", ["prenatal"])
        self.svc.add_certification(
            sara["id"], "NOT prenatal - revoked",
            issued_on="2030-01-01", expires_on="")
        with self.assertRaises(ConflictError):
            self.session(instructor=sara, room=self.plain,
                         class_type="prenatal")
        # No-expiry cert is not accepted for prenatal.
        self.svc.add_certification(
            sara["id"], "Prenatal Yoga", issued_on="2022-01-01",
            expires_on="")
        with self.assertRaises(ConflictError):
            self.session(instructor=sara, room=self.plain,
                         class_type="prenatal")
        # Issued after the class date does not count either.
        self.svc.add_certification(
            sara["id"], "Prenatal Yoga Advanced",
            issued_on="2026-06-01", expires_on="2028-06-01")
        with self.assertRaises(ConflictError):
            self.session(instructor=sara, room=self.plain,
                         class_type="prenatal")
        # The legitimate hyphenated name with valid dates works.
        self.svc.add_certification(
            sara["id"], "Pre-Natal Yoga Teacher Training",
            issued_on="2022-01-01", expires_on="2028-01-01")
        session = self.session(instructor=sara, room=self.plain,
                               class_type="prenatal")
        self.assertEqual(session["class_type"], "prenatal")

    def test_m6_void_invoice_refuses_live_entitlements(self):
        member, membership = self.enrolled()
        with self.assertRaises(ConflictError):
            self.svc.void_invoice(membership["invoice_id"])
        workshop = self.svc.add_workshop(
            "WS", self.maya["id"], self.sun["id"], "2026-02-07T10:00",
            price_cents=10000, capacity=5)
        ticket = self.svc.sell_workshop_tickets(
            workshop["id"], 1, buyer_name="Walk In")
        with self.assertRaises(ConflictError):
            self.svc.void_invoice(ticket["invoice_id"])
        product = self.svc.add_product("MAT-9", "Mat", 10000,
                                       stock_qty=3)
        sale = self.svc.sell_products([(product["id"], 1)],
                                      buyer_name="Walk In")
        with self.assertRaises(ConflictError):
            self.svc.void_invoice(sale["invoice_id"])
        private = self.svc.book_private_session(
            member["id"], self.maya["id"], self.plain["id"],
            "2026-02-04T10:00", focus="hatha", price_cents=10000)
        with self.assertRaises(ConflictError):
            self.svc.void_invoice(private["invoice_id"])
        # The member can still book on the un-voided membership.
        self.assertTrue(self.svc.book(self.session()["id"],
                                      member["id"]))

    def test_m7_plan_edits_do_not_rewrite_live_memberships(self):
        member, membership = self.enrolled()
        with self.assertRaises(ConflictError):
            self.svc.update_plan(self.pack["id"], kind="unlimited",
                                 credits_included=0)
        self.svc.update_plan(self.pack["id"], price_cents=1,
                             credits_included=99, max_freeze_days=0)
        booking = self.svc.book(self.session()["id"], member["id"])
        # Still a pack: credit consumed at the sold per-credit value.
        self.assertEqual(booking["credit_consumed"], 1)
        self.assertEqual(booking["value_cents"], 4500)
        frozen = self.svc.freeze_membership(membership["id"], 10,
                                            today="2026-02-02")
        self.assertEqual(frozen["status"], "frozen")
        # Intro history survives editing the intro plan's kind.
        member2, _ms2 = self.enrolled(plan=self.intro)
        with self.assertRaises(ConflictError):
            self.svc.update_plan(self.intro["id"], kind="pack")
        with self.assertRaises(ConflictError):
            self.svc.enroll(member2["id"], self.intro["id"])

    def test_m8_backdated_creation_rejected_or_flagged(self):
        with self.assertRaises(ConflictError):
            self.session(starts_at="2020-01-06T18:00")
        with self.assertRaises(ConflictError):
            self.svc.add_workshop("Old", self.maya["id"],
                                  self.sun["id"], "2020-01-06T10:00")
        member, _ms = self.enrolled()
        with self.assertRaises(ConflictError):
            self.svc.book_private_session(
                member["id"], self.maya["id"], self.plain["id"],
                "2020-01-06T10:00", price_cents=10000)
        # Explicit backfill is flagged and excluded from payroll.
        backfilled = self.svc.create_session(
            self.maya["id"], self.sun["id"], "vinyasa",
            "2020-01-06T18:00", backfill=True)
        self.assertEqual(backfilled["backfill"], 1)
        self.svc.complete_session(backfilled["id"],
                                  now=datetime(2026, 2, 2, 9, 0))
        self.assertEqual(self.reports.instructor_payroll()["lines"],
                         [])
        # Earlier today is a same-day record, also flagged.
        earlier = self.session(starts_at="2026-02-02T07:00")
        self.assertEqual(earlier["backfill"], 1)

    def test_m9_payroll_snapshot_and_unpaid_disclosure(self):
        session = self.session()
        member, membership = self.enrolled()
        booking = self.svc.book(session["id"], member["id"])
        self.svc.mark_attendance(booking["id"], "present",
                                 now=datetime(2026, 2, 3, 18, 5))
        self.svc.complete_session(session["id"],
                                  now=datetime(2026, 2, 3, 19, 0))
        before = self.reports.instructor_payroll()
        line = before["lines"][0]
        self.assertEqual(line["revenue_cents"], 4500)
        self.assertEqual(line["collected_revenue_cents"], 0)
        self.assertEqual(line["unpaid_revenue_cents"], 4500)
        # Raising pay afterwards must not rewrite the closed period.
        self.svc.update_instructor(self.maya["id"],
                                   pay_per_class_cents=99900,
                                   pay_percent_bps=9000)
        after = self.reports.instructor_payroll()
        self.assertEqual(after["total_pay_cents"],
                         before["total_pay_cents"])
        # Once collected, the line reports it as collected.
        self.svc.record_payment(membership["invoice_id"], 45000)
        paid = self.reports.instructor_payroll()["lines"][0]
        self.assertEqual(paid["collected_revenue_cents"], 4500)
        self.assertEqual(paid["unpaid_revenue_cents"], 0)

    def test_m10_lost_and_damaged_props_leave_pool(self):
        self.svc.update_prop_type("wheel", total_qty=1)
        member = self.member()
        rental = self.svc.rent_prop(member["id"], "wheel",
                                   rented_on="2026-02-02")
        self.svc.return_prop(rental["id"], returned_on="2026-02-03",
                             lost=True)
        wheel = [p for p in self.svc.list_prop_types()
                 if p["kind"] == "wheel"][0]
        self.assertEqual(wheel["total_qty"], 0)
        self.assertEqual(wheel["available"], 0)
        with self.assertRaises(ConflictError):
            self.svc.rent_prop(member["id"], "wheel",
                               rented_on="2026-02-03")
        # Damaged returns are quarantined, not re-rentable.
        self.svc.update_prop_type("strap", total_qty=1)
        rental = self.svc.rent_prop(member["id"], "strap",
                                    rented_on="2026-02-02")
        self.svc.return_prop(rental["id"], returned_on="2026-02-03",
                             damage_fee_cents=500,
                             damage_notes="Frayed.")
        strap = [p for p in self.svc.list_prop_types()
                 if p["kind"] == "strap"][0]
        self.assertEqual(strap["damaged_quarantined"], 1)
        self.assertEqual(strap["available"], 0)

    def test_m11_pre_class_excused_frees_place_and_promotes(self):
        session = self.session(capacity=1)
        member_a, _ms_a = self.enrolled()
        member_b, _ms_b = self.enrolled()
        booking = self.svc.book(session["id"], member_a["id"])
        self.svc.join_waitlist(session["id"], member_b["id"])
        self.svc.mark_attendance(booking["id"], "excused",
                                 now=datetime(2026, 2, 3, 12, 0))
        after = self.svc.get_session(session["id"])
        self.assertEqual(after["booked_count"], 1)  # B promoted in
        bookings = self.svc.list_bookings(session_id=session["id"],
                                          status="booked")
        occupants = [b for b in bookings
                     if b["attendance"] != "excused"]
        self.assertEqual([b["member_id"] for b in occupants],
                         [member_b["id"]])
        # The excused member is no longer blocked by overlap, and
        # cannot reclaim the place that was given away.
        other = self.session(starts_at="2026-02-03T18:30",
                             room=self.plain, instructor=self.adam,
                             class_type="hatha")
        self.assertTrue(self.svc.book(other["id"], member_a["id"]))
        with self.assertRaises(ConflictError):
            self.svc.mark_attendance(
                booking["id"], "present",
                now=datetime(2026, 2, 3, 18, 5))


class MinorTests(YogaTestCase):
    def test_m1_cancel_booking_after_start_rejected(self):
        self.svc.update_settings({"late_cancel_fee_cents": "2500"})
        member, _ms = self.enrolled()
        booking = self.svc.book(self.session()["id"], member["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_booking(
                booking["id"], now=datetime(2026, 2, 5, 9, 0))
        fees = [i for i in self.svc.list_invoices(member_id=member["id"])
                if i["kind"] == "fee"]
        self.assertEqual(fees, [])

    def test_m2_lost_deposit_not_taxed_on_top(self):
        self.svc.update_settings({"tax_rate_bps": "1700"})
        member = self.member()
        rental = self.svc.rent_prop(member["id"], "mat",
                                    rented_on="2026-02-02",
                                    due_on="2026-02-03")
        returned = self.svc.return_prop(rental["id"],
                                        returned_on="2026-02-03",
                                        lost=True)
        fee = self.svc.get_invoice(returned["fee_invoice_id"])
        # Deposit 2000 covers the lost mat exactly; no VAT on top.
        self.assertEqual(fee["total_cents"], 2000)
        self.assertEqual(fee["balance_cents"], 0)
        self.assertEqual(returned["deposit_refunded_cents"], 0)
        # Clean return: net position vs unpaid rental fee is shown.
        rental = self.svc.rent_prop(member["id"], "towel",
                                    rented_on="2026-02-02",
                                    due_on="2026-02-03")
        returned = self.svc.return_prop(rental["id"],
                                        returned_on="2026-02-03")
        self.assertEqual(returned["deposit_refunded_cents"], 1000)
        # Rental fee 300 + 17% VAT is still owed; net is shown.
        self.assertEqual(returned["rental_balance_cents"], 351)
        self.assertEqual(returned["net_deposit_position_cents"], 649)

    def test_m3_zero_invoice_paid_and_writeoff_refund(self):
        plan = self.svc.add_plan("Free Trial", "intro", 0,
                                 credits_included=1, validity_days=7)
        _member, membership = self.enrolled(plan=plan)
        invoice = self.svc.get_invoice(membership["invoice_id"])
        self.assertEqual(invoice["status"], "paid")
        self.assertEqual(self.reports.summary()["open_invoice_count"],
                         0)
        member = self.member()
        invoice = self.svc.create_invoice(member["id"], 5000)
        self.svc.record_payment(invoice["id"], 2000)
        self.svc.write_off_invoice(invoice["id"])
        refund = self.svc.refund_payment(invoice["id"], 2000)
        self.assertEqual(refund["invoice"]["refundable_cents"], 0)
        self.assertEqual(refund["invoice"]["status"], "written_off")

    def test_m4_payment_dates_bounded(self):
        member = self.member()
        invoice = self.svc.create_invoice(member["id"], 10000)
        with self.assertRaises(ValidationError):
            self.svc.record_payment(invoice["id"], 100,
                                    paid_on="2030-01-01")
        with self.assertRaises(ValidationError):
            self.svc.record_payment(invoice["id"], 100,
                                    paid_on="2020-01-01")
        self.svc.record_payment(invoice["id"], 10000)
        with self.assertRaises(ValidationError):
            self.svc.refund_payment(invoice["id"], 100,
                                    paid_on="2020-01-01")
        with self.assertRaises(ValidationError):
            self.svc.refund_payment(invoice["id"], 100,
                                    paid_on="2030-01-01")

    def test_m5_csv_physical_rows_and_product_active(self):
        text = ('name,email,notes\n'
                '"Good\nOne",good@example.com,x\n'
                '\n'
                'Bad One,not-an-email,y\n')
        with self.assertRaises(ValidationError) as ctx:
            io_csv.import_csv(self.svc, "members", text)
        self.assertIn("row 5", str(ctx.exception))
        io_csv.import_csv(
            self.svc, "products",
            "sku,name,price_cents,category,stock_qty,active\n"
            "OLD-1,Old Mat,1000,mat,2,0\n")
        product = [p for p in self.svc.list_products()
                   if p["sku"] == "OLD-1"][0]
        self.assertEqual(product["active"], 0)

    def test_m6_timetable_slot_validation_and_seasons(self):
        with self.assertRaises(ConflictError):
            self.svc.add_timetable_slot(
                "tuesday", "03:00", self.maya["id"], self.sun["id"],
                "vinyasa", capacity=10)
        self.svc.set_availability(
            self.maya["id"],
            [{"weekday": "tuesday", "start_time": "06:00",
              "end_time": "12:00"}])
        with self.assertRaises(ConflictError):
            self.svc.add_timetable_slot(
                "tuesday", "18:00", self.maya["id"], self.sun["id"],
                "vinyasa", capacity=10)
        self.svc.set_availability(self.maya["id"], [])
        self.svc.add_timetable_slot(
            "tuesday", "18:00", self.maya["id"], self.sun["id"],
            "vinyasa", capacity=10, effective_from="2026-02-01",
            effective_to="2026-05-31")
        # Seasonal successor, disjoint range: accepted.
        successor = self.svc.add_timetable_slot(
            "tuesday", "18:00", self.maya["id"], self.sun["id"],
            "vinyasa", capacity=10, effective_from="2026-06-01",
            effective_to="2026-08-31")
        self.assertTrue(successor["id"])
        # Overlapping range at the same time: still a conflict.
        with self.assertRaises(ConflictError):
            self.svc.add_timetable_slot(
                "tuesday", "18:30", self.maya["id"], self.plain["id"],
                "vinyasa", capacity=10, effective_from="2026-03-01",
                effective_to="2026-04-01")

    def test_m7_duplicate_waitlist_conflict_not_sqlite(self):
        session = self.session(capacity=1)
        member_a, _a = self.enrolled()
        member_b, _b = self.enrolled()
        self.svc.book(session["id"], member_a["id"])
        self.svc.join_waitlist(session["id"], member_b["id"])
        with self.assertRaises(ConflictError):
            self.svc.join_waitlist(session["id"], member_b["id"])

    def test_m8_cli_now_corrupt_db_and_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "cli.db")
            for bad_now in ("2026-02-02T09:00+02:00", "2026-02-02"):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = cli_main(["--db", db, "--now", bad_now,
                                     "summary"])
                self.assertEqual(code, 1)
                self.assertIn("error", json.loads(err.getvalue()))
                self.assertNotIn("Traceback", err.getvalue())
            corrupt = os.path.join(tmp, "corrupt.db")
            with open(corrupt, "wb") as fh:
                fh.write(b"this is not a sqlite database" * 10)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli_main(["--db", corrupt, "summary"])
            self.assertEqual(code, 1)
            self.assertIn("error", json.loads(err.getvalue()))
            self.assertNotIn("Traceback", err.getvalue())
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli_main(["--db", db, "serve",
                                 "--port", "99999"])
            self.assertEqual(code, 1)
            self.assertIn("error", json.loads(err.getvalue()))
        # A timezone-aware clock is rejected on the clock path too.
        aware = YogaService(
            ":memory:",
            clock=lambda: datetime(2026, 2, 2, 9, 0,
                                   tzinfo=timezone.utc))
        with self.assertRaises(ValidationError):
            aware.add_member("TZ Test")
        aware.close()

    def test_m9_dashboard_upcoming_and_headers(self):
        self.session(starts_at="2026-02-02T07:00")  # earlier today
        page = render_overview(self.svc)
        self.assertNotIn("2026-02-02T07:00", page)
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(lambda: self.svc))
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/", timeout=5) as resp:
                headers = resp.headers
            self.assertEqual(headers.get("Cache-Control"), "no-store")
            self.assertIn("default-src 'none'",
                          headers.get("Content-Security-Policy", ""))
            self.assertEqual(headers.get("X-Content-Type-Options"),
                             "nosniff")
        finally:
            server.shutdown()
            server.server_close()

    def test_m10_reports_tax_basis_frozen_expiring_credit_value(self):
        self.svc.update_settings({"tax_rate_bps": "1700"})
        product = self.svc.add_product("MAT-2", "Mat", 10000,
                                       category="mat", stock_qty=5)
        self.svc.sell_products([(product["id"], 2)],
                               buyer_name="Walk In",
                               sold_on="2026-02-01")
        retail = self.reports.retail()
        self.assertEqual(retail["gross_cents"], 20000)
        self.assertEqual(retail["gross_cents"],
                         retail["by_category"]["mat"]["revenue_cents"])
        self.assertEqual(retail["gross_incl_tax_cents"], 23400)
        # Frozen membership expiring within horizon is listed.
        _member, membership = self.enrolled(plan=self.intro)
        self.svc.update_plan(self.intro["id"], max_freeze_days=30)
        # Snapshot allowance was 0 at enrollment; use pack instead.
        _m2, pack_ms = self.enrolled()
        self.svc.freeze_membership(pack_ms["id"], 10,
                                   today="2026-02-02")
        health = self.reports.membership_health(
            today="2026-12-20", expiring_within_days=30)
        self.assertIn(pack_ms["id"],
                      [m["id"] for m in health["frozen_memberships"]])
        self.assertIn(pack_ms["id"],
                      [m["id"] for m in health["expiring_memberships"]])
        # Per-credit values sum to the pack price exactly.
        odd = self.svc.add_plan("Odd Pack", "pack", 101,
                                credits_included=2, validity_days=365)
        member3, _ms3 = self.enrolled(plan=odd)
        first = self.svc.book(self.session()["id"], member3["id"])
        second_session = self.session(starts_at="2026-02-04T18:00")
        second = self.svc.book(second_session["id"], member3["id"])
        self.assertEqual(first["value_cents"] + second["value_cents"],
                         101)
        # Goodwill adjustment does not dilute attributed value.
        member4, ms4 = self.enrolled()
        self.svc.adjust_credits(ms4["id"], 90)
        booking = self.svc.book(
            self.session(starts_at="2026-02-05T18:00")["id"],
            member4["id"])
        self.assertEqual(booking["value_cents"], 4500)

    def test_m11_assorted_integrity(self):
        # Future-version DB is refused, never silently downgraded.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "future.db")
            svc = YogaService(path)
            svc.close()
            conn = sqlite3.connect(path)
            conn.execute("PRAGMA user_version = 99")
            conn.commit()
            conn.close()
            with self.assertRaises(YogaError):
                YogaService(path)
            conn = sqlite3.connect(path)
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            conn.close()
            self.assertEqual(version, 99)
        self.assertEqual(self.svc.store.integrity()["schema_version"],
                         2)
        # Case-insensitive uniqueness for rooms and SKUs.
        with self.assertRaises(ConflictError):
            self.svc.add_room("sun room", 10)
        self.svc.add_product("ABC-1", "Thing", 100, stock_qty=1)
        with self.assertRaises(ConflictError):
            self.svc.add_product("abc-1", "Other", 100, stock_qty=1)
        # Age gating: child in hot yoga, adult in kids, adult in
        # seniors are all refused; a child in kids is fine.
        kid = self.member(
            birthdate="2018-01-01", guardian_name="Parent",
            guardian_phone="050-1112223")
        _k, _kms = kid, self.svc.enroll(kid["id"], self.pack["id"],
                                        starts_on="2026-01-01")
        hot = self.session(class_type="hot_yoga", room=self.sun)
        with self.assertRaises(ConflictError):
            self.svc.book(hot["id"], kid["id"])
        kids_instructor = self.svc.add_instructor("Kiki", ["kids"])
        kids = self.session(starts_at="2026-02-04T16:00",
                            instructor=kids_instructor,
                            room=self.plain, class_type="kids")
        self.assertTrue(self.svc.book(kids["id"], kid["id"]))
        adult, _ams = self.enrolled()
        with self.assertRaises(ConflictError):
            self.svc.book(kids["id"], adult["id"])
        seniors_instructor = self.svc.add_instructor("Saba",
                                                     ["seniors"])
        seniors = self.session(starts_at="2026-02-05T10:00",
                               instructor=seniors_instructor,
                               room=self.plain, class_type="seniors")
        with self.assertRaises(ConflictError):
            self.svc.book(seniors["id"], adult["id"])
        # Mats count caps mat-based class capacity.
        small = self.svc.add_room("Small", 20, mats=5)
        with self.assertRaises(ConflictError):
            self.svc.create_session(self.maya["id"], small["id"],
                                    "vinyasa", "2026-02-06T18:00",
                                    capacity=10)
        # sell_products type errors are ValidationError, not TypeError.
        with self.assertRaises(ValidationError):
            self.svc.sell_products(42, buyer_name="X")
        with self.assertRaises(ValidationError):
            self.svc.sell_products(["nope"], buyer_name="X")
        # Paused members cannot enroll; already-expired enrollment
        # is recorded expired with no live credits/liability.
        paused = self.member(status="paused")
        with self.assertRaises(ConflictError):
            self.svc.enroll(paused["id"], self.pack["id"])
        member = self.member()
        old = self.svc.enroll(member["id"], self.intro["id"],
                              starts_on="2025-01-01")
        self.assertEqual(old["status"], "expired")
        self.assertEqual(old["credits_remaining"], 0)


if __name__ == "__main__":
    unittest.main()
