"""Pure domain rule tests."""
import unittest
from datetime import date, datetime, timezone

from helpers import DojoTestCase  # noqa: F401  (sets sys.path)
from dojodesk.domain import (
    RANKS, age_on, cancellation_outcome, format_cents,
    grading_eligible, is_available, next_rank, overlaps, parse_date,
    parse_datetime, parse_time, rank_at_least, rank_index,
    require_int, require_money, surface_ok, tax_cents,
    validate_availability, validate_email)
from dojodesk.errors import ValidationError


class TestRanks(unittest.TestCase):
    def test_ladder_starts_white(self):
        self.assertEqual(RANKS[0], "white")

    def test_ladder_ends_black_5dan(self):
        self.assertEqual(RANKS[-1], "black-5dan")

    def test_ladder_has_12_ranks(self):
        self.assertEqual(len(RANKS), 12)

    def test_rank_index_order(self):
        self.assertLess(rank_index("white"), rank_index("yellow"))
        self.assertLess(rank_index("brown"), rank_index("black-1dan"))

    def test_rank_index_unknown(self):
        with self.assertRaises(ValidationError):
            rank_index("pink")

    def test_next_rank_white(self):
        self.assertEqual(next_rank("white"), "yellow")

    def test_next_rank_brown_is_black(self):
        self.assertEqual(next_rank("brown"), "black-1dan")

    def test_next_rank_top_is_none(self):
        self.assertIsNone(next_rank("black-5dan"))

    def test_rank_at_least_true(self):
        self.assertTrue(rank_at_least("blue", "green"))

    def test_rank_at_least_equal(self):
        self.assertTrue(rank_at_least("green", "green"))

    def test_rank_at_least_false(self):
        self.assertFalse(rank_at_least("yellow", "green"))

    def test_rank_at_least_empty_minimum(self):
        self.assertTrue(rank_at_least("white", ""))


class TestValidation(unittest.TestCase):
    def test_require_int_ok(self):
        self.assertEqual(require_int(5, "x"), 5)

    def test_require_int_rejects_bool(self):
        with self.assertRaises(ValidationError):
            require_int(True, "x")

    def test_require_int_rejects_float(self):
        with self.assertRaises(ValidationError):
            require_int(1.5, "x")

    def test_require_int_rejects_str(self):
        with self.assertRaises(ValidationError):
            require_int("5", "x")

    def test_require_int_minimum(self):
        with self.assertRaises(ValidationError):
            require_int(-1, "x", minimum=0)

    def test_require_int_maximum(self):
        with self.assertRaises(ValidationError):
            require_int(11, "x", maximum=10)

    def test_money_rejects_negative(self):
        with self.assertRaises(ValidationError):
            require_money(-100)

    def test_money_rejects_float(self):
        with self.assertRaises(ValidationError):
            require_money(10.5)

    def test_money_zero_allowed_by_default(self):
        self.assertEqual(require_money(0), 0)

    def test_money_zero_disallowed(self):
        with self.assertRaises(ValidationError):
            require_money(0, allow_zero=False)

    def test_email_ok(self):
        self.assertEqual(validate_email("a@b.com"), "a@b.com")

    def test_email_empty_ok(self):
        self.assertEqual(validate_email(""), "")

    def test_email_bad(self):
        with self.assertRaises(ValidationError):
            validate_email("not-an-email")

    def test_email_no_dot(self):
        with self.assertRaises(ValidationError):
            validate_email("a@localhost")


