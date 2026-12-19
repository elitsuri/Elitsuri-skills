import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from realtydesk.domain import (  # noqa: E402
    Client, Property, all_matches, due_clients, follow_up_state,
    format_ils, format_rooms, matches_for_client, matches_for_property,
    normalize_areas, normalize_features, pipeline_counts, score_match,
    validate_date, whatsapp_message,
)
from realtydesk.errors import ValidationError  # noqa: E402

TODAY = date(2026, 12, 19)


def client(**kw):
    base = dict(name="Dana Test", phone="050-1234567", kind="buyer",
                budget_max=2_000_000, areas=["Ramat Gan"], rooms_min=4,
                requirements=["parking", "elevator"], status="new")
    base.update(kw)
    return Client(**base)


def prop(**kw):
    base = dict(address="Herzl 10", area="Ramat Gan", city="Ramat Gan",
                listing_type="sale", price=1_900_000, rooms=4, floor=3,
                total_floors=8, owner_name="Owner Test",
                owner_phone="050-7654321",
                features=["parking", "elevator", "balcony"])
    base.update(kw)
    return Property(**base)


class ValidationTests(unittest.TestCase):
    def test_client_name_required(self):
        with self.assertRaises(ValidationError):
            client(name="  ")

    def test_client_phone_required(self):
        with self.assertRaises(ValidationError):
            client(phone="")

    def test_client_phone_invalid(self):
        with self.assertRaises(ValidationError):
            client(phone="abc")

    def test_client_phone_international_ok(self):
        self.assertEqual(client(phone="+972-50-1234567").phone,
                         "+972-50-1234567")

    def test_client_kind_invalid(self):
        with self.assertRaises(ValidationError):
            client(kind="seller")

    def test_client_status_invalid(self):
        with self.assertRaises(ValidationError):
            client(status="pending")

    def test_client_budget_must_be_positive(self):
        with self.assertRaises(ValidationError):
            client(budget_max=0)

    def test_client_budget_negative(self):
        with self.assertRaises(ValidationError):
            client(budget_max=-5)

    def test_client_budget_min_above_max(self):
        with self.assertRaises(ValidationError):
            client(budget_min=3_000_000)

    def test_client_rooms_quarter_rejected(self):
        with self.assertRaises(ValidationError):
            client(rooms_min=3.25)

    def test_client_rooms_half_ok(self):
        self.assertEqual(client(rooms_min=3.5).rooms_min, 3.5)

    def test_client_rooms_max_below_min(self):
        with self.assertRaises(ValidationError):
            client(rooms_min=5, rooms_max=4)

    def test_client_unknown_requirement(self):
        with self.assertRaises(ValidationError):
            client(requirements=["pool"])

    def test_client_follow_up_bad_date(self):
        with self.assertRaises(ValidationError):
            client(follow_up_date="19/12/2026")

    def test_client_follow_up_iso_parsed(self):
        self.assertEqual(client(follow_up_date="2026-12-20").follow_up_date,
                         date(2026, 12, 20))

    def test_client_name_whitespace_collapsed(self):
        self.assertEqual(client(name="  Dana   Levi ").name, "Dana Levi")

    def test_property_address_required(self):
        with self.assertRaises(ValidationError):
            prop(address="")

    def test_property_price_positive(self):
        with self.assertRaises(ValidationError):
            prop(price=0)

    def test_property_rooms_required_positive(self):
        with self.assertRaises(ValidationError):
            prop(rooms=0)

    def test_property_listing_type_invalid(self):
        with self.assertRaises(ValidationError):
            prop(listing_type="lease")

    def test_property_status_invalid(self):
        with self.assertRaises(ValidationError):
            prop(status="pending")

    def test_property_floor_above_total(self):
        with self.assertRaises(ValidationError):
            prop(floor=9, total_floors=8)

    def test_property_owner_phone_validated(self):
        with self.assertRaises(ValidationError):
            prop(owner_phone="nope")

    def test_property_owner_phone_optional(self):
        self.assertEqual(prop(owner_phone="").owner_phone, "")

    def test_property_unknown_feature(self):
        with self.assertRaises(ValidationError):
            prop(features=["helipad"])

    def test_normalize_areas_dedupes_case_insensitive(self):
        self.assertEqual(normalize_areas("Ramat Gan, ramat gan; Holon"),
                         ["Ramat Gan", "Holon"])

    def test_normalize_areas_empty(self):
        self.assertEqual(normalize_areas(None), [])
        self.assertEqual(normalize_areas(""), [])

    def test_normalize_features_string(self):
        self.assertEqual(normalize_features("parking, elevator"),
                         ["parking", "elevator"])

    def test_normalize_features_dedupes(self):
        self.assertEqual(normalize_features(["parking", "parking"]),
                         ["parking"])

    def test_validate_date_none_and_empty(self):
        self.assertIsNone(validate_date(None))
        self.assertIsNone(validate_date(""))

    def test_validate_date_passthrough(self):
        self.assertEqual(validate_date(TODAY), TODAY)

    def test_format_ils(self):
        self.assertEqual(format_ils(1900000), "1,900,000 ₪")

    def test_format_rooms(self):
        self.assertEqual(format_rooms(4), "4")
        self.assertEqual(format_rooms(3.5), "3.5")

    def test_client_to_dict_round_trip_fields(self):
        data = client(follow_up_date=TODAY).to_dict()
        self.assertEqual(data["follow_up_date"], "2026-12-19")
        self.assertEqual(data["areas"], ["Ramat Gan"])

    def test_property_location(self):
        self.assertIn("Herzl 10", prop().location)


