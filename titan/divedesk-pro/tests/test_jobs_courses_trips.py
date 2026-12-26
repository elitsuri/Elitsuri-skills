"""Workshop pipeline + QC gate, courses, guided trips."""
import unittest
from datetime import timedelta

from helpers import (make_service, seed_customer, seed_equipment,
                     seed_fleet, seed_products, seed_staff)
from divedesk.errors import ConflictError, ValidationError


class JobTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.customer = seed_customer(self.svc)
        self.fleet = seed_fleet(self.svc)
        _i, _g, self.tech = seed_staff(self.svc)
        self.products = seed_products(self.svc)
        self.svc.seed_service_catalog()

    def _customer_job(self, **kwargs):
        kwargs.setdefault("customer_id", self.customer["id"])
        kwargs.setdefault("customer_equipment",
                          "Customer regulator set")
        kwargs.setdefault("services", ["REG-ANNUAL"])
        kwargs.setdefault("technician_id", self.tech["id"])
        return self.svc.create_job(**kwargs)

    def _walk_to_ready(self, job_id):
        self.svc.advance_job(job_id, "in_progress")
        self.svc.advance_job(job_id, "quality_check")
        self.svc.record_qc(job_id, passed=True, pressure_bar=200)
        return self.svc.advance_job(job_id, "ready")

    def test_create_customer_job(self):
        job = self._customer_job()
        self.assertEqual(job["ticket_number"], "JOB-000001")
        self.assertEqual(job["status"], "received")
        self.assertEqual(job["total_cents"], 12000)

    def test_job_needs_equipment(self):
        with self.assertRaises(ValidationError):
            self.svc.create_job(services=["REG-ANNUAL"])

    def test_job_with_parts_consumes_stock(self):
        job = self._customer_job(
            parts=[{"sku": "ORING-KIT", "quantity": 2}])
        self.assertEqual(job["parts_cents"], 2400)
        self.assertEqual(job["total_cents"], 14400)
        self.assertEqual(
            self.svc.find_product("ORING-KIT")["stock"], 38)

    def test_job_parts_insufficient_stock(self):
        with self.assertRaises(ConflictError):
            self._customer_job(
                parts=[{"sku": "ORING-KIT", "quantity": 999}])

    def test_fleet_job_marks_maintenance(self):
        job = self.svc.create_job(
            equipment_id=self.fleet["regulator"]["id"],
            services=["REG-ANNUAL"])
        self.assertEqual(
            self.svc.get_equipment(
                self.fleet["regulator"]["id"])["status"],
            "maintenance")
        self.assertEqual(job["status"], "received")

    def test_one_open_job_per_fleet_item(self):
        self.svc.create_job(equipment_id=self.fleet["regulator"]["id"],
                            services=["REG-ANNUAL"])
        with self.assertRaises(ConflictError):
            self.svc.create_job(
                equipment_id=self.fleet["regulator"]["id"],
                services=["O-RING-KIT"])

    def test_rented_equipment_cannot_enter_workshop(self):
        from helpers import checked_out_rental
        checked_out_rental(self.svc, self.customer["id"],
                           self.fleet["bcd"]["id"])
        with self.assertRaises(ConflictError):
            self.svc.create_job(
                equipment_id=self.fleet["bcd"]["id"],
                services=["BCD-SERVICE"])

    def test_technician_role_gate(self):
        instructor = self.svc.list_staff(role="instructor")[0]
        with self.assertRaises(ValidationError):
            self._customer_job(technician_id=instructor["id"])

    def test_pipeline_happy_path(self):
        job = self._customer_job()
        self.assertEqual(
            self.svc.advance_job(job["id"], "in_progress")["status"],
            "in_progress")
        self.assertEqual(
            self.svc.advance_job(job["id"],
                                 "quality_check")["status"],
            "quality_check")
        self.svc.record_qc(job["id"], passed=True, pressure_bar=210)
        self.assertEqual(
            self.svc.advance_job(job["id"], "ready")["status"],
            "ready")

    def test_pipeline_illegal_jump(self):
        job = self._customer_job()
        with self.assertRaises(ConflictError):
            self.svc.advance_job(job["id"], "ready")
        with self.assertRaises(ConflictError):
            self.svc.advance_job(job["id"], "quality_check")

    def test_ready_requires_qc_pass(self):
        job = self._customer_job()
        self.svc.advance_job(job["id"], "in_progress")
        self.svc.advance_job(job["id"], "quality_check")
        with self.assertRaises(ConflictError):
            self.svc.advance_job(job["id"], "ready")

    def test_failed_qc_blocks_ready_and_rework_clears(self):
        job = self._customer_job()
        self.svc.advance_job(job["id"], "in_progress")
        self.svc.advance_job(job["id"], "quality_check")
        self.svc.record_qc(job["id"], passed=False,
                           notes="free-flow at 180 bar")
        with self.assertRaises(ConflictError):
            self.svc.advance_job(job["id"], "ready")
        rework = self.svc.advance_job(job["id"], "in_progress")
        self.assertIsNone(rework["qc_passed"])
        self.svc.advance_job(job["id"], "quality_check")
        with self.assertRaises(ConflictError):
            self.svc.advance_job(job["id"], "ready")
        self.svc.record_qc(job["id"], passed=True, pressure_bar=200)
        self.assertEqual(
            self.svc.advance_job(job["id"], "ready")["status"],
            "ready")

    def test_qc_pass_needs_pressure(self):
        job = self._customer_job()
        self.svc.advance_job(job["id"], "in_progress")
        self.svc.advance_job(job["id"], "quality_check")
        with self.assertRaises(ValidationError):
            self.svc.record_qc(job["id"], passed=True)

    def test_qc_only_in_quality_check(self):
        job = self._customer_job()
        with self.assertRaises(ConflictError):
            self.svc.record_qc(job["id"], passed=True,
                               pressure_bar=200)

    def test_pickup_requires_payment(self):
        job = self._customer_job()
        self._walk_to_ready(job["id"])
        with self.assertRaises(ConflictError):
            self.svc.advance_job(job["id"], "picked_up")
        self.svc.record_payment("job", job["id"], 12000,
                                method="card")
        picked = self.svc.advance_job(job["id"], "picked_up")
        self.assertEqual(picked["status"], "picked_up")

    def test_fleet_pickup_resets_service_clock(self):
        job = self.svc.create_job(
            equipment_id=self.fleet["regulator"]["id"],
            services=["REG-ANNUAL"])
        self._walk_to_ready(job["id"])
        self.svc.record_payment("job", job["id"], job["total_cents"])
        self.svc.advance_job(job["id"], "picked_up")
        equip = self.svc.get_equipment(self.fleet["regulator"]["id"])
        self.assertEqual(equip["status"], "available")
        self.assertEqual(equip["last_service_on"], "2026-12-20")
        self.assertEqual(equip["service_due_on"], "2027-12-20")
        self.assertEqual(equip["rentals_since_service"], 0)

    def test_tank_vip_job_extends_vip(self):
        job = self.svc.create_job(
            equipment_id=self.fleet["tank"]["id"],
            services=["TANK-VIP"])
        self._walk_to_ready(job["id"])
        self.svc.record_payment("job", job["id"], job["total_cents"])
        self.svc.advance_job(job["id"], "picked_up")
        equip = self.svc.get_equipment(self.fleet["tank"]["id"])
        self.assertEqual(equip["vip_expires_on"], "2027-12-20")
        self.assertEqual(equip["status"], "available")

    def test_tank_hydro_job_extends_hydro(self):
        job = self.svc.create_job(
            equipment_id=self.fleet["tank"]["id"],
            services=["TANK-HYDRO"])
        self._walk_to_ready(job["id"])
        self.svc.record_payment("job", job["id"], job["total_cents"])
        self.svc.advance_job(job["id"], "picked_up")
        equip = self.svc.get_equipment(self.fleet["tank"]["id"])
        self.assertEqual(equip["hydro_expires_on"], "2031-12-19")

    def test_cancel_job_restocks_parts(self):
        job = self._customer_job(
            parts=[{"sku": "ORING-KIT", "quantity": 3}])
        self.svc.cancel_job(job["id"])
        self.assertEqual(
            self.svc.find_product("ORING-KIT")["stock"], 40)
        self.assertEqual(self.svc.get_job(job["id"])["status"],
                         "cancelled")

    def test_cancel_fleet_job_frees_equipment(self):
        job = self.svc.create_job(
            equipment_id=self.fleet["bcd"]["id"],
            services=["BCD-SERVICE"])
        self.svc.cancel_job(job["id"])
        self.assertEqual(
            self.svc.get_equipment(
                self.fleet["bcd"]["id"])["status"], "available")

    def test_cancel_ready_job_rejected(self):
        job = self._customer_job()
        self._walk_to_ready(job["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_job(job["id"])

    def test_add_part_mid_job(self):
        job = self._customer_job()
        updated = self.svc.add_job_part(job["id"], sku="ORING-KIT",
                                        quantity=1)
        self.assertEqual(updated["total_cents"], 13200)

    def test_add_part_after_qc_rejected(self):
        job = self._customer_job()
        self.svc.advance_job(job["id"], "in_progress")
        self.svc.advance_job(job["id"], "quality_check")
        with self.assertRaises(ConflictError):
            self.svc.add_job_part(job["id"], sku="ORING-KIT")

    def test_log_labor_and_assign(self):
        job = self._customer_job(technician_id=None)
        self.svc.assign_technician(job["id"], self.tech["id"])
        updated = self.svc.log_labor(job["id"], 75)
        self.assertEqual(updated["labor_minutes"], 75)
        with self.assertRaises(ValidationError):
            self.svc.log_labor(job["id"], 0)

    def test_rush_fee_and_discount(self):
        job = self._customer_job(rush_fee_cents=2000,
                                 discount_cents=1000,
                                 discount_reason="club")
        self.assertEqual(job["total_cents"], 13000)

    def test_job_overdue_flag(self):
        job = self._customer_job(promised_on="2026-12-19")
        self.assertTrue(job["overdue"])


class CourseTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.instructor, self.guide, self.tech = seed_staff(self.svc)

    def _course(self, level="open_water", capacity=8,
                price=45000, code=None, **kwargs):
        kwargs.setdefault("starts_on", "2027-01-10")
        kwargs.setdefault("ends_on", "2027-01-13")
        return self.svc.create_course(
            code or f"{level.upper()}-01", level,
            self.instructor["id"], capacity=capacity,
            price_cents=price, **kwargs)

    def _student(self, cert="none", name="Ada", **kwargs):
        kwargs.setdefault("email", f"{name.lower()}@example.com")
        kwargs.setdefault("cert_level", cert)
        return seed_customer(self.svc, name=name, **kwargs)

    def test_create_course(self):
        course = self._course()
        self.assertEqual(course["seats_left"], 8)
        self.assertEqual(course["status"], "scheduled")

    def test_course_instructor_role_gate(self):
        with self.assertRaises(ValidationError):
            self.svc.create_course("OW-1", "open_water",
                                   self.guide["id"])

    def test_course_duplicate_code(self):
        self._course()
        with self.assertRaises(ConflictError):
            self._course()

    def test_enroll_open_water(self):
        course = self._course()
        student = self._student()
        enrollment = self.svc.enroll(course["id"], student["id"])
        self.assertEqual(enrollment["status"], "enrolled")
        self.assertEqual(enrollment["total_cents"], 45000)
        self.assertEqual(
            self.svc.get_course(course["id"])["seats_left"], 7)

    def test_enroll_requires_medical(self):
        course = self._course()
        student = self._student(medical_form_on=None)
        with self.assertRaises(ConflictError):
            self.svc.enroll(course["id"], student["id"])

    def test_enroll_stale_medical_rejected(self):
        course = self._course()
        student = self._student(medical_form_on="2025-01-01")
        with self.assertRaises(ConflictError):
            self.svc.enroll(course["id"], student["id"])

    def test_enroll_requires_waiver(self):
        course = self._course()
        student = seed_customer(self.svc, name="Ada",
                                email="ada@example.com",
                                cert_level="none", waiver=False)
        with self.assertRaises(ConflictError):
            self.svc.enroll(course["id"], student["id"])

    def test_enroll_requires_dob(self):
        course = self._course()
        student = self._student(date_of_birth=None)
        with self.assertRaises(ConflictError):
            self.svc.enroll(course["id"], student["id"])

    def test_advanced_requires_open_water(self):
        course = self._course(level="advanced_open_water")
        with self.assertRaises(ConflictError):
            self.svc.enroll(course["id"], self._student()["id"])
        ow = self._student(cert="open_water", name="Bob")
        self.assertEqual(
            self.svc.enroll(course["id"], ow["id"])["status"],
            "enrolled")

    def test_rescue_requires_advanced(self):
        course = self._course(level="rescue")
        ow = self._student(cert="open_water")
        with self.assertRaises(ConflictError):
            self.svc.enroll(course["id"], ow["id"])

    def test_divemaster_requires_rescue_dives_and_age(self):
        course = self._course(level="divemaster")
        few = self._student(cert="rescue", logged_dives=39)
        with self.assertRaises(ConflictError):
            self.svc.enroll(course["id"], few["id"])
        young = self._student(cert="rescue", name="Young",
                              logged_dives=60,
                              date_of_birth="2012-01-01")
        with self.assertRaises(ConflictError):
            self.svc.enroll(course["id"], young["id"])
        ready = self._student(cert="rescue", name="Ready",
                              logged_dives=40)
        self.assertEqual(
            self.svc.enroll(course["id"], ready["id"])["status"],
            "enrolled")

    def test_open_water_minimum_age(self):
        course = self._course()
        child = self._student(date_of_birth="2020-01-01")
        with self.assertRaises(ConflictError):
            self.svc.enroll(course["id"], child["id"])

    def test_course_capacity_no_overbooking(self):
        course = self._course(capacity=2)
        self.svc.enroll(course["id"], self._student(name="A")["id"])
        self.svc.enroll(course["id"], self._student(name="B")["id"])
        with self.assertRaises(ConflictError):
            self.svc.enroll(course["id"],
                            self._student(name="C")["id"])

    def test_duplicate_enrollment_rejected(self):
        course = self._course()
        student = self._student()
        self.svc.enroll(course["id"], student["id"])
        with self.assertRaises(ConflictError):
            self.svc.enroll(course["id"], student["id"])

    def test_cancel_enrollment_frees_seat(self):
        course = self._course(capacity=1)
        enrollment = self.svc.enroll(
            course["id"], self._student(name="A")["id"])
        self.svc.cancel_enrollment(enrollment["id"])
        self.svc.enroll(course["id"], self._student(name="B")["id"])
        self.assertEqual(
            self.svc.get_course(course["id"])["seats_left"], 0)

    def test_complete_requires_payment(self):
        course = self._course()
        enrollment = self.svc.enroll(course["id"],
                                     self._student()["id"])
        with self.assertRaises(ConflictError):
            self.svc.complete_enrollment(enrollment["id"])

    def test_complete_issues_certification(self):
        course = self._course()
        student = self._student()
        enrollment = self.svc.enroll(course["id"], student["id"])
        self.svc.record_payment("enrollment", enrollment["id"],
                                45000, method="card")
        done = self.svc.complete_enrollment(enrollment["id"])
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["certification_number"], "CERT-000001")
        upgraded = self.svc.get_customer(student["id"])
        self.assertEqual(upgraded["cert_level"], "open_water")
        self.assertEqual(upgraded["cert_number"], "CERT-000001")
        self.assertEqual(upgraded["depth_limit_m"], 18)

    def test_certification_numbers_sequential(self):
        course = self._course()
        numbers = []
        for name in ("A", "B"):
            enrollment = self.svc.enroll(
                course["id"], self._student(name=name)["id"])
            self.svc.record_payment("enrollment", enrollment["id"],
                                    45000)
            numbers.append(self.svc.complete_enrollment(
                enrollment["id"])["certification_number"])
        self.assertEqual(numbers, ["CERT-000001", "CERT-000002"])

    def test_nitrox_course_grants_flag_not_level(self):
        course = self._course(level="nitrox", price=15000)
        student = self._student(cert="open_water",
                                nitrox_certified=False)
        enrollment = self.svc.enroll(course["id"], student["id"])
        self.svc.record_payment("enrollment", enrollment["id"],
                                15000)
        self.svc.complete_enrollment(enrollment["id"])
        upgraded = self.svc.get_customer(student["id"])
        self.assertTrue(upgraded["nitrox_certified"])
        self.assertEqual(upgraded["cert_level"], "open_water")

    def test_session_scheduling_and_instructor_clash(self):
        course = self._course()
        session = self.svc.add_session(
            course["id"], "2027-01-10T09:00:00+00:00",
            "2027-01-10T12:00:00+00:00", kind="pool",
            location="Pool")
        self.assertEqual(session["kind"], "pool")
        other = self._course(code="OW-02")
        with self.assertRaises(ConflictError):
            self.svc.add_session(
                other["id"], "2027-01-10T11:00:00+00:00",
                "2027-01-10T13:00:00+00:00")
        back_to_back = self.svc.add_session(
            other["id"], "2027-01-10T12:00:00+00:00",
            "2027-01-10T13:00:00+00:00")
        self.assertEqual(back_to_back["course_id"], other["id"])

    def test_session_bad_kind(self):
        course = self._course()
        with self.assertRaises(ValidationError):
            self.svc.add_session(
                course["id"], "2027-01-10T09:00:00+00:00",
                "2027-01-10T12:00:00+00:00", kind="boat")

    def test_cancel_course_with_enrollments_blocked(self):
        course = self._course()
        self.svc.enroll(course["id"], self._student()["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_course(course["id"])

    def test_enroll_discount(self):
        course = self._course()
        enrollment = self.svc.enroll(
            course["id"], self._student()["id"],
            discount_cents=5000, discount_reason="early bird")
        self.assertEqual(enrollment["total_cents"], 40000)


class TripTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        self.instructor, self.guide, self.tech = seed_staff(self.svc)
        self.customer = seed_customer(self.svc)

    def _trip(self, **kwargs):
        kwargs.setdefault("title", "Morning reef dive")
        kwargs.setdefault("guide_id", self.guide["id"])
        kwargs.setdefault("departs_at", "2026-12-21T08:00:00+00:00")
        kwargs.setdefault("returns_at", "2026-12-21T12:00:00+00:00")
        kwargs.setdefault("capacity", 12)
        kwargs.setdefault("price_per_seat_cents", 8500)
        kwargs.setdefault("max_depth_m", 18)
        kwargs.setdefault("min_cert_level", "open_water")
        return self.svc.create_trip(**kwargs)

    def test_create_trip(self):
        trip = self._trip()
        self.assertEqual(trip["seats_left"], 12)
        self.assertEqual(trip["status"], "scheduled")

    def test_trip_guide_role_gate(self):
        with self.assertRaises(ValidationError):
            self._trip(guide_id=self.tech["id"])

    def test_trip_depth_vs_min_cert(self):
        with self.assertRaises(ValidationError):
            self._trip(max_depth_m=30, min_cert_level="open_water")

    def test_guide_double_booking(self):
        self._trip()
        with self.assertRaises(ConflictError):
            self._trip(title="Second boat")

    def test_book_trip(self):
        trip = self._trip()
        passenger = seed_customer(self.svc, name="Bob",
                                  email="bob@example.com")
        booking = self.svc.book_trip(
            trip["id"], self.customer["id"], seats=2,
            passenger_customer_ids=[passenger["id"]])
        self.assertEqual(booking["total_cents"], 17000)
        self.assertEqual(self.svc.get_trip(trip["id"])["seats_left"],
                         10)

    def test_trip_capacity_no_overbooking(self):
        trip = self._trip(capacity=3)
        passengers = [
            seed_customer(self.svc, name=n,
                          email=f"{n.lower()}@example.com")["id"]
            for n in ("Bob", "Cid")]
        self.svc.book_trip(trip["id"], self.customer["id"], seats=3,
                           passenger_customer_ids=passengers)
        other = seed_customer(self.svc, name="Bob",
                              email="bob@example.com")
        with self.assertRaises(ConflictError):
            self.svc.book_trip(trip["id"], other["id"], seats=1)

    def test_book_requires_cert(self):
        trip = self._trip()
        uncertified = seed_customer(
            self.svc, name="Ada", email="ada@example.com",
            cert_level="none")
        with self.assertRaises(ConflictError):
            self.svc.book_trip(trip["id"], uncertified["id"])

    def test_book_depth_gate(self):
        trip = self._trip(max_depth_m=30,
                          min_cert_level="advanced_open_water")
        ow = seed_customer(self.svc, name="Bob",
                           email="bob@example.com",
                           cert_level="open_water")
        with self.assertRaises(ConflictError):
            self.svc.book_trip(trip["id"], ow["id"])

    def test_book_requires_waiver(self):
        trip = self._trip()
        no_waiver = seed_customer(
            self.svc, name="Ada", email="ada@example.com",
            cert_level="open_water", waiver=False)
        with self.assertRaises(ConflictError):
            self.svc.book_trip(trip["id"], no_waiver["id"])

    def test_book_departed_trip_rejected(self):
        trip = self._trip(departs_at="2026-12-20T08:00:00+00:00",
                          returns_at="2026-12-20T10:00:00+00:00")
        with self.assertRaises(ConflictError):
            self.svc.book_trip(trip["id"], self.customer["id"])

    def test_manifest(self):
        trip = self._trip()
        passenger = seed_customer(self.svc, name="Bob",
                                  email="bob@example.com")
        self.svc.book_trip(trip["id"], self.customer["id"], seats=2,
                           passenger_customer_ids=[passenger["id"]])
        manifest = self.svc.trip_manifest(trip["id"])
        self.assertEqual(manifest["total_seats"], 2)
        entry = manifest["manifest"][0]
        self.assertEqual(entry["customer_name"], "Maya Chen")
        self.assertEqual(entry["depth_limit_m"], 30)

    def test_cancel_booking_frees_seats(self):
        trip = self._trip(capacity=1)
        booking = self.svc.book_trip(trip["id"],
                                     self.customer["id"])
        self.svc.cancel_booking(booking["id"])
        self.assertEqual(self.svc.get_trip(trip["id"])["seats_left"],
                         1)

    def test_weather_cancellation_cancels_bookings(self):
        trip = self._trip()
        booking = self.svc.book_trip(trip["id"],
                                     self.customer["id"])
        self.svc.record_payment("trip_booking", booking["id"], 8500,
                                method="card")
        cancelled = self.svc.cancel_trip(
            trip["id"], weather=True, reason="2m swell")
        self.assertEqual(cancelled["status"], "cancelled_weather")
        self.assertEqual(
            self.svc.get_booking(booking["id"])["status"],
            "cancelled")
        # Payment is refundable after weather cancellation.
        self.svc.refund_payment("trip_booking", booking["id"], 8500,
                                method="card")
        self.assertEqual(
            self.svc.get_booking(booking["id"])["paid_cents"], 0)

    def test_check_in_and_complete(self):
        trip = self._trip()
        booking = self.svc.book_trip(trip["id"],
                                     self.customer["id"])
        other = seed_customer(self.svc, name="Bob",
                              email="bob@example.com")
        no_show = self.svc.book_trip(trip["id"], other["id"])
        self.assertEqual(
            self.svc.check_in_booking(booking["id"])["status"],
            "checked_in")
        self.svc.complete_trip(trip["id"])
        self.assertEqual(self.svc.get_trip(trip["id"])["status"],
                         "completed")
        self.assertEqual(
            self.svc.get_booking(no_show["id"])["status"], "no_show")

    def test_book_cancelled_trip_rejected(self):
        trip = self._trip()
        self.svc.cancel_trip(trip["id"], weather=True)
        with self.assertRaises(ConflictError):
            self.svc.book_trip(trip["id"], self.customer["id"])


if __name__ == "__main__":
    unittest.main()
