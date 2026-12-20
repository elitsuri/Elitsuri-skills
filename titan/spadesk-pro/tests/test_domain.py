"""Pure domain rules: money, dates, availability, contraindications."""
from datetime import datetime

from helpers import SpaTestCase  # noqa: F401  (sets sys.path)
import unittest

from spadesk import domain as d
from spadesk.errors import ValidationError


class MoneyTests(unittest.TestCase):
    def test_format_cents(self):
        self.assertEqual(d.format_cents(123456), "1,234.56")
    def test_format_cents_zero(self):
        self.assertEqual(d.format_cents(0), "0.00")
    def test_format_cents_negative(self):
        self.assertEqual(d.format_cents(-505), "-5.05")
    def test_format_cents_currency(self):
        self.assertEqual(d.format_cents(100, "ILS"), "1.00 ILS")
    def test_format_cents_rejects_float(self):
        with self.assertRaises(ValidationError):
            d.format_cents(1.5)
    def test_format_cents_rejects_bool(self):
        with self.assertRaises(ValidationError):
            d.format_cents(True)
    def test_tax_exact(self):
        self.assertEqual(d.tax_cents(10000, 1700), 1700)
    def test_tax_round_half_up(self):
        self.assertEqual(d.tax_cents(1050, 1700), 179)  # 178.5 -> 179
    def test_tax_round_down_below_half(self):
        self.assertEqual(d.tax_cents(1049, 1700), 178)
    def test_tax_zero_rate(self):
        self.assertEqual(d.tax_cents(99999, 0), 0)
    def test_tax_rejects_negative(self):
        with self.assertRaises(ValidationError):
            d.tax_cents(-1, 1700)
    def test_tax_rejects_rate_over_100_percent(self):
        with self.assertRaises(ValidationError):
            d.tax_cents(100, 10001)
    def test_share_round_half_up(self):
        self.assertEqual(d.share_cents(28000, 1000), 2800)
        self.assertEqual(d.share_cents(1050, 1000), 105)
    def test_round_half_up_negative(self):
        self.assertEqual(d.round_half_up_div(-5, 2), -3)


class ValidationTests(unittest.TestCase):
    def test_require_int_rejects_bool(self):
        with self.assertRaises(ValidationError):
            d.require_int(True, "x")
    def test_require_int_rejects_float(self):
        with self.assertRaises(ValidationError):
            d.require_int(2.0, "x")
    def test_require_int_minimum(self):
        with self.assertRaises(ValidationError):
            d.require_int(0, "x", minimum=1)
    def test_require_text_strips(self):
        self.assertEqual(d.require_text("  hi ", "x"), "hi")
    def test_require_text_required(self):
        with self.assertRaises(ValidationError):
            d.require_text("   ", "x")
    def test_email_valid(self):
        self.assertEqual(d.require_email("a@b.co"), "a@b.co")
    def test_email_invalid(self):
        with self.assertRaises(ValidationError):
            d.require_email("not-an-email")
    def test_email_optional_empty(self):
        self.assertEqual(d.require_email(""), "")
    def test_choice_invalid(self):
        with self.assertRaises(ValidationError):
            d.require_choice("x", ("a", "b"), "f")
    def test_bool_accepts_int(self):
        self.assertTrue(d.require_bool(1, "f"))
    def test_bool_rejects_text(self):
        with self.assertRaises(ValidationError):
            d.require_bool("yes", "f")
    def test_parse_date(self):
        self.assertEqual(str(d.parse_date("2026-02-03")), "2026-02-03")
    def test_parse_date_impossible(self):
        with self.assertRaises(ValidationError):
            d.parse_date("2026-02-30")
    def test_parse_date_wrong_format(self):
        with self.assertRaises(ValidationError):
            d.parse_date("03/02/2026")
    def test_parse_date_optional_empty(self):
        self.assertIsNone(d.parse_date("", required=False))
    def test_parse_datetime_minutes(self):
        self.assertEqual(d.parse_datetime("2026-02-03T10:30"),
                         datetime(2026, 2, 3, 10, 30))
    def test_parse_datetime_space_separator(self):
        self.assertEqual(d.parse_datetime("2026-02-03 10:30:00"),
                         datetime(2026, 2, 3, 10, 30))
    def test_parse_datetime_rejects_date_only(self):
        with self.assertRaises(ValidationError):
            d.parse_datetime("2026-02-03")
    def test_parse_datetime_rejects_aware(self):
        from datetime import timezone
        with self.assertRaises(ValidationError):
            d.parse_datetime(datetime(2026, 2, 3, tzinfo=timezone.utc))
    def test_time_of_day(self):
        self.assertEqual(d.parse_time_of_day("09:30"), 570)
    def test_time_of_day_2400(self):
        self.assertEqual(d.parse_time_of_day("24:00"), 1440)
    def test_time_of_day_invalid(self):
        with self.assertRaises(ValidationError):
            d.parse_time_of_day("25:00")
    def test_health_flags_dedupe(self):
        self.assertEqual(
            d.validate_health_flags(["asthma", "asthma"]), ["asthma"])
    def test_health_flags_unknown(self):
        with self.assertRaises(ValidationError):
            d.validate_health_flags(["unknown_flag"])
    def test_specialties_unknown(self):
        with self.assertRaises(ValidationError):
            d.validate_specialties(["juggling"])
    def test_tokens_normalized(self):
        self.assertEqual(d.validate_tokens(["Tree Nuts", "lavender"], "allergies"),
                         ["tree_nuts", "lavender"])
    def test_tokens_from_string(self):
        self.assertEqual(d.validate_tokens("lavender, nuts", "allergies"),
                         ["lavender", "nuts"])
    def test_tokens_reject_symbols(self):
        with self.assertRaises(ValidationError):
            d.validate_tokens(["<script>"], "allergies")