class TestDates(unittest.TestCase):
    def test_parse_date_iso(self):
        self.assertEqual(parse_date("2026-02-03"), date(2026, 2, 3))

    def test_parse_date_object(self):
        self.assertEqual(parse_date(date(2026, 1, 1)), date(2026, 1, 1))

    def test_parse_date_bad(self):
        with self.assertRaises(ValidationError):
            parse_date("03/02/2026")

    def test_parse_date_datetime_rejected(self):
        with self.assertRaises(ValidationError):
            parse_date(datetime(2026, 2, 3, 10, 0))

    def test_parse_datetime_naive(self):
        self.assertEqual(parse_datetime("2026-02-03T18:00:00"),
                         datetime(2026, 2, 3, 18, 0))

    def test_parse_datetime_aware_converted_to_utc(self):
        dt = parse_datetime("2026-02-03T20:00:00+02:00")
        self.assertEqual(dt, datetime(2026, 2, 3, 18, 0))
        self.assertIsNone(dt.tzinfo)

    def test_parse_datetime_z_suffix(self):
        self.assertEqual(parse_datetime("2026-02-03T18:00:00Z"),
                         datetime(2026, 2, 3, 18, 0))

    def test_parse_datetime_aware_object(self):
        dt = parse_datetime(datetime(2026, 2, 3, 18, 0,
                                     tzinfo=timezone.utc))
        self.assertIsNone(dt.tzinfo)

    def test_parse_datetime_bad(self):
        with self.assertRaises(ValidationError):
            parse_datetime("tomorrow")

    def test_parse_time_ok(self):
        self.assertEqual(parse_time("18:30").hour, 18)

    def test_parse_time_bad_hour(self):
        with self.assertRaises(ValidationError):
            parse_time("24:00")

    def test_parse_time_bad_format(self):
        with self.assertRaises(ValidationError):
            parse_time("6pm")

    def test_age_on_birthday(self):
        self.assertEqual(age_on("2000-02-03", "2026-02-03"), 26)

    def test_age_on_day_before_birthday(self):
        self.assertEqual(age_on("2000-02-03", "2026-02-02"), 25)

    def test_age_on_before_birth(self):
        with self.assertRaises(ValidationError):
            age_on("2026-01-01", "2025-01-01")


class TestMoneyMath(unittest.TestCase):
    def test_tax_zero_bps(self):
        self.assertEqual(tax_cents(10000, 0), 0)

    def test_tax_17_percent(self):
        self.assertEqual(tax_cents(10000, 1700), 1700)

    def test_tax_half_up(self):
        # 1 cent at 50% = 0.5 -> rounds up to 1.
        self.assertEqual(tax_cents(1, 5000), 1)

    def test_tax_rounds_down_below_half(self):
        self.assertEqual(tax_cents(100, 149), 1)

    def test_tax_rejects_negative_subtotal(self):
        with self.assertRaises(ValidationError):
            tax_cents(-5, 1700)

    def test_tax_rejects_bps_over_100(self):
        with self.assertRaises(ValidationError):
            tax_cents(100, 10001)

    def test_format_cents(self):
        self.assertEqual(format_cents(12345), "USD 123.45")

    def test_format_cents_zero(self):
        self.assertEqual(format_cents(0), "USD 0.00")

    def test_format_cents_negative(self):
        self.assertEqual(format_cents(-500), "-USD 5.00")

    def test_format_cents_currency(self):
        self.assertEqual(format_cents(100, "EUR"), "EUR 1.00")


class TestCancellation(unittest.TestCase):
    def test_on_time_refunds(self):
        out = cancellation_outcome(48, 24)
        self.assertEqual(out["timing"], "on_time")
        self.assertTrue(out["refund_credits"])

    def test_exactly_at_window_is_on_time(self):
        self.assertEqual(cancellation_outcome(24, 24)["timing"],
                         "on_time")

    def test_late_forfeits(self):
        out = cancellation_outcome(2, 24)
        self.assertEqual(out["timing"], "late")
        self.assertFalse(out["refund_credits"])

    def test_late_no_forfeit_policy(self):
        out = cancellation_outcome(2, 24, forfeit_late=False)
        self.assertTrue(out["refund_credits"])

    def test_after_start(self):
        out = cancellation_outcome(-1, 24)
        self.assertEqual(out["timing"], "after_start")
        self.assertFalse(out["refund_credits"])