class MatchingTests(unittest.TestCase):
    def test_perfect_match_scores_high(self):
        match = score_match(client(), prop())
        self.assertIsNotNone(match)
        self.assertGreaterEqual(match.score, 85)

    def test_match_has_hebrew_reasons(self):
        match = score_match(client(), prop())
        self.assertTrue(any("תקציב" in r for r in match.reasons))
        self.assertTrue(any("חניה" in r for r in match.reasons))

    def test_buyer_does_not_match_rental(self):
        self.assertIsNone(score_match(client(), prop(listing_type="rent",
                                                     price=6000)))

    def test_renter_matches_rental(self):
        renter = client(kind="renter", budget_max=7000, requirements=[])
        match = score_match(renter, prop(listing_type="rent", price=6500))
        self.assertIsNotNone(match)

    def test_renter_does_not_match_sale(self):
        renter = client(kind="renter", budget_max=7000)
        self.assertIsNone(score_match(renter, prop()))

    def test_closed_client_never_matches(self):
        self.assertIsNone(score_match(client(status="closed"), prop()))

    def test_sold_property_never_matches(self):
        self.assertIsNone(score_match(client(), prop(status="sold")))

    def test_rented_property_never_matches(self):
        renter = client(kind="renter", budget_max=7000, requirements=[])
        self.assertIsNone(score_match(
            renter, prop(listing_type="rent", price=6000, status="rented")))

    def test_archived_property_never_matches(self):
        self.assertIsNone(score_match(client(), prop(status="archived")))

    def test_far_over_budget_no_match(self):
        self.assertIsNone(score_match(client(), prop(price=2_500_000)))

    def test_slightly_over_budget_matches_with_warning(self):
        match = score_match(client(), prop(price=2_060_000))
        self.assertIsNotNone(match)
        self.assertTrue(match.warnings)

    def test_exactly_at_budget_matches(self):
        self.assertIsNotNone(score_match(client(), prop(price=2_000_000)))

    def test_cheaper_scores_higher_on_budget(self):
        cheap = score_match(client(), prop(price=1_500_000))
        dear = score_match(client(), prop(price=1_990_000))
        self.assertGreater(cheap.score, dear.score)

    def test_below_budget_min_warns(self):
        match = score_match(client(budget_min=1_800_000),
                            prop(price=1_500_000))
        self.assertTrue(any("מינימום" in w for w in match.warnings))

    def test_too_few_rooms_no_match(self):
        self.assertIsNone(score_match(client(), prop(rooms=3)))

    def test_too_many_rooms_no_match_when_capped(self):
        self.assertIsNone(score_match(client(rooms_max=4), prop(rooms=5)))

    def test_extra_rooms_ok_without_cap(self):
        self.assertIsNotNone(score_match(client(), prop(rooms=5)))

    def test_exact_rooms_scores_best(self):
        exact = score_match(client(), prop(rooms=4))
        extra = score_match(client(), prop(rooms=6))
        self.assertGreater(exact.score, extra.score)

    def test_missing_requirement_no_match(self):
        self.assertIsNone(score_match(client(), prop(features=["parking"])))

    def test_all_requirements_present_reason(self):
        match = score_match(client(), prop())
        self.assertTrue(any("כל הדרישות" in r for r in match.reasons))

    def test_no_requirements_still_matches(self):
        self.assertIsNotNone(score_match(client(requirements=[]), prop()))

    def test_wrong_area_scores_lower(self):
        right = score_match(client(), prop())
        wrong = score_match(client(), prop(area="Holon", city="Holon"))
        self.assertIsNotNone(wrong)
        self.assertLess(wrong.score, right.score)
        self.assertTrue(wrong.warnings)

    def test_city_counts_as_area(self):
        match = score_match(client(), prop(area="Marom Nave"))
        self.assertTrue(any("באזור המבוקש" in r for r in match.reasons))

    def test_no_area_preference_matches(self):
        match = score_match(client(areas=[]), prop(area="Holon",
                                                   city="Holon"))
        self.assertIsNotNone(match)

    def test_score_within_bounds(self):
        match = score_match(client(), prop(price=1_000_000))
        self.assertLessEqual(match.score, 100)
        self.assertGreaterEqual(match.score, 0)

    def test_matches_for_client_sorted_by_score(self):
        props = [prop(price=1_990_000), prop(price=1_500_000)]
        matches = matches_for_client(client(), props)
        self.assertEqual(len(matches), 2)
        self.assertGreaterEqual(matches[0].score, matches[1].score)

    def test_matches_for_property_both_ways(self):
        clients = [client(name="A Test"), client(name="B Test",
                                                 budget_max=1_000_000)]
        matches = matches_for_property(prop(), clients)
        self.assertEqual([m.client.name for m in matches], ["A Test"])

    def test_all_matches_combines(self):
        matches = all_matches([client()], [prop(), prop(price=9_000_000)])
        self.assertEqual(len(matches), 1)

    def test_match_to_dict(self):
        data = score_match(client(), prop()).to_dict()
        self.assertIn("score", data)
        self.assertIn("reasons", data)

    def test_every_open_status_can_match(self):
        for status in ("new", "in_talks", "viewed", "negotiating"):
            self.assertIsNotNone(
                score_match(client(status=status), prop()), status)