class AvailabilityTests(unittest.TestCase):
    def test_normalize_weekday_names(self):
        out = d.validate_availability({"Monday": [["09:00", "17:00"]]})
        self.assertEqual(out, {"monday": [["09:00", "17:00"]]})
    def test_normalize_int_weekday(self):
        out = d.validate_availability({0: [["09:00", "17:00"]]})
        self.assertIn("monday", out)
    def test_reject_overlapping_windows(self):
        with self.assertRaises(ValidationError):
            d.validate_availability(
                {"monday": [["09:00", "12:00"], ["11:00", "13:00"]]})
    def test_reject_end_before_start(self):
        with self.assertRaises(ValidationError):
            d.validate_availability({"monday": [["12:00", "09:00"]]})
    def test_reject_unknown_weekday(self):
        with self.assertRaises(ValidationError):
            d.validate_availability({"funday": [["09:00", "12:00"]]})
    def test_covers_inside(self):
        avail = {"monday": [["08:00", "20:00"]]}
        self.assertTrue(d.availability_covers(
            avail, datetime(2026, 2, 2, 10), datetime(2026, 2, 2, 11)))
    def test_covers_exact_edges(self):
        avail = {"monday": [["08:00", "20:00"]]}
        self.assertTrue(d.availability_covers(
            avail, datetime(2026, 2, 2, 8), datetime(2026, 2, 2, 20)))
    def test_not_covers_before(self):
        avail = {"monday": [["08:00", "20:00"]]}
        self.assertFalse(d.availability_covers(
            avail, datetime(2026, 2, 2, 7), datetime(2026, 2, 2, 9)))
    def test_not_covers_wrong_day(self):
        avail = {"monday": [["08:00", "20:00"]]}
        self.assertFalse(d.availability_covers(
            avail, datetime(2026, 2, 3, 10), datetime(2026, 2, 3, 11)))
    def test_split_shift_gap(self):
        avail = {"monday": [["08:00", "12:00"], ["14:00", "20:00"]]}
        self.assertFalse(d.availability_covers(
            avail, datetime(2026, 2, 2, 11), datetime(2026, 2, 2, 15)))
    def test_empty_availability_never_covers(self):
        self.assertFalse(d.availability_covers(
            {}, datetime(2026, 2, 2, 10), datetime(2026, 2, 2, 11)))


class ContraindicationTests(unittest.TestCase):
    def service(self, **kw):
        base = {"contraindicated_flags": [], "is_heat": False,
                "is_deep_pressure": False}
        base.update(kw)
        return base
    def test_explicit_flag_blocks(self):
        self.assertEqual(d.contraindications(
            ["asthma"], False,
            self.service(contraindicated_flags=["asthma"])), ["asthma"])
    def test_heat_implicit_hypertension(self):
        self.assertEqual(d.contraindications(
            ["hypertension"], False, self.service(is_heat=True)),
            ["hypertension"])
    def test_heat_implicit_pregnancy(self):
        self.assertEqual(d.contraindications(
            [], True, self.service(is_heat=True)), ["pregnancy"])
    def test_deep_implicit_osteoporosis(self):
        self.assertEqual(d.contraindications(
            ["osteoporosis"], False,
            self.service(is_deep_pressure=True)), ["osteoporosis"])
    def test_no_match_no_block(self):
        self.assertEqual(d.contraindications(
            ["asthma"], False, self.service(is_heat=True)), [])
    def test_pregnancy_flag_in_list(self):
        self.assertEqual(d.contraindications(
            ["pregnancy"], False, self.service(is_heat=True)),
            ["pregnancy"])


class CancellationOutcomeTests(unittest.TestCase):
    START = datetime(2026, 2, 4, 10, 0)
    def test_free_well_before(self):
        self.assertEqual(d.cancellation_outcome(
            self.START, datetime(2026, 2, 2, 9), 24, "client"), "free")
    def test_free_exact_boundary(self):
        self.assertEqual(d.cancellation_outcome(
            self.START, datetime(2026, 2, 3, 10), 24, "client"), "free")
    def test_late_one_minute_past_boundary(self):
        self.assertEqual(d.cancellation_outcome(
            self.START, datetime(2026, 2, 3, 10, 1), 24, "client"),
            "late")
    def test_spa_always_spa(self):
        self.assertEqual(d.cancellation_outcome(
            self.START, datetime(2026, 2, 4, 9, 59), 24, "spa"), "spa")
    def test_excused_always_excused(self):
        self.assertEqual(d.cancellation_outcome(
            self.START, datetime(2026, 2, 4, 9, 59), 24, "excused"),
            "excused")
    def test_bad_reason(self):
        with self.assertRaises(ValidationError):
            d.cancellation_outcome(self.START, self.START, 24, "oops")


if __name__ == "__main__":
    unittest.main()
