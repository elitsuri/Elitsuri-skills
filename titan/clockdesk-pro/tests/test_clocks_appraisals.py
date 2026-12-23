import unittest

from helpers import (advance_to_ready, make_job, make_service,
                     pay_in_full, seed_catalog, seed_clock,
                     seed_customer)
from clockdesk.errors import ConflictError, NotFoundError, ValidationError


class ClockRegistryTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.clock = seed_clock(self.svc, self.customer["id"])

    def test_tag_code_sequential(self):
        self.assertEqual(self.clock["tag_code"], "CLK-000001")
        second = seed_clock(self.svc, self.customer["id"],
                            clock_type="wall")
        self.assertEqual(second["tag_code"], "CLK-000002")

    def test_all_clock_types(self):
        for clock_type in ("longcase", "wall", "mantel", "carriage",
                           "cuckoo", "tower", "bracket", "regulator",
                           "skeleton", "other"):
            clock = seed_clock(self.svc, self.customer["id"],
                               clock_type=clock_type)
            self.assertEqual(clock["clock_type"], clock_type)

    def test_bad_clock_type_rejected(self):
        with self.assertRaises(ValidationError):
            seed_clock(self.svc, self.customer["id"],
                       clock_type="smartwatch")

    def test_bad_movement_rejected(self):
        with self.assertRaises(ValidationError):
            seed_clock(self.svc, self.customer["id"],
                       movement_type="hamster_wheel")

    def test_circa_year_bounds(self):
        with self.assertRaises(ValidationError):
            seed_clock(self.svc, self.customer["id"], circa_year=900)
        with self.assertRaises(ValidationError):
            seed_clock(self.svc, self.customer["id"], circa_year=2200)
        unknown = seed_clock(self.svc, self.customer["id"],
                             circa_year=0)
        self.assertEqual(unknown["circa_year"], 0)

    def test_negative_declared_value_rejected(self):
        with self.assertRaises(ValidationError):
            seed_clock(self.svc, self.customer["id"],
                       declared_value_cents=-1)

    def test_photo_refs_filenames_only(self):
        clock = seed_clock(self.svc, self.customer["id"],
                           photo_refs=["front.jpg", "dial.png"])
        self.assertEqual(clock["photo_refs"], "front.jpg,dial.png")
        for bad in ("/etc/passwd.jpg", "../secret.jpg",
                    "http://x.example/a.jpg", "notes.txt",
                    "C:\\photos\\a.jpg"):
            with self.assertRaises(ValidationError, msg=bad):
                seed_clock(self.svc, self.customer["id"],
                           photo_refs=[bad])

    def test_studio_owned_clock_for_sale(self):
        clock = self.svc.add_clock(clock_type="wall",
                                   status="for_sale",
                                   declared_value_cents=620000)
        self.assertEqual(clock["customer_id"], 0)

    def test_studio_owned_with_owner_status_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_clock(clock_type="wall",
                               status="with_owner")

    def test_unknown_customer_rejected(self):
        with self.assertRaises(NotFoundError):
            seed_clock(self.svc, 999)

    def test_get_by_tag(self):
        found = self.svc.get_clock_by_tag("CLK-000001")
        self.assertEqual(found["id"], self.clock["id"])
        with self.assertRaises(NotFoundError):
            self.svc.get_clock_by_tag("CLK-999999")

    def test_list_filters(self):
        seed_clock(self.svc, self.customer["id"], clock_type="cuckoo",
                   maker="Black Forest")
        self.assertEqual(
            len(self.svc.list_clocks(clock_type="cuckoo")), 1)
        self.assertEqual(
            len(self.svc.list_clocks(search="grignion")), 1)
        self.assertEqual(
            len(self.svc.list_clocks(
                customer_id=self.customer["id"])), 2)
        self.assertEqual(
            len(self.svc.list_clocks(status="in_studio")), 2)

    def test_update_clock(self):
        updated = self.svc.update_clock(
            self.clock["id"], condition_grade="poor",
            condition_report="Veneer lifting")
        self.assertEqual(updated["condition_grade"], "poor")

    def test_update_unknown_field_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.update_clock(self.clock["id"], colour="oak")

    def test_cannot_set_sold_directly(self):
        with self.assertRaises(ValidationError):
            self.svc.update_clock(self.clock["id"], status="sold")

    def test_transfer_blocked_with_open_job(self):
        other = seed_customer(self.svc, name="Marcus Webb",
                              phone="555-0163",
                              email="marcus@example.com")
        make_job(self.svc, self.customer["id"], self.clock["id"])
        with self.assertRaises(ConflictError):
            self.svc.update_clock(self.clock["id"],
                                  customer_id=other["id"])

    def test_transfer_ok_without_open_job(self):
        other = seed_customer(self.svc, name="Marcus Webb",
                              phone="555-0163",
                              email="marcus@example.com")
        updated = self.svc.update_clock(self.clock["id"],
                                        customer_id=other["id"])
        self.assertEqual(updated["customer_id"], other["id"])

    def test_deactivate_blocked_with_open_job(self):
        make_job(self.svc, self.customer["id"], self.clock["id"])
        with self.assertRaises(ConflictError):
            self.svc.deactivate_clock(self.clock["id"])

    def test_history_empty(self):
        history = self.svc.clock_history(self.clock["id"])
        self.assertEqual(history["job_count"], 0)

    def test_history_after_job(self):
        job = make_job(self.svc, self.customer["id"],
                       self.clock["id"])
        advance_to_ready(self.svc, job["id"])
        pay_in_full(self.svc, job["id"])
        self.svc.deliver_job(job["id"])
        history = self.svc.clock_history(self.clock["id"])
        self.assertEqual(history["job_count"], 1)
        self.assertEqual(history["jobs"][0]["status"], "delivered")
        self.assertEqual(
            self.svc.get_clock(self.clock["id"])["status"],
            "with_owner")

    def test_insurance_warnings(self):
        seed_clock(self.svc, self.customer["id"], clock_type="wall",
                   insurance_expires_on="2026-03-20")
        warnings = self.svc.clock_insurance_warnings()
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]["days_remaining"], 18)

    def test_insurance_warning_expired(self):
        seed_clock(self.svc, self.customer["id"], clock_type="wall",
                   insurance_expires_on="2026-02-01")
        warnings = self.svc.clock_insurance_warnings()
        self.assertTrue(warnings[0]["expired"])


class AppraisalTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.clock = seed_clock(self.svc, self.customer["id"])

    def test_add_appraisal(self):
        appraisal = self.svc.add_appraisal(
            self.clock["id"], 1350000, purpose="insurance",
            appraiser="Ada Whitmore", expires_on="2027-03-02")
        self.assertEqual(appraisal["appraised_value_cents"], 1350000)
        self.assertEqual(appraisal["customer_id"],
                         self.customer["id"])

    def test_zero_value_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_appraisal(self.clock["id"], 0)

    def test_bad_purpose_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_appraisal(self.clock["id"], 1000,
                                   purpose="bragging")

    def test_future_appraisal_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_appraisal(self.clock["id"], 1000,
                                   appraised_on="2027-01-01")

    def test_expiry_before_appraisal_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_appraisal(self.clock["id"], 1000,
                                   appraised_on="2026-03-01",
                                   expires_on="2026-03-01")

    def test_update_declared_value(self):
        self.svc.add_appraisal(self.clock["id"], 1350000,
                               update_declared=True)
        self.assertEqual(
            self.svc.get_clock(self.clock["id"])
            ["declared_value_cents"], 1350000)

    def test_declared_unchanged_by_default(self):
        self.svc.add_appraisal(self.clock["id"], 1350000)
        self.assertEqual(
            self.svc.get_clock(self.clock["id"])
            ["declared_value_cents"], 1200000)

    def test_latest_appraisal(self):
        self.assertIsNone(self.svc.latest_appraisal(self.clock["id"]))
        self.svc.add_appraisal(self.clock["id"], 1000000,
                               appraised_on="2025-06-01")
        self.svc.add_appraisal(self.clock["id"], 1350000,
                               appraised_on="2026-03-01")
        latest = self.svc.latest_appraisal(self.clock["id"])
        self.assertEqual(latest["appraised_value_cents"], 1350000)

    def test_valuation_history_grouped_by_currency(self):
        self.svc.add_appraisal(self.clock["id"], 1000000,
                               currency="USD",
                               appraised_on="2025-06-01")
        self.svc.add_appraisal(self.clock["id"], 900000,
                               currency="EUR",
                               appraised_on="2026-03-01")
        history = self.svc.valuation_history(self.clock["id"])
        self.assertEqual(set(history["by_currency"]),
                         {"USD", "EUR"})
        self.assertEqual(history["count"], 2)

    def test_appraisal_expiry_warnings(self):
        self.svc.add_appraisal(self.clock["id"], 1000000,
                               expires_on="2026-03-25")
        warnings = self.svc.appraisal_expiry_warnings()
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]["days_remaining"], 23)

    def test_only_latest_appraisal_warns(self):
        self.svc.add_appraisal(self.clock["id"], 1000000,
                               appraised_on="2025-01-01",
                               expires_on="2026-03-10")
        self.svc.add_appraisal(self.clock["id"], 1100000,
                               appraised_on="2026-03-01",
                               expires_on="2027-03-01")
        self.assertEqual(self.svc.appraisal_expiry_warnings(), [])

    def test_appraisal_job_must_match_clock(self):
        other_clock = seed_clock(self.svc, self.customer["id"],
                                 clock_type="wall")
        job = make_job(self.svc, self.customer["id"],
                       self.clock["id"], code="APPRAISAL",
                       kind="appraisal")
        with self.assertRaises(ValidationError):
            self.svc.add_appraisal(other_clock["id"], 1000,
                                   job_id=job["id"])
        ok = self.svc.add_appraisal(self.clock["id"], 1000,
                                    job_id=job["id"])
        self.assertEqual(ok["job_id"], job["id"])


if __name__ == "__main__":
    unittest.main()