class FollowUpTests(unittest.TestCase):
    def test_state_overdue(self):
        c = client(follow_up_date=TODAY - timedelta(days=1))
        self.assertEqual(follow_up_state(c, TODAY), "overdue")

    def test_state_today(self):
        c = client(follow_up_date=TODAY)
        self.assertEqual(follow_up_state(c, TODAY), "today")

    def test_state_upcoming_within_week(self):
        c = client(follow_up_date=TODAY + timedelta(days=7))
        self.assertEqual(follow_up_state(c, TODAY), "upcoming")

    def test_state_later_beyond_week(self):
        c = client(follow_up_date=TODAY + timedelta(days=8))
        self.assertEqual(follow_up_state(c, TODAY), "later")

    def test_state_none(self):
        self.assertEqual(follow_up_state(client(), TODAY), "none")

    def test_state_closed_overrides_overdue(self):
        c = client(status="closed",
                   follow_up_date=TODAY - timedelta(days=3))
        self.assertEqual(follow_up_state(c, TODAY), "closed")

    def test_due_includes_overdue_and_today_only(self):
        clients = [
            client(name="Overdue", follow_up_date=TODAY - timedelta(days=2)),
            client(name="Today", follow_up_date=TODAY),
            client(name="Tomorrow", follow_up_date=TODAY + timedelta(days=1)),
            client(name="None"),
        ]
        due = due_clients(clients, TODAY)
        self.assertEqual([c.name for c in due], ["Overdue", "Today"])

    def test_due_include_upcoming(self):
        clients = [client(name="Tomorrow",
                          follow_up_date=TODAY + timedelta(days=1))]
        self.assertEqual(len(due_clients(clients, TODAY, True)), 1)

    def test_due_excludes_closed(self):
        clients = [client(status="closed",
                          follow_up_date=TODAY - timedelta(days=1))]
        self.assertEqual(due_clients(clients, TODAY), [])

    def test_due_sorted_oldest_first(self):
        clients = [
            client(name="Today", follow_up_date=TODAY),
            client(name="Old", follow_up_date=TODAY - timedelta(days=5)),
        ]
        self.assertEqual([c.name for c in due_clients(clients, TODAY)],
                         ["Old", "Today"])

    def test_due_same_day_negotiating_first(self):
        clients = [
            client(name="New", status="new", follow_up_date=TODAY),
            client(name="Neg", status="negotiating", follow_up_date=TODAY),
        ]
        self.assertEqual([c.name for c in due_clients(clients, TODAY)],
                         ["Neg", "New"])


class WhatsAppAndPipelineTests(unittest.TestCase):
    def test_whatsapp_contains_key_details(self):
        text = whatsapp_message(score_match(client(), prop()))
        self.assertIn("שלום Dana", text)
        self.assertIn("Herzl 10", text)
        self.assertIn("1,900,000", text)
        self.assertIn("חניה", text)

    def test_whatsapp_rent_wording(self):
        renter = client(kind="renter", budget_max=7000, requirements=[])
        match = score_match(renter, prop(listing_type="rent", price=6500))
        self.assertIn("שכירות חודשית", whatsapp_message(match))

    def test_whatsapp_agent_signature(self):
        text = whatsapp_message(score_match(client(), prop()), "Agent Test")
        self.assertIn("Agent Test", text)

    def test_whatsapp_no_owner_phone_leak(self):
        text = whatsapp_message(score_match(client(), prop()))
        self.assertNotIn("050-7654321", text)

    def test_pipeline_counts(self):
        clients = [client(status="new"), client(status="new"),
                   client(status="closed")]
        counts = pipeline_counts(clients)
        self.assertEqual(counts["new"], 2)
        self.assertEqual(counts["closed"], 1)
        self.assertEqual(counts["viewed"], 0)


if __name__ == "__main__":
    unittest.main()
