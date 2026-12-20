"""Belt grading exams, eligibility, certificates, incidents."""
import unittest
from datetime import datetime

from helpers import ConflictError, DojoTestCase, ValidationError


class TestEligibility(DojoTestCase):
    def test_new_student_not_eligible(self):
        s = self.student(last_grading_on="2026-01-15")
        elig = self.svc.grading_eligibility(s["id"],
                                            on_date="2026-02-02")
        self.assertFalse(elig["eligible"])
        self.assertEqual(elig["next_rank"], "yellow")

    def test_eligible_after_classes_and_time(self):
        s = self.student(last_grading_on="2025-09-01")
        self.attend(s, 20)
        elig = self.svc.grading_eligibility(s["id"],
                                            on_date="2026-03-01")
        self.assertTrue(elig["eligible"])
        self.assertEqual(elig["classes_attended"], 20)

    def test_classes_before_last_grading_not_counted(self):
        s = self.student(last_grading_on="2025-09-01")
        self.attend(s, 5)  # sessions Feb 3-7, before Feb 10
        self.svc._clock = lambda: datetime(2026, 2, 11, 9, 0)
        self.svc.update_student(s["id"],
                                last_grading_on="2026-02-10")
        elig = self.svc.grading_eligibility(s["id"],
                                            on_date="2026-06-01")
        self.assertEqual(elig["classes_attended"], 0)

    def test_custom_thresholds(self):
        s = self.student(last_grading_on="2025-09-01")
        self.attend(s, 3)
        elig = self.svc.grading_eligibility(
            s["id"], on_date="2026-02-02", min_classes=3, min_days=30)
        self.assertTrue(elig["eligible"])


class TestGradingExam(DojoTestCase):
    def _exam(self, **kwargs):
        kwargs.setdefault("fee_cents", 4000)
        kwargs.setdefault("min_classes", 3)
        kwargs.setdefault("min_days_in_grade", 30)
        return self.svc.create_grading_exam(
            "Spring Grading", "karate", self.akira["id"],
            "2026-03-01T10:00:00", area_id=self.tatami["id"], **kwargs)

    def _ready_student(self, **kwargs):
        kwargs.setdefault("last_grading_on", "2025-09-01")
        s = self.student(**kwargs)
        self.attend(s, 3)
        return s

    def test_create_exam(self):
        exam = self._exam()
        self.assertEqual(exam["status"], "scheduled")

    def test_create_exam_wrong_discipline_instructor(self):
        with self.assertRaises(ConflictError):
            self.svc.create_grading_exam(
                "BJJ Grading", "bjj", self.akira["id"],
                "2026-03-01T10:00:00")

    def test_register_eligible(self):
        exam = self._exam()
        s = self._ready_student()
        entry = self.svc.register_for_grading(exam["id"], s["id"])
        self.assertEqual(entry["from_rank"], "white")
        self.assertEqual(entry["to_rank"], "yellow")
        invoice = self.svc.get_invoice(entry["invoice_id"])
        self.assertEqual(invoice["total_cents"], 4000)

    def test_register_ineligible_blocked(self):
        exam = self._exam()
        s = self.student(last_grading_on="2026-02-01")
        with self.assertRaises(ConflictError):
            self.svc.register_for_grading(exam["id"], s["id"])

    def test_register_wrong_discipline(self):
        exam = self._exam()
        s = self._ready_student(discipline="judo")
        with self.assertRaises(ConflictError):
            self.svc.register_for_grading(exam["id"], s["id"])

    def test_register_target_rank_mismatch(self):
        exam = self._exam(target_rank="green")
        s = self._ready_student()
        with self.assertRaises(ConflictError):
            self.svc.register_for_grading(exam["id"], s["id"])

    def test_register_expired_waiver(self):
        exam = self._exam()
        s = self._ready_student(waiver_expires_on="2026-02-15")
        with self.assertRaises(ConflictError):
            self.svc.register_for_grading(exam["id"], s["id"])

    def test_register_twice_blocked(self):
        exam = self._exam()
        s = self._ready_student()
        self.svc.register_for_grading(exam["id"], s["id"])
        with self.assertRaises(ConflictError):
            self.svc.register_for_grading(exam["id"], s["id"])

    def test_exam_capacity(self):
        exam = self._exam(capacity=1)
        self.svc.register_for_grading(exam["id"],
                                      self._ready_student()["id"])
        with self.assertRaises(ConflictError):
            self.svc.register_for_grading(exam["id"],
                                          self._ready_student()["id"])

    def _pay_fee_and_reach_exam_day(self, entry):
        # Results need the fee paid and the exam day reached.
        self.svc.record_payment(entry["invoice_id"], 4000)
        self.svc._clock = lambda: datetime(2026, 3, 1, 12, 0)

    def test_pass_promotes_rank_and_certificate(self):
        exam = self._exam()
        s = self._ready_student()
        entry = self.svc.register_for_grading(exam["id"], s["id"])
        self._pay_fee_and_reach_exam_day(entry)
        result = self.svc.record_grading_result(
            entry["id"], True, on_date="2026-03-01")
        self.assertEqual(result["status"], "passed")
        self.assertTrue(result["certificate_no"].startswith("CERT-"))
        student = self.svc.get_student(s["id"])
        self.assertEqual(student["rank"], "yellow")
        self.assertEqual(student["last_grading_on"], "2026-03-01")

    def test_fail_keeps_rank(self):
        exam = self._exam()
        s = self._ready_student()
        entry = self.svc.register_for_grading(exam["id"], s["id"])
        self._pay_fee_and_reach_exam_day(entry)
        result = self.svc.record_grading_result(entry["id"], False)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["certificate_no"], "")
        self.assertEqual(self.svc.get_student(s["id"])["rank"], "white")

    def test_result_twice_blocked(self):
        exam = self._exam()
        s = self._ready_student()
        entry = self.svc.register_for_grading(exam["id"], s["id"])
        self._pay_fee_and_reach_exam_day(entry)
        self.svc.record_grading_result(entry["id"], True)
        with self.assertRaises(ConflictError):
            self.svc.record_grading_result(entry["id"], True)

    def test_result_passed_must_be_bool(self):
        exam = self._exam()
        s = self._ready_student()
        entry = self.svc.register_for_grading(exam["id"], s["id"])
        with self.assertRaises(ValidationError):
            self.svc.record_grading_result(entry["id"], "yes")

    def test_top_rank_cannot_grade(self):
        exam = self._exam()
        s = self._ready_student(rank="black-5dan")
        with self.assertRaises(ConflictError):
            self.svc.register_for_grading(exam["id"], s["id"])


class TestIncidents(DojoTestCase):
    def test_log_incident(self):
        s = self.student()
        sess = self.session()
        incident = self.svc.log_incident(
            "Twisted ankle during drills", student_id=s["id"],
            session_id=sess["id"], severity="moderate",
            action_taken="Ice applied, guardian called",
            reported_by="Akira")
        self.assertEqual(incident["severity"], "moderate")

    def test_log_incident_bad_severity(self):
        with self.assertRaises(ValidationError):
            self.svc.log_incident("X", severity="catastrophic")

    def test_log_incident_empty_description(self):
        with self.assertRaises(ValidationError):
            self.svc.log_incident("")

    def test_list_incidents_filter(self):
        s = self.student()
        self.svc.log_incident("Bruise", student_id=s["id"])
        self.svc.log_incident("Cut", severity="serious")
        self.assertEqual(len(self.svc.list_incidents(
            student_id=s["id"])), 1)
        self.assertEqual(len(self.svc.list_incidents(
            severity="serious")), 1)


if __name__ == "__main__":
    unittest.main()