class TestSurfaces(unittest.TestCase):
    def test_throws_on_tatami(self):
        self.assertTrue(surface_ok("tatami", is_throws=True))

    def test_throws_on_wood_unsafe(self):
        self.assertFalse(surface_ok("wood", is_throws=True))

    def test_throws_on_padded_unsafe(self):
        self.assertFalse(surface_ok("padded", is_throws=True))

    def test_grappling_on_padded(self):
        self.assertTrue(surface_ok("padded", is_grappling=True))

    def test_grappling_on_wood_unsafe(self):
        self.assertFalse(surface_ok("wood", is_grappling=True))

    def test_sparring_on_ring(self):
        self.assertTrue(surface_ok("ring", is_sparring=True))

    def test_sparring_on_wood_unsafe(self):
        self.assertFalse(surface_ok("wood", is_sparring=True))

    def test_sparring_on_concrete_unsafe(self):
        self.assertFalse(surface_ok("concrete", is_sparring=True))

    def test_weapons_on_wood(self):
        self.assertTrue(surface_ok("wood", is_weapons=True))

    def test_weapons_on_ring_unsafe(self):
        self.assertFalse(surface_ok("ring", is_weapons=True))

    def test_plain_class_any_surface(self):
        self.assertTrue(surface_ok("concrete"))

    def test_unknown_surface(self):
        with self.assertRaises(ValidationError):
            surface_ok("ice")


class TestGradingEligibility(unittest.TestCase):
    def test_eligible(self):
        ok, reasons = grading_eligible(25, 120, 20, 90)
        self.assertTrue(ok)
        self.assertEqual(reasons, [])

    def test_not_enough_classes(self):
        ok, reasons = grading_eligible(10, 120, 20, 90)
        self.assertFalse(ok)
        self.assertEqual(len(reasons), 1)

    def test_not_enough_days(self):
        ok, _ = grading_eligible(25, 30, 20, 90)
        self.assertFalse(ok)

    def test_both_short(self):
        ok, reasons = grading_eligible(0, 0, 20, 90)
        self.assertFalse(ok)
        self.assertEqual(len(reasons), 2)

    def test_exact_thresholds(self):
        self.assertTrue(grading_eligible(20, 90, 20, 90)[0])


class TestAvailability(unittest.TestCase):
    def test_validate_normalizes(self):
        out = validate_availability({"monday": [["18:00", "20:00"]]})
        self.assertEqual(out, {"monday": [["18:00", "20:00"]]})

    def test_validate_none_empty(self):
        self.assertEqual(validate_availability(None), {})

    def test_validate_bad_day(self):
        with self.assertRaises(ValidationError):
            validate_availability({"funday": [["08:00", "09:00"]]})

    def test_validate_end_before_start(self):
        with self.assertRaises(ValidationError):
            validate_availability({"monday": [["20:00", "18:00"]]})

    def test_is_available_inside(self):
        avail = {"tuesday": [["08:00", "21:00"]]}
        self.assertTrue(is_available(avail, datetime(2026, 2, 3, 18),
                                     datetime(2026, 2, 3, 19)))

    def test_is_available_outside(self):
        avail = {"tuesday": [["08:00", "12:00"]]}
        self.assertFalse(is_available(avail, datetime(2026, 2, 3, 18),
                                      datetime(2026, 2, 3, 19)))

    def test_is_available_empty_means_unrestricted(self):
        self.assertTrue(is_available({}, datetime(2026, 2, 3, 3),
                                     datetime(2026, 2, 3, 4)))

    def test_overlaps_true(self):
        self.assertTrue(overlaps(datetime(2026, 2, 3, 18),
                                 datetime(2026, 2, 3, 19),
                                 datetime(2026, 2, 3, 18, 30),
                                 datetime(2026, 2, 3, 19, 30)))

    def test_overlaps_adjacent_false(self):
        self.assertFalse(overlaps(datetime(2026, 2, 3, 18),
                                  datetime(2026, 2, 3, 19),
                                  datetime(2026, 2, 3, 19),
                                  datetime(2026, 2, 3, 20)))


if __name__ == "__main__":
    unittest.main()
