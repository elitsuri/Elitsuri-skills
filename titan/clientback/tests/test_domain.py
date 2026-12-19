import unittest
from datetime import date, timedelta

from clientback import domain
from clientback.domain import Client, MessageLog, Visit
from clientback.errors import ValidationError

TODAY = date(2026, 12, 19)


def visits(*days_ago, client_id=1, treatment="טיפול", cents=10000):
    return [Visit(i + 1, client_id, TODAY - timedelta(days=d), treatment, cents)
            for i, d in enumerate(days_ago)]


class TestValidation(unittest.TestCase):
    def test_name_stripped(self):
        self.assertEqual(domain.validate_name("  דנה  "), "דנה")

    def test_name_empty_rejected(self):
        with self.assertRaises(ValidationError):
            domain.validate_name("   ")

    def test_name_too_long_rejected(self):
        with self.assertRaises(ValidationError):
            domain.validate_name("x" * 101)

    def test_name_control_chars_rejected(self):
        with self.assertRaises(ValidationError):
            domain.validate_name("דנה\x01")

    def test_phone_empty_allowed(self):
        self.assertEqual(domain.validate_phone(""), "")

    def test_phone_local_ok(self):
        self.assertEqual(domain.validate_phone("050-1234567"), "050-1234567")

    def test_phone_international_ok(self):
        self.assertEqual(domain.validate_phone("+972 50 123 4567"), "+972 50 123 4567")

    def test_phone_letters_rejected(self):
        with self.assertRaises(ValidationError):
            domain.validate_phone("call-me")

    def test_phone_too_short_rejected(self):
        with self.assertRaises(ValidationError):
            domain.validate_phone("12345")

    def test_phone_too_many_digits_rejected(self):
        with self.assertRaises(ValidationError):
            domain.validate_phone("1" * 16)

    def test_treatment_empty_rejected(self):
        with self.assertRaises(ValidationError):
            domain.validate_treatment("")

    def test_treatment_ok(self):
        self.assertEqual(domain.validate_treatment(" לק ג'ל "), "לק ג'ל")

    def test_parse_date_ok(self):
        self.assertEqual(domain.parse_date("2026-01-02"), date(2026, 1, 2))

    def test_parse_date_bad_rejected(self):
        with self.assertRaises(ValidationError):
            domain.parse_date("02/01/2026")

    def test_birthday_future_rejected(self):
        with self.assertRaises(ValidationError):
            domain.validate_birthday(TODAY + timedelta(days=1), TODAY)

    def test_birthday_none_allowed(self):
        self.assertIsNone(domain.validate_birthday(None, TODAY))

    def test_birthday_before_1900_rejected(self):
        with self.assertRaises(ValidationError):
            domain.validate_birthday(date(1899, 1, 1), TODAY)

    def test_visit_future_rejected(self):
        with self.assertRaises(ValidationError):
            domain.validate_visit_day(TODAY + timedelta(days=1), TODAY)

    def test_visit_today_allowed(self):
        self.assertEqual(domain.validate_visit_day(TODAY, TODAY), TODAY)

    def test_amount_integer_string(self):
        self.assertEqual(domain.parse_amount_cents("180"), 18000)

    def test_amount_decimal_string(self):
        self.assertEqual(domain.parse_amount_cents("180.50"), 18050)

    def test_amount_one_decimal(self):
        self.assertEqual(domain.parse_amount_cents("180.5"), 18050)

    def test_amount_int(self):
        self.assertEqual(domain.parse_amount_cents(180), 18000)

    def test_amount_zero(self):
        self.assertEqual(domain.parse_amount_cents("0"), 0)

    def test_amount_negative_rejected(self):
        with self.assertRaises(ValidationError):
            domain.parse_amount_cents("-5")

    def test_amount_three_decimals_rejected(self):
        with self.assertRaises(ValidationError):
            domain.parse_amount_cents("1.234")

    def test_amount_text_rejected(self):
        with self.assertRaises(ValidationError):
            domain.parse_amount_cents("free")

    def test_amount_huge_rejected(self):
        with self.assertRaises(ValidationError):
            domain.parse_amount_cents("999999")

    def test_format_money(self):
        self.assertEqual(domain.format_money(123456), "1,234.56")

    def test_format_money_zero(self):
        self.assertEqual(domain.format_money(0), "0.00")

    def test_kind_validation(self):
        self.assertEqual(domain.validate_kind("WINBACK"), "winback")
        with self.assertRaises(ValidationError):
            domain.validate_kind("spam")


