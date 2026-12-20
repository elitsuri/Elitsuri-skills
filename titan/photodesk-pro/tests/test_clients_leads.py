import unittest

from helpers import add_booking, add_client, add_photographer, make_service
from photodesk.errors import ConflictError, NotFoundError, ValidationError


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_client_defaults(self):
        client = add_client(self.svc)
        self.assertEqual(client["lead_status"], "lead")
        self.assertEqual(client["model_release"], "pending")
        self.assertEqual(client["active"], 1)

    def test_add_client_bad_type(self):
        with self.assertRaises(ValidationError):
            add_client(self.svc, client_type="alien")

    def test_add_client_bad_source(self):
        with self.assertRaises(ValidationError):
            add_client(self.svc, source="telepathy")

    def test_add_client_bad_email(self):
        with self.assertRaises(ValidationError):
            add_client(self.svc, email="nope")

    def test_minor_needs_guardian(self):
        with self.assertRaises(ValidationError):
            add_client(self.svc, is_minor=True)

    def test_minor_with_guardian(self):
        client = add_client(self.svc, is_minor=True,
                            guardian_name="Sam Wilson",
                            guardian_consent=True)
        self.assertEqual(client["guardian_name"], "Sam Wilson")

    def test_guardian_consent_needs_name(self):
        with self.assertRaises(ValidationError):
            add_client(self.svc, guardian_consent=True)

    def test_get_missing_client(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_client(999)

    def test_list_clients_filter_type(self):
        add_client(self.svc, "A", client_type="family")
        add_client(self.svc, "B", client_type="corporate",
                   email="b@example.com")
        rows = self.svc.list_clients(client_type="corporate")
        self.assertEqual([r["name"] for r in rows], ["B"])

    def test_list_clients_filter_lead_status(self):
        add_client(self.svc, "A", lead_status="quoted")
        add_client(self.svc, "B", email="b@example.com")
        rows = self.svc.list_clients(lead_status="quoted")
        self.assertEqual(len(rows), 1)

    def test_update_client(self):
        client = add_client(self.svc)
        updated = self.svc.update_client(client["id"], phone="555-9999",
                                         source="instagram")
        self.assertEqual(updated["phone"], "555-9999")
        self.assertEqual(updated["source"], "instagram")

    def test_update_client_unknown_field(self):
        client = add_client(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.update_client(client["id"], nickname="Em")

    def test_update_client_to_minor_without_guardian(self):
        client = add_client(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.update_client(client["id"], is_minor=True)

    def test_deactivate_hides_from_list(self):
        client = add_client(self.svc)
        self.svc.deactivate_client(client["id"])
        self.assertEqual(self.svc.list_clients(), [])
        self.assertEqual(
            len(self.svc.list_clients(include_inactive=True)), 1)

    def test_delete_client(self):
        client = add_client(self.svc)
        self.svc.delete_client(client["id"])
        with self.assertRaises(NotFoundError):
            self.svc.get_client(client["id"])

    def test_delete_client_with_booking_blocked(self):
        booking = add_booking(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.delete_client(booking["client_id"])

    def test_lifetime_value_empty(self):
        client = add_client(self.svc)
        value = self.svc.client_lifetime_value(client["id"])
        self.assertEqual(value["bookings"], 0)
        self.assertEqual(value["by_currency"], {})

    def test_lifetime_value_after_payment(self):
        booking = add_booking(self.svc, price_cents=10000)
        deposit = [p for p in self.svc.list_payments(
            booking_id=booking["id"]) if p["kind"] == "deposit"][0]
        self.svc.record_payment(deposit["id"])
        value = self.svc.client_lifetime_value(booking["client_id"])
        self.assertEqual(value["by_currency"]["USD"]["net_cents"], 3000)
        self.assertEqual(value["bookings"], 1)


class LeadPipelineTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.client = add_client(self.svc)

    def test_lead_to_contacted(self):
        row = self.svc.set_lead_status(self.client["id"], "contacted")
        self.assertEqual(row["lead_status"], "contacted")

    def test_lead_cannot_skip_to_booked(self):
        with self.assertRaises(ConflictError):
            self.svc.set_lead_status(self.client["id"], "booked")

    def test_full_pipeline(self):
        for status in ("contacted", "consultation", "quoted", "booked",
                       "client"):
            row = self.svc.set_lead_status(self.client["id"], status)
        self.assertEqual(row["lead_status"], "client")

    def test_lost_then_revive(self):
        self.svc.set_lead_status(self.client["id"], "lost")
        row = self.svc.set_lead_status(self.client["id"], "lead")
        self.assertEqual(row["lead_status"], "lead")

    def test_same_status_is_noop(self):
        row = self.svc.set_lead_status(self.client["id"], "lead")
        self.assertEqual(row["lead_status"], "lead")

    def test_followup_date_set_and_cleared_on_client(self):
        self.svc.set_lead_status(self.client["id"], "contacted",
                                 next_followup_date="2026-12-25")
        for status in ("consultation", "quoted", "booked", "client"):
            row = self.svc.set_lead_status(self.client["id"], status)
        self.assertEqual(row["next_followup_date"], "")

    def test_leads_due_followup(self):
        add_client(self.svc, "Due", email="due@example.com",
                   lead_status="contacted",
                   next_followup_date="2026-12-21")
        add_client(self.svc, "Later", email="later@example.com",
                   lead_status="contacted",
                   next_followup_date="2027-02-01")
        due = self.svc.leads_due_followup()
        self.assertEqual([r["name"] for r in due], ["Due"])

    def test_leads_due_excludes_lost(self):
        add_client(self.svc, "Gone", email="gone@example.com",
                   lead_status="lost", next_followup_date="2026-01-01")
        self.assertEqual(self.svc.leads_due_followup(), [])

    def test_bad_lead_status(self):
        with self.assertRaises(ValidationError):
            self.svc.set_lead_status(self.client["id"], "maybe")


class PhotographerTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_photographer(self):
        person = add_photographer(self.svc, commission_bps=1000)
        self.assertEqual(person["work_start_min"], 480)
        self.assertEqual(person["commission_bps"], 1000)

    def test_work_end_before_start(self):
        with self.assertRaises(ValidationError):
            add_photographer(self.svc, work_start="18:00",
                             work_end="09:00")

    def test_commission_over_100_percent(self):
        with self.assertRaises(ValidationError):
            add_photographer(self.svc, commission_bps=10001)

    def test_update_photographer_hours(self):
        person = add_photographer(self.svc)
        updated = self.svc.update_photographer(
            person["id"], work_start="07:30")
        self.assertEqual(updated["work_start_min"], 450)

    def test_update_photographer_bad_hours(self):
        person = add_photographer(self.svc)
        with self.assertRaises(ValidationError):
            self.svc.update_photographer(person["id"],
                                         work_end="07:00")

    def test_warnings_expiring(self):
        add_photographer(self.svc, insurance_expires_on="2027-01-10")
        warnings = self.svc.photographer_warnings()
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]["level"], "expiring")

    def test_warnings_expired(self):
        add_photographer(self.svc, license_expires_on="2026-12-01")
        warnings = self.svc.photographer_warnings()
        self.assertEqual(warnings[0]["level"], "expired")
        self.assertLess(warnings[0]["days"], 0)

    def test_warnings_far_future_none(self):
        add_photographer(self.svc, insurance_expires_on="2028-01-01")
        self.assertEqual(self.svc.photographer_warnings(), [])

    def test_warnings_custom_window(self):
        add_photographer(self.svc, insurance_expires_on="2027-03-01")
        self.assertEqual(len(self.svc.photographer_warnings(90)), 1)

    def test_deactivate_photographer(self):
        person = add_photographer(self.svc)
        self.svc.deactivate_photographer(person["id"])
        self.assertEqual(self.svc.list_photographers(), [])

    def test_delete_photographer(self):
        person = add_photographer(self.svc)
        self.svc.delete_photographer(person["id"])
        self.assertEqual(
            self.svc.list_photographers(include_inactive=True), [])


class TimeOffTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.person = add_photographer(self.svc)

    def test_add_time_off(self):
        row = self.svc.add_time_off(self.person["id"], "2027-02-01",
                                    "2027-02-05", "holiday")
        self.assertEqual(row["reason"], "holiday")

    def test_time_off_end_before_start(self):
        with self.assertRaises(ValidationError):
            self.svc.add_time_off(self.person["id"], "2027-02-05",
                                  "2027-02-01")

    def test_time_off_clashing_with_booking(self):
        add_booking(self.svc, photographer=self.person)
        with self.assertRaises(ConflictError):
            self.svc.add_time_off(self.person["id"], "2027-01-04",
                                  "2027-01-04")

    def test_list_and_delete_time_off(self):
        row = self.svc.add_time_off(self.person["id"], "2027-02-01",
                                    "2027-02-02")
        self.assertEqual(len(self.svc.list_time_off(self.person["id"])),
                         1)
        self.svc.delete_time_off(row["id"])
        self.assertEqual(self.svc.list_time_off(), [])


class PackageSpaceTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()

    def test_add_package_defaults_from_settings(self):
        package = self.svc.add_package("Mini", price_cents=12000)
        self.assertEqual(package["deposit_percent"], 30)
        self.assertEqual(package["buffer_min"], 15)
        self.assertEqual(package["currency"], "USD")

    def test_package_bad_session_type(self):
        with self.assertRaises(ValidationError):
            self.svc.add_package("X", session_type="underwater")

    def test_package_duration_too_short(self):
        with self.assertRaises(ValidationError):
            self.svc.add_package("X", duration_min=1)

    def test_package_update_and_deactivate(self):
        package = self.svc.add_package("Mini", price_cents=12000)
        updated = self.svc.update_package(package["id"],
                                          price_cents=15000)
        self.assertEqual(updated["price_cents"], 15000)
        self.svc.deactivate_package(package["id"])
        self.assertEqual(self.svc.list_packages(), [])

    def test_package_addon_crud(self):
        package = self.svc.add_package("Mini", price_cents=12000)
        addon = self.svc.add_package_addon(package["id"], "Extra hour",
                                           12000)
        self.assertEqual(len(self.svc.list_package_addons(
            package["id"])), 1)
        updated = self.svc.update_package_addon(addon["id"],
                                                price_cents=10000)
        self.assertEqual(updated["price_cents"], 10000)
        self.svc.delete_package_addon(addon["id"])
        self.assertEqual(self.svc.list_package_addons(), [])

    def test_space_crud(self):
        space = self.svc.add_space("Studio A", capacity=12)
        updated = self.svc.update_space(space["id"], capacity=20)
        self.assertEqual(updated["capacity"], 20)
        self.svc.deactivate_space(space["id"])
        self.assertEqual(self.svc.list_spaces(), [])
        self.svc.delete_space(space["id"])
        self.assertEqual(self.svc.list_spaces(include_inactive=True),
                         [])

    def test_space_capacity_must_be_positive(self):
        with self.assertRaises(ValidationError):
            self.svc.add_space("Closet", capacity=0)


if __name__ == "__main__":
    unittest.main()
