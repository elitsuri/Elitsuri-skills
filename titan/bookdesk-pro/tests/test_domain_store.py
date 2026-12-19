"""Tests for bookdesk.errors, bookdesk.domain, and bookdesk.store."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from dataclasses import FrozenInstanceError

from bookdesk import __version__
from bookdesk.domain import (
    Block,
    Booking,
    Customer,
    LedgerEntry,
    Resource,
    Service,
    Slot,
    WaitlistEntry,
    WorkingHours,
    format_minutes,
    overlaps,
    parse_time,
    validate_date,
    validate_minutes,
    weekday_of,
)
from bookdesk.errors import (
    AuthError,
    BookDeskError,
    ConflictError,
    NotFoundError,
    StateError,
    ValidationError,
)
from bookdesk.store import Store

DATE = "2026-12-21"  # a Monday


class ErrorHierarchyTests(unittest.TestCase):
    def test_all_errors_derive_from_base(self):
        for cls in (ValidationError, NotFoundError, ConflictError,
                    StateError, AuthError):
            self.assertTrue(issubclass(cls, BookDeskError))
            self.assertTrue(issubclass(cls, Exception))

    def test_version(self):
        self.assertEqual(__version__, "1.0.0")


class CustomerValidationTests(unittest.TestCase):
    def test_minimal_customer_and_stripping(self):
        c = Customer(id=None, name="  Ada Example  ", email=" ada@example.com ",
                     phone=" +1 (555) 010-2030 ", notes="  prefers mornings ")
        self.assertEqual(c.name, "Ada Example")
        self.assertEqual(c.email, "ada@example.com")
        self.assertEqual(c.phone, "+1 (555) 010-2030")
        self.assertEqual(c.notes, "prefers mornings")
        self.assertEqual(c.created_at, "")

    def test_name_bounds(self):
        self.assertEqual(Customer(1, "x" * 120).name, "x" * 120)
        for bad in ("", "   ", "x" * 121, None, 42, b"Ada"):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                Customer(1, bad)

    def test_name_rejects_control_characters(self):
        for bad in ("Ada\nLovelace", "Ada\t", "\x1b[31mAda", "Ada\x7f", "Ada\x00"):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                Customer(1, bad)

    def test_email_rules(self):
        self.assertEqual(Customer(1, "A", email="").email, "")
        self.assertEqual(Customer(1, "A", email="a@b").email, "a@b")
        for bad in ("no-at-sign", "a@@b.com", "@example.com", "ada@",
                    "a b@example.com", "ada@exam ple.com", "a" * 250 + "@b.co",
                    None, 5):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                Customer(1, "A", email=bad)

    def test_phone_rules(self):
        self.assertEqual(Customer(1, "A", phone="").phone, "")
        self.assertEqual(Customer(1, "A", phone="055-1234567").phone, "055-1234567")
        for bad in ("call-me", "---", "+", "1" * 33, "555.0100", None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                Customer(1, "A", phone=bad)

    def test_notes_bounds_and_newlines(self):
        self.assertEqual(Customer(1, "A", notes="x" * 500).notes, "x" * 500)
        self.assertEqual(Customer(1, "A", notes="line1\nline2").notes,
                         "line1\nline2")
        with self.assertRaises(ValidationError):
            Customer(1, "A", notes="x" * 501)
        with self.assertRaises(ValidationError):
            Customer(1, "A", notes="bad\x1bescape")

    def test_id_rules(self):
        self.assertIsNone(Customer(None, "A").id)
        self.assertEqual(Customer(7, "A").id, 7)
        for bad in (0, -1, True, "7", 1.5, 2**63):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                Customer(bad, "A")

    def test_frozen(self):
        c = Customer(1, "A")
        with self.assertRaises(FrozenInstanceError):
            c.name = "B"  # type: ignore[misc]


class ServiceValidationTests(unittest.TestCase):
    def test_bounds(self):
        s = Service(1, "Cut", 5, 0)
        self.assertEqual((s.buffer_minutes, s.deposit_cents, s.active), (0, 0, True))
        Service(1, "Long", 480, 100_000_000, buffer_minutes=120,
                deposit_cents=100_000_000)
        for kwargs in (
            dict(duration_minutes=4), dict(duration_minutes=481),
            dict(price_cents=-1), dict(price_cents=100_000_001),
            dict(buffer_minutes=-1), dict(buffer_minutes=121),
            dict(deposit_cents=-1),
        ):
            base = dict(duration_minutes=30, price_cents=1000)
            base.update(kwargs)
            with self.assertRaises(ValidationError, msg=str(kwargs)):
                Service(1, "Cut", **base)

    def test_deposit_must_not_exceed_price(self):
        Service(1, "Cut", 30, 1000, deposit_cents=1000)
        with self.assertRaises(ValidationError):
            Service(1, "Cut", 30, 1000, deposit_cents=1001)
        with self.assertRaises(ValidationError):
            Service(1, "Free", 30, 0, deposit_cents=1)

    def test_bool_is_not_int_and_strings_not_coerced(self):
        for kwargs in (
            dict(duration_minutes=True), dict(duration_minutes="30"),
            dict(price_cents=False), dict(price_cents="1000"),
            dict(price_cents=10.5), dict(buffer_minutes=True),
            dict(deposit_cents="0"),
        ):
            base = dict(duration_minutes=30, price_cents=1000)
            base.update(kwargs)
            with self.assertRaises(ValidationError, msg=str(kwargs)):
                Service(1, "Cut", **base)

    def test_active_must_be_bool(self):
        self.assertFalse(Service(1, "Cut", 30, 100, active=False).active)
        for bad in (0, 1, "yes", None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                Service(1, "Cut", 30, 100, active=bad)


class ResourceAndHoursTests(unittest.TestCase):
    def test_resource_kind(self):
        self.assertEqual(Resource(1, "Sam").kind, "staff")
        for kind in ("staff", "room", "equipment"):
            self.assertEqual(Resource(1, "R", kind=kind).kind, kind)
        for bad in ("person", "STAFF", "", None, 3):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                Resource(1, "R", kind=bad)

    def test_working_hours_rules(self):
        wh = WorkingHours(1, 2, 0, 540, 1020)
        self.assertEqual((wh.weekday, wh.start_minute, wh.end_minute), (0, 540, 1020))
        WorkingHours(1, 2, 6, 0, 1440)
        for args in ((1, 2, -1, 540, 1020), (1, 2, 7, 540, 1020),
                     (1, 2, True, 540, 1020), (1, 2, 0, 1020, 1020),
                     (1, 2, 0, 1020, 540), (1, 2, 0, -1, 540),
                     (1, 2, 0, 540, 1441), (1, None, 0, 540, 1020),
                     (1, 0, 0, 540, 1020)):
            with self.assertRaises(ValidationError, msg=str(args)):
                WorkingHours(*args)

    def test_block_rules(self):
        full = Block(1, 2, DATE, 0, 1440, reason="closed")
        self.assertEqual(full.reason, "closed")
        for args in ((1, 2, DATE, 600, 600), (1, 2, DATE, 700, 600),
                     (1, 2, "2026-02-30", 0, 60), (1, 2, DATE, 0, 1441)):
            with self.assertRaises(ValidationError, msg=str(args)):
                Block(*args)
        with self.assertRaises(ValidationError):
            Block(1, 2, DATE, 0, 60, reason="x" * 501)


class BookingValidationTests(unittest.TestCase):
    def make(self, **overrides):
        base = dict(id=1, customer_id=1, service_id=2, resource_id=3,
                    date=DATE, start_minute=540, end_minute=600)
        base.update(overrides)
        return Booking(**base)

    def test_defaults(self):
        b = self.make()
        self.assertEqual((b.status, b.price_cents, b.deposit_cents), ("confirmed", 0, 0))

    def test_statuses(self):
        for status in ("confirmed", "completed", "cancelled", "no_show"):
            self.assertEqual(self.make(status=status).status, status)
        for bad in ("pending", "CONFIRMED", "", None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self.make(status=bad)

    def test_time_and_money_rules(self):
        for overrides in (
            dict(start_minute=600, end_minute=600),
            dict(start_minute=601, end_minute=600),
            dict(start_minute=-1), dict(end_minute=1441),
            dict(start_minute=True), dict(end_minute="600"),
            dict(price_cents=-1), dict(price_cents=1000, deposit_cents=1001),
            dict(customer_id=None), dict(service_id=0), dict(resource_id="3"),
            dict(date="21/12/2026"),
        ):
            with self.assertRaises(ValidationError, msg=str(overrides)):
                self.make(**overrides)

    def test_occupied_end(self):
        b = self.make(end_minute=600)
        self.assertEqual(b.occupied_end(0), 600)
        self.assertEqual(b.occupied_end(15), 615)
        late = self.make(start_minute=1380, end_minute=1430)
        self.assertEqual(late.occupied_end(120), 1440)  # capped at midnight
        for bad in (-1, 121, True, "15", None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                b.occupied_end(bad)


class WaitlistAndLedgerTests(unittest.TestCase):
    def test_waitlist_rules(self):
        w = WaitlistEntry(1, 1, 2, None, DATE, 540, 720)
        self.assertIsNone(w.resource_id)
        self.assertEqual(w.status, "waiting")
        for status in ("waiting", "offered", "booked", "expired", "cancelled"):
            self.assertEqual(
                WaitlistEntry(1, 1, 2, 3, DATE, 540, 720, status=status).status,
                status,
            )
        for args in ((1, 1, 2, None, DATE, 720, 720),
                     (1, 1, 2, None, DATE, 721, 720),
                     (1, 1, 2, 0, DATE, 540, 720),
                     (1, None, 2, None, DATE, 540, 720)):
            with self.assertRaises(ValidationError, msg=str(args)):
                WaitlistEntry(*args)
        with self.assertRaises(ValidationError):
            WaitlistEntry(1, 1, 2, None, DATE, 540, 720, status="done")

    def test_ledger_rules(self):
        entry = LedgerEntry(1, 1, None, "payment", 500)
        self.assertIsNone(entry.booking_id)
        for kind in ("deposit_paid", "deposit_refunded", "no_show_fee",
                     "payment", "refund"):
            self.assertEqual(LedgerEntry(1, 1, 2, kind, 1).kind, kind)
        LedgerEntry(1, 1, 2, "payment", 100_000_000)
        for args in ((1, 1, None, "payment", 0),
                     (1, 1, None, "payment", -5),
                     (1, 1, None, "payment", 100_000_001),
                     (1, 1, None, "payment", True),
                     (1, 1, None, "tip", 100),
                     (1, None, None, "payment", 100),
                     (1, 1, 0, "payment", 100)):
            with self.assertRaises(ValidationError, msg=str(args)):
                LedgerEntry(*args)

    def test_slot_rules(self):
        slot = Slot(3, DATE, 540, 600)
        self.assertEqual((slot.resource_id, slot.start_minute), (3, 540))
        for args in ((None, DATE, 540, 600), (0, DATE, 540, 600),
                     (3, DATE, 600, 600), (3, "not-a-date", 540, 600)):
            with self.assertRaises(ValidationError, msg=str(args)):
                Slot(*args)


class DateTimeHelperTests(unittest.TestCase):
    def test_validate_date_accepts_real_dates(self):
        self.assertEqual(validate_date("2026-12-21"), "2026-12-21")
        self.assertEqual(validate_date("2024-02-29"), "2024-02-29")  # leap day
        self.assertEqual(validate_date("2000-01-01"), "2000-01-01")
        self.assertEqual(validate_date("2100-12-31"), "2100-12-31")

    def test_validate_date_rejects(self):
        for bad in ("2026-02-29", "2026-02-30", "2026-13-01", "2026-00-10",
                    "2026-12-32", "1999-12-31", "2101-01-01", "2026-2-01",
                    "2026/12/01", " 2026-12-01", "2026-12-01 ", "", None,
                    20261201, True):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                validate_date(bad)

    def test_validate_minutes(self):
        self.assertEqual(validate_minutes(0, "start_minute"), 0)
        self.assertEqual(validate_minutes(1440, "end_minute"), 1440)
        for bad in (-1, 1441, True, False, "540", 54.0, None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                validate_minutes(bad, "start_minute")

    def test_format_and_parse_time(self):
        self.assertEqual(format_minutes(0), "00:00")
        self.assertEqual(format_minutes(545), "09:05")
        self.assertEqual(format_minutes(1439), "23:59")
        self.assertEqual(format_minutes(1440), "24:00")
        self.assertEqual(parse_time("00:00"), 0)
        self.assertEqual(parse_time("09:05"), 545)
        self.assertEqual(parse_time("24:00"), 1440)
        for minutes in (0, 1, 59, 60, 720, 1439, 1440):
            self.assertEqual(parse_time(format_minutes(minutes)), minutes)

    def test_parse_time_strict(self):
        for bad in ("9:05", "09:5", "09:60", "24:01", "25:00", " 09:05",
                    "09:05 ", "09-05", "0905", "", None, 905, True):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                parse_time(bad)
        with self.assertRaises(ValidationError):
            format_minutes(1441)
        with self.assertRaises(ValidationError):
            format_minutes(True)

    def test_weekday_of(self):
        self.assertEqual(weekday_of("2026-12-21"), 0)  # Monday
        self.assertEqual(weekday_of("2026-12-19"), 5)  # Saturday
        self.assertEqual(weekday_of("2026-12-20"), 6)  # Sunday
        with self.assertRaises(ValidationError):
            weekday_of("2026-02-30")

    def test_overlaps_half_open(self):
        self.assertTrue(overlaps(540, 600, 570, 630))
        self.assertTrue(overlaps(540, 660, 570, 600))   # nested
        self.assertTrue(overlaps(570, 600, 540, 660))
        self.assertFalse(overlaps(540, 600, 600, 660))  # touching
        self.assertFalse(overlaps(600, 660, 540, 600))  # touching, reversed
        self.assertFalse(overlaps(540, 600, 660, 720))  # disjoint
        self.assertFalse(overlaps(600, 600, 540, 660))  # empty interval
        self.assertFalse(overlaps(540, 660, 600, 600))

    def test_overlaps_rejects_bad_input(self):
        for args in ((600, 540, 0, 60), (0, 60, 600, 540), (True, 60, 0, 60),
                     ("0", 60, 0, 60), (0, 1441, 0, 60), (0, 60, -1, 60)):
            with self.assertRaises(ValidationError, msg=str(args)):
                overlaps(*args)


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def seed_basics(self):
        customer = self.store.add_customer("Ada Example", "ada@example.com")
        service = self.store.add_service("Haircut", 45, 6000,
                                         buffer_minutes=10, deposit_cents=1000)
        resource = self.store.add_resource("Sam Stylist")
        return customer, service, resource


class StoreCustomerServiceResourceTests(StoreTestCase):
    def test_customer_crud_and_ordering(self):
        bob = self.store.add_customer("Bob Example")
        ada = self.store.add_customer("  Ada Example ", "ada@example.com",
                                      "055-1234567", "note")
        self.assertEqual(ada.name, "Ada Example")  # normalized before storage
        self.assertTrue(ada.created_at)
        self.assertEqual(self.store.get_customer(ada.id), ada)
        self.assertEqual([c.id for c in self.store.list_customers()],
                         [ada.id, bob.id])  # by name, then id

    def test_get_missing_and_invalid_ids(self):
        for getter in (self.store.get_customer, self.store.get_service,
                       self.store.get_resource, self.store.get_booking,
                       self.store.get_waitlist):
            with self.assertRaises(NotFoundError):
                getter(999)
            for bad in (0, -1, True, "1", None, 1.5):
                with self.assertRaises(ValidationError, msg=repr(bad)):
                    getter(bad)

    def test_service_crud_and_active_toggle(self):
        service = self.store.add_service("Haircut", 45, 6000, buffer_minutes=10,
                                         deposit_cents=1000)
        self.assertTrue(service.active)
        self.assertEqual(self.store.get_service(service.id), service)
        off = self.store.set_service_active(service.id, False)
        self.assertFalse(off.active)
        self.assertFalse(self.store.list_services()[0].active)
        self.assertTrue(self.store.set_service_active(service.id, True).active)
        with self.assertRaises(NotFoundError):
            self.store.set_service_active(999, True)
        for bad in (0, 1, "yes", None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self.store.set_service_active(service.id, bad)

    def test_resource_crud_and_active_toggle(self):
        room = self.store.add_resource("Room 1", kind="room")
        self.assertEqual(room.kind, "room")
        self.assertEqual([r.id for r in self.store.list_resources()], [room.id])
        self.assertFalse(self.store.set_resource_active(room.id, False).active)
        with self.assertRaises(NotFoundError):
            self.store.set_resource_active(999, False)
        with self.assertRaises(ValidationError):
            self.store.add_resource("Bad", kind="person")

    def test_add_validation_errors(self):
        with self.assertRaises(ValidationError):
            self.store.add_customer("")
        with self.assertRaises(ValidationError):
            self.store.add_customer("A", email="not-an-email")
        with self.assertRaises(ValidationError):
            self.store.add_service("Cut", 4, 1000)
        with self.assertRaises(ValidationError):
            self.store.add_service("Cut", 30, 1000, deposit_cents=1001)

    def test_parameterized_sql_stores_hostile_text_literally(self):
        hostile = "x'); DROP TABLE customers;--"
        customer = self.store.add_customer(hostile)
        self.assertEqual(self.store.get_customer(customer.id).name, hostile)
        self.assertEqual(len(self.store.list_customers()), 1)  # table intact


class StoreHoursAndBlocksTests(StoreTestCase):
    def test_set_working_hours_replaces_same_weekday(self):
        resource = self.store.add_resource("Sam")
        first = self.store.set_working_hours(resource.id, 0, 540, 1020)
        replaced = self.store.set_working_hours(resource.id, 0, 600, 960)
        self.assertEqual(replaced.id, first.id)  # same row, updated in place
        self.assertEqual((replaced.start_minute, replaced.end_minute), (600, 960))
        self.assertEqual(len(self.store.list_working_hours()), 1)
        self.store.set_working_hours(resource.id, 1, 540, 1020)
        self.assertEqual(
            [(h.weekday, h.start_minute)
             for h in self.store.list_working_hours(resource.id)],
            [(0, 600), (1, 540)],
        )

    def test_working_hours_for_and_missing_resource(self):
        resource = self.store.add_resource("Sam")
        self.assertIsNone(self.store.working_hours_for(resource.id, 3))
        self.assertIsNone(self.store.working_hours_for(999, 3))
        self.store.set_working_hours(resource.id, 3, 540, 1020)
        found = self.store.working_hours_for(resource.id, 3)
        self.assertEqual(found.start_minute, 540)
        with self.assertRaises(ValidationError):
            self.store.working_hours_for(resource.id, 7)
        with self.assertRaises(NotFoundError):  # FK: no such resource
            self.store.set_working_hours(999, 0, 540, 1020)

    def test_blocks_crud_filters_and_delete(self):
        sam = self.store.add_resource("Sam")
        room = self.store.add_resource("Room 1", kind="room")
        lunch = self.store.add_block(sam.id, DATE, 780, 840, "lunch")
        self.store.add_block(sam.id, "2026-12-22", 0, 1440, "day off")
        self.store.add_block(room.id, DATE, 600, 660)
        self.assertEqual(len(self.store.list_blocks()), 3)
        self.assertEqual([b.id for b in self.store.list_blocks(resource_id=sam.id)],
                         [lunch.id, lunch.id + 1])
        self.assertEqual(len(self.store.list_blocks(date=DATE)), 2)
        self.assertEqual(
            len(self.store.list_blocks(resource_id=sam.id, date=DATE)), 1)
        self.store.delete_block(lunch.id)
        self.assertEqual(len(self.store.list_blocks()), 2)
        with self.assertRaises(NotFoundError):
            self.store.delete_block(lunch.id)
        with self.assertRaises(ValidationError):
            self.store.list_blocks(date="2026-02-30")
        with self.assertRaises(NotFoundError):  # FK
            self.store.add_block(999, DATE, 0, 60)


class StoreBookingTests(StoreTestCase):
    def test_booking_crud_and_snapshot_fields(self):
        customer, service, resource = self.seed_basics()
        booking = self.store.add_booking(
            customer.id, service.id, resource.id, DATE, 540, 585,
            service.price_cents, service.deposit_cents, notes="first visit",
        )
        self.assertEqual(booking.status, "confirmed")
        self.assertEqual((booking.price_cents, booking.deposit_cents), (6000, 1000))
        self.assertTrue(booking.created_at)
        self.assertEqual(self.store.get_booking(booking.id), booking)

    def test_booking_foreign_keys_enforced(self):
        customer, service, resource = self.seed_basics()
        for args in ((999, service.id, resource.id),
                     (customer.id, 999, resource.id),
                     (customer.id, service.id, 999)):
            with self.assertRaises(NotFoundError, msg=str(args)):
                self.store.add_booking(*args, DATE, 540, 585, 6000, 1000)

    def test_list_bookings_filters_and_ordering(self):
        customer, service, resource = self.seed_basics()
        other = self.store.add_customer("Bob Example")
        room = self.store.add_resource("Room 1", kind="room")
        b1 = self.store.add_booking(customer.id, service.id, resource.id,
                                    "2026-12-22", 600, 645, 6000, 1000)
        b2 = self.store.add_booking(customer.id, service.id, resource.id,
                                    DATE, 660, 705, 6000, 1000)
        b3 = self.store.add_booking(other.id, service.id, room.id,
                                    DATE, 540, 585, 6000, 1000)
        self.store.set_booking_status(b3.id, "cancelled")
        self.assertEqual([b.id for b in self.store.list_bookings()],
                         [b3.id, b2.id, b1.id])  # date, start, id
        self.assertEqual([b.id for b in self.store.list_bookings(date=DATE)],
                         [b3.id, b2.id])
        self.assertEqual(
            [b.id for b in self.store.list_bookings(
                start_date=DATE, end_date="2026-12-22")],
            [b3.id, b2.id, b1.id],
        )
        self.assertEqual(
            [b.id for b in self.store.list_bookings(start_date="2026-12-22")],
            [b1.id],
        )
        self.assertEqual(
            [b.id for b in self.store.list_bookings(end_date=DATE)],
            [b3.id, b2.id],
        )
        self.assertEqual(
            [b.id for b in self.store.list_bookings(resource_id=room.id)], [b3.id])
        self.assertEqual(
            [b.id for b in self.store.list_bookings(customer_id=other.id)], [b3.id])
        self.assertEqual(
            [b.id for b in self.store.list_bookings(status="cancelled")], [b3.id])
        self.assertEqual(
            [b.id for b in self.store.list_bookings(
                date=DATE, status="confirmed")],
            [b2.id],
        )

    def test_list_bookings_rejects_bad_filters(self):
        with self.assertRaises(ValidationError):
            self.store.list_bookings(status="pending")
        with self.assertRaises(ValidationError):
            self.store.list_bookings(date="21-12-2026")
        with self.assertRaises(ValidationError):
            self.store.list_bookings(start_date="2026-12-22", end_date=DATE)
        with self.assertRaises(ValidationError):
            self.store.list_bookings(resource_id=True)

    def test_set_booking_status(self):
        customer, service, resource = self.seed_basics()
        booking = self.store.add_booking(customer.id, service.id, resource.id,
                                         DATE, 540, 585, 6000, 1000)
        done = self.store.set_booking_status(booking.id, "completed")
        self.assertEqual(done.status, "completed")
        with self.assertRaises(ValidationError):
            self.store.set_booking_status(booking.id, "pending")
        with self.assertRaises(NotFoundError):
            self.store.set_booking_status(999, "completed")

    def test_update_booking_time(self):
        customer, service, resource = self.seed_basics()
        room = self.store.add_resource("Room 1", kind="room")
        booking = self.store.add_booking(customer.id, service.id, resource.id,
                                         DATE, 540, 585, 6000, 1000)
        moved = self.store.update_booking_time(
            booking.id, room.id, "2026-12-23", 600, 645)
        self.assertEqual(
            (moved.resource_id, moved.date, moved.start_minute, moved.end_minute),
            (room.id, "2026-12-23", 600, 645),
        )
        self.assertEqual(moved.status, "confirmed")  # untouched fields kept
        with self.assertRaises(NotFoundError):  # FK: no such resource
            self.store.update_booking_time(booking.id, 999, DATE, 540, 585)
        with self.assertRaises(NotFoundError):
            self.store.update_booking_time(999, room.id, DATE, 540, 585)
        with self.assertRaises(ValidationError):
            self.store.update_booking_time(booking.id, room.id, DATE, 585, 585)
        # Failed updates leave the booking unchanged.
        self.assertEqual(self.store.get_booking(booking.id).date, "2026-12-23")


class StoreWaitlistLedgerCountsTests(StoreTestCase):
    def test_waitlist_crud_filters_and_status(self):
        customer, service, resource = self.seed_basics()
        any_res = self.store.add_waitlist(customer.id, service.id, None,
                                          DATE, 540, 720)
        specific = self.store.add_waitlist(customer.id, service.id, resource.id,
                                           DATE, 600, 780)
        self.store.add_waitlist(customer.id, service.id, None,
                                "2026-12-22", 540, 720)
        self.assertEqual(any_res.status, "waiting")
        self.assertIsNone(any_res.resource_id)
        self.assertTrue(any_res.created_at)
        self.assertEqual(self.store.get_waitlist(specific.id), specific)
        self.assertEqual(
            [w.id for w in self.store.list_waitlist(date=DATE)],
            [any_res.id, specific.id],  # creation order
        )
        booked = self.store.set_waitlist_status(any_res.id, "booked")
        self.assertEqual(booked.status, "booked")
        self.assertEqual(
            [w.id for w in self.store.list_waitlist(status="waiting")],
            [specific.id, specific.id + 1],
        )
        with self.assertRaises(ValidationError):
            self.store.set_waitlist_status(any_res.id, "done")
        with self.assertRaises(ValidationError):
            self.store.list_waitlist(status="done")
        with self.assertRaises(NotFoundError):  # FK: no such service
            self.store.add_waitlist(customer.id, 999, None, DATE, 540, 720)

    def test_ledger_crud_filters_and_foreign_keys(self):
        customer, service, resource = self.seed_basics()
        booking = self.store.add_booking(customer.id, service.id, resource.id,
                                         DATE, 540, 585, 6000, 1000)
        deposit = self.store.add_ledger(customer.id, booking.id,
                                        "deposit_paid", 1000)
        payment = self.store.add_ledger(customer.id, None, "payment", 5000,
                                        note="card")
        self.assertTrue(deposit.created_at)
        self.assertEqual([e.id for e in self.store.list_ledger()],
                         [deposit.id, payment.id])
        self.assertEqual(
            [e.id for e in self.store.list_ledger(booking_id=booking.id)],
            [deposit.id],
        )
        self.assertEqual(
            len(self.store.list_ledger(customer_id=customer.id)), 2)
        self.assertEqual(self.store.list_ledger(customer_id=999), [])
        with self.assertRaises(NotFoundError):  # FK: no such customer
            self.store.add_ledger(999, None, "payment", 100)
        with self.assertRaises(NotFoundError):  # FK: no such booking
            self.store.add_ledger(customer.id, 999, "payment", 100)
        with self.assertRaises(ValidationError):
            self.store.add_ledger(customer.id, None, "payment", 0)

    def test_counts(self):
        self.assertEqual(
            self.store.counts(),
            {"customers": 0, "services": 0, "resources": 0,
             "bookings": 0, "waitlist_waiting": 0},
        )
        customer, service, resource = self.seed_basics()
        self.store.add_booking(customer.id, service.id, resource.id,
                               DATE, 540, 585, 6000, 1000)
        waiting = self.store.add_waitlist(customer.id, service.id, None,
                                          DATE, 540, 720)
        self.store.add_waitlist(customer.id, service.id, None, DATE, 600, 780)
        self.store.set_waitlist_status(waiting.id, "cancelled")
        self.assertEqual(
            self.store.counts(),
            {"customers": 1, "services": 1, "resources": 1,
             "bookings": 1, "waitlist_waiting": 1},
        )


class StoreTransactionTests(StoreTestCase):
    def test_transaction_commits(self):
        with self.store.transaction():
            self.store.add_customer("Ada Example")
            self.store.add_customer("Bob Example")
        self.assertEqual(len(self.store.list_customers()), 2)

    def test_transaction_rolls_back_on_exception(self):
        self.store.add_customer("Kept Example")
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.store.add_customer("Rolled Back")
                raise RuntimeError("boom")
        self.assertEqual([c.name for c in self.store.list_customers()],
                         ["Kept Example"])
        # The store is not wedged: a later transaction still works.
        with self.store.transaction():
            self.store.add_customer("After Example")
        self.assertEqual(len(self.store.list_customers()), 2)

    def test_nested_inner_rollback_outer_commits(self):
        with self.store.transaction():
            self.store.add_customer("Outer Example")
            with self.assertRaises(RuntimeError):
                with self.store.transaction():
                    self.store.add_customer("Inner Example")
                    raise RuntimeError("inner boom")
            self.store.add_customer("Outer Two")
        self.assertEqual(
            sorted(c.name for c in self.store.list_customers()),
            ["Outer Example", "Outer Two"],
        )

    def test_nested_inner_commit_outer_rollback(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                with self.store.transaction():
                    self.store.add_customer("Inner Example")
                raise RuntimeError("outer boom")
        self.assertEqual(self.store.list_customers(), [])

    def test_validation_error_inside_transaction_rolls_back(self):
        customer, service, resource = self.seed_basics()
        with self.assertRaises(NotFoundError):
            with self.store.transaction():
                self.store.add_booking(customer.id, service.id, resource.id,
                                       DATE, 540, 585, 6000, 1000)
                self.store.add_ledger(999, None, "payment", 100)  # FK fails
        self.assertEqual(self.store.list_bookings(), [])


class StoreSchemaAndLifecycleTests(StoreTestCase):
    def test_check_constraints_mirror_domain_rules(self):
        # Bypass the domain layer to prove the schema itself refuses
        # invalid rows (defense in depth).
        raw = self.store._conn
        bad_statements = [
            ("INSERT INTO services (name, duration_minutes, price_cents) "
             "VALUES ('Cut', 4, 1000)", ()),
            ("INSERT INTO services (name, duration_minutes, price_cents, "
             "deposit_cents) VALUES ('Cut', 30, 1000, 1001)", ()),
            ("INSERT INTO resources (name, kind) VALUES ('R', 'person')", ()),
            ("INSERT INTO customers (name) VALUES ('')", ()),
            ("INSERT INTO ledger (customer_id, kind, amount_cents) "
             "VALUES (1, 'payment', 0)", ()),
        ]
        for sql, params in bad_statements:
            with self.assertRaises(sqlite3.IntegrityError, msg=sql):
                raw.execute(sql, params)

    def test_foreign_keys_pragma_on(self):
        row = self.store._conn.execute("PRAGMA foreign_keys").fetchone()
        self.assertEqual(row[0], 1)

    def test_close_is_idempotent_and_blocks_use(self):
        store = Store(":memory:")
        store.add_customer("Ada Example")
        store.close()
        store.close()  # second close is a no-op
        with self.assertRaises(StateError):
            store.list_customers()
        with self.assertRaises(StateError):
            with store.transaction():
                pass

    def test_context_manager_protocol(self):
        with Store(":memory:") as store:
            store.add_customer("Ada Example")
            self.assertEqual(len(store.list_customers()), 1)
        with self.assertRaises(StateError):
            store.list_customers()

    def test_file_database_persists_and_uses_wal(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bookdesk.db")
            with Store(path) as store:
                store.add_customer("Ada Example")
                mode = store._conn.execute("PRAGMA journal_mode").fetchone()[0]
                self.assertEqual(mode.lower(), "wal")
            with Store(path) as reopened:
                self.assertEqual(
                    [c.name for c in reopened.list_customers()], ["Ada Example"])
            # Reopening does not wipe or duplicate schema/data.
            with Store(path) as again:
                self.assertEqual(len(again.list_customers()), 1)

    def test_bad_path_rejected(self):
        for bad in ("", None, 42):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                Store(bad)
        with tempfile.TemporaryDirectory() as tmp:
            missing_dir = os.path.join(tmp, "nope", "bookdesk.db")
            with self.assertRaises(ValidationError):
                Store(missing_dir)


if __name__ == "__main__":
    unittest.main()