class TestInterval(unittest.TestCase):
    def test_no_visits_no_interval(self):
        self.assertIsNone(domain.typical_interval_days([]))

    def test_one_visit_no_interval(self):
        self.assertIsNone(domain.typical_interval_days(visits(5)))

    def test_two_visits_gap(self):
        self.assertEqual(domain.typical_interval_days(visits(28, 7)), 21)

    def test_median_ignores_outlier(self):
        # gaps 21, 21, 90 -> median 21, mean would be 44
        self.assertEqual(domain.typical_interval_days(visits(132, 111, 90, 0)), 21)

    def test_even_count_median_rounded(self):
        # gaps 20, 30 -> median 25
        self.assertEqual(domain.typical_interval_days(visits(50, 30, 0)), 25)

    def test_same_day_visits_ignored(self):
        self.assertEqual(domain.typical_interval_days(visits(21, 21, 0)), 21)

    def test_unsorted_input(self):
        self.assertEqual(domain.typical_interval_days(visits(0, 42, 21)), 21)

    def test_gaps_positive_only(self):
        self.assertEqual(domain.visit_gaps(visits(10, 10, 3)), [7])

    def test_expected_next(self):
        self.assertEqual(domain.expected_next_day(visits(28, 7)),
                         TODAY + timedelta(days=14))

    def test_expected_next_unknown(self):
        self.assertIsNone(domain.expected_next_day(visits(7)))

    def test_last_visit(self):
        self.assertEqual(domain.last_visit(visits(30, 2, 9)).day,
                         TODAY - timedelta(days=2))


class TestRhythm(unittest.TestCase):
    def test_new_client_no_visits(self):
        r = domain.rhythm(1, [], TODAY)
        self.assertEqual(r.status, "new")
        self.assertFalse(domain.is_due(r))

    def test_new_client_one_visit_not_due(self):
        r = domain.rhythm(1, visits(365), TODAY)
        self.assertEqual(r.status, "new")
        self.assertFalse(domain.is_due(r))

    def test_active_client(self):
        r = domain.rhythm(1, visits(28, 7), TODAY)  # every 21, last 7 ago
        self.assertEqual(r.status, "active")
        self.assertFalse(domain.is_due(r))

    def test_due_soon_within_grace(self):
        r = domain.rhythm(1, visits(42, 21), TODAY)  # expected today
        self.assertEqual(r.status, "due_soon")
        self.assertFalse(domain.is_due(r))

    def test_overdue_after_grace(self):
        r = domain.rhythm(1, visits(49, 28), TODAY)  # 7 days overdue
        self.assertEqual(r.status, "overdue")
        self.assertEqual(r.overdue_days, 7)
        self.assertTrue(domain.is_due(r))

    def test_exactly_grace_days_is_due(self):
        r = domain.rhythm(1, visits(45, 24), TODAY)  # 3 days overdue
        self.assertTrue(domain.is_due(r))

    def test_one_day_before_grace_not_due(self):
        r = domain.rhythm(1, visits(44, 23), TODAY)  # 2 days overdue
        self.assertFalse(domain.is_due(r))

    def test_lapsed_at_double_interval(self):
        r = domain.rhythm(1, visits(63, 42), TODAY)  # 42 since, interval 21
        self.assertEqual(r.status, "lapsed")
        self.assertTrue(domain.is_due(r))

    def test_slow_rhythm_not_flagged_early(self):
        # every 90 days, last 60 ago: not due despite 60 days absence
        r = domain.rhythm(1, visits(150, 60), TODAY)
        self.assertEqual(r.status, "active")
        self.assertFalse(domain.is_due(r))

    def test_fast_rhythm_flagged(self):
        # every 7 days, last 14 ago: lapsed
        r = domain.rhythm(1, visits(21, 14), TODAY)
        self.assertEqual(r.status, "lapsed")

    def test_overdue_ratio(self):
        r = domain.rhythm(1, visits(42, 21), TODAY)
        self.assertAlmostEqual(r.overdue_ratio, 1.0)

    def test_custom_grace(self):
        r = domain.rhythm(1, visits(46, 25), TODAY, grace_days=7)
        self.assertFalse(domain.is_due(r, grace_days=7))
        self.assertTrue(domain.is_due(r, grace_days=3))


class TestCooldown(unittest.TestCase):
    def msg(self, days_ago, kind="winback"):
        return MessageLog(1, 1, kind, TODAY - timedelta(days=days_ago), "")

    def test_recent_message_blocks(self):
        self.assertTrue(domain.recently_messaged([self.msg(5)], "winback", TODAY))

    def test_old_message_does_not_block(self):
        self.assertFalse(domain.recently_messaged([self.msg(31)], "winback", TODAY))

    def test_exactly_cooldown_boundary(self):
        self.assertFalse(domain.recently_messaged([self.msg(30)], "winback", TODAY))

    def test_other_kind_does_not_block(self):
        self.assertFalse(domain.recently_messaged([self.msg(1, "birthday")],
                                                 "winback", TODAY))

    def test_no_messages(self):
        self.assertFalse(domain.recently_messaged([], "winback", TODAY))

    def test_future_message_ignored(self):
        self.assertFalse(domain.recently_messaged([self.msg(-3)], "winback", TODAY))


class TestBirthdays(unittest.TestCase):
    def client(self, birthday, cid=1, name="דנה"):
        return Client(cid, name, "", birthday)

    def test_birthday_today(self):
        info = domain.birthday_info(self.client(date(1990, 12, 19)), TODAY)
        self.assertEqual(info.days_until, 0)
        self.assertEqual(info.turning_age, 36)

    def test_birthday_in_three_days(self):
        info = domain.birthday_info(self.client(date(1990, 12, 22)), TODAY)
        self.assertEqual(info.days_until, 3)

    def test_birthday_passed_wraps_year(self):
        info = domain.birthday_info(self.client(date(1990, 12, 18)), TODAY)
        self.assertEqual(info.day, date(2027, 12, 18))

    def test_birthday_january_wrap(self):
        info = domain.birthday_info(self.client(date(1990, 1, 2)), TODAY)
        self.assertEqual(info.days_until, 14)

    def test_leap_day_birthday_non_leap_year(self):
        info = domain.birthday_info(self.client(date(1992, 2, 29)), date(2026, 2, 1))
        self.assertEqual(info.day, date(2026, 2, 28))

    def test_leap_day_birthday_leap_year(self):
        info = domain.birthday_info(self.client(date(1992, 2, 29)), date(2028, 2, 1))
        self.assertEqual(info.day, date(2028, 2, 29))

    def test_no_birthday(self):
        self.assertIsNone(domain.birthday_info(self.client(None), TODAY))

    def test_within_window_inclusive(self):
        clients = [self.client(date(1990, 12, 26), 1)]  # exactly 7 days
        self.assertEqual(len(domain.birthdays_within(clients, TODAY, 7)), 1)

    def test_outside_window_excluded(self):
        clients = [self.client(date(1990, 12, 27), 1)]  # 8 days
        self.assertEqual(domain.birthdays_within(clients, TODAY, 7), [])

    def test_sorted_by_days_until(self):
        clients = [self.client(date(1990, 12, 25), 1, "ב"),
                   self.client(date(1990, 12, 20), 2, "א")]
        result = domain.birthdays_within(clients, TODAY, 7)
        self.assertEqual([c.id for c, _ in result], [2, 1])

    def test_negative_window_rejected(self):
        with self.assertRaises(ValidationError):
            domain.birthdays_within([], TODAY, -1)


class TestMessages(unittest.TestCase):
    def test_winback_contains_first_name_and_treatment(self):
        client = Client(1, "דנה לוי", "", None)
        text = domain.winback_message(client, visits(50, 30, treatment="לק ג'ל"))
        self.assertIn("דנה", text)
        self.assertIn("לק ג'ל", text)
        self.assertNotIn("לוי", text)

    def test_winback_without_visits(self):
        text = domain.winback_message(Client(1, "דנה", "", None), [])
        self.assertIn("דנה", text)

    def test_birthday_message(self):
        text = domain.birthday_message(Client(2, "נועה כהן", "", None))
        self.assertIn("נועה", text)

    def test_templates_rotate_by_id(self):
        texts = {domain.winback_message(Client(i, "דנה", "", None), visits(9, 2))
                 for i in range(6)}
        self.assertGreater(len(texts), 1)

    def test_message_for_kind(self):
        client = Client(1, "דנה", "", None)
        self.assertEqual(domain.message_for("birthday", client, []),
                         domain.birthday_message(client))
        with self.assertRaises(ValidationError):
            domain.message_for("promo", client, [])

    def test_first_name(self):
        self.assertEqual(domain.first_name("  דנה לוי "), "דנה")
        self.assertEqual(domain.first_name(""), "")


class TestReturnStats(unittest.TestCase):
    def msg(self, cid, days_ago, kind="winback"):
        return MessageLog(cid, cid, kind, TODAY - timedelta(days=days_ago), "")

    def test_returned_within_window(self):
        m = self.msg(1, 20)
        self.assertTrue(domain.message_returned(m, visits(10)))

    def test_visit_before_message_not_return(self):
        m = self.msg(1, 5)
        self.assertFalse(domain.message_returned(m, visits(20)))

    def test_visit_after_window_not_return(self):
        m = self.msg(1, 60)
        self.assertFalse(domain.message_returned(m, visits(10)))  # 50 days later

    def test_visit_on_message_day_counts(self):
        m = self.msg(1, 10)
        self.assertTrue(domain.message_returned(m, visits(10)))

    def test_visit_exactly_at_window_edge(self):
        m = self.msg(1, 40)
        self.assertTrue(domain.message_returned(m, visits(10)))  # 30 days later

    def test_other_client_visit_ignored(self):
        m = self.msg(1, 20)
        self.assertFalse(domain.message_returned(m, visits(10, client_id=2)))

    def test_stats_empty(self):
        stats = domain.return_stats([], [])
        self.assertEqual(stats.return_rate, 0.0)
        self.assertEqual(stats.clients_messaged, 0)

    def test_stats_rate(self):
        messages = [self.msg(1, 20), self.msg(2, 20)]
        all_visits = visits(10, client_id=1)
        stats = domain.return_stats(messages, all_visits)
        self.assertEqual(stats.clients_messaged, 2)
        self.assertEqual(stats.clients_returned, 1)
        self.assertAlmostEqual(stats.return_rate, 0.5)

    def test_stats_counts_client_once(self):
        messages = [self.msg(1, 50), self.msg(1, 20)]
        stats = domain.return_stats(messages, visits(10))
        self.assertEqual(stats.messages_sent, 2)
        self.assertEqual(stats.clients_messaged, 1)
        self.assertEqual(stats.clients_returned, 1)


if __name__ == "__main__":
    unittest.main()
