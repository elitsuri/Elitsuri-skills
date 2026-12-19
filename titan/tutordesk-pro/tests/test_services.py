"""בדיקות services: קונפליקט, השלמה+חבילה, KPI, overdue, reminders, seed."""
import unittest

from tutordesk import services
from tutordesk.errors import ConflictError, NotFoundError, ValidationError
from tutordesk.store import Store

AS_OF = "2026-12-19T08:00:00Z"


class ServicesBase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.student = self.store.add("students", {"name": "תלמיד בדיקה"})
        self.tutor = self.store.add("tutors", {"name": "מורה בדיקה"})

    def tearDown(self):
        self.store.close()

    def add_package(self, total=4, used=0, **kw):
        return self.store.add("packages", {
            "student_id": self.student["id"], "title": "חבילת בדיקה",
            "total_sessions": total, "used_sessions": used, **kw})

    def add_lesson(self, starts_at="2026-12-20T16:00:00Z", **kw):
        data = {"student_id": self.student["id"], "tutor_id": self.tutor["id"],
                "starts_at": starts_at}
        data.update(kw)
        return self.store.add("lessons", data)


class TestConflicts(ServicesBase):
    def test_overlap_detected_adjacency_is_not_conflict(self):
        self.add_lesson(duration_minutes=60)  # 16:00-17:00
        hits = services.find_conflicts(
            self.store, self.tutor["id"], "2026-12-20T16:30:00Z", 60)
        self.assertEqual(len(hits), 1)
        # צמוד בדיוק (17:00) — חלון חצי-פתוח, לא קונפליקט.
        self.assertEqual(services.find_conflicts(
            self.store, self.tutor["id"], "2026-12-20T17:00:00Z", 60), [])
        self.assertEqual(services.find_conflicts(
            self.store, self.tutor["id"], "2026-12-20T15:00:00Z", 60), [])

    def test_only_scheduled_same_tutor_and_exclude_self(self):
        lesson = self.add_lesson()
        other_tutor = self.store.add("tutors", {"name": "מורה אחר"})
        self.assertEqual(services.find_conflicts(
            self.store, other_tutor["id"], "2026-12-20T16:00:00Z", 60), [])
        self.assertEqual(services.find_conflicts(
            self.store, self.tutor["id"], "2026-12-20T16:00:00Z", 60,
            exclude_lesson_id=lesson["id"]), [])
        self.assertEqual(services.find_conflicts(
            self.store, None, "2026-12-20T16:00:00Z", 60), [])
        self.store.update("lessons", lesson["id"], {"status": "cancelled"})
        self.assertEqual(services.find_conflicts(
            self.store, self.tutor["id"], "2026-12-20T16:00:00Z", 60), [])

    def test_schedule_rejects_conflict_unless_allowed(self):
        self.add_lesson()
        with self.assertRaises(ConflictError):
            services.schedule_lesson(self.store, {
                "student_id": self.student["id"], "tutor_id": self.tutor["id"],
                "starts_at": "2026-12-20T16:15:00Z"})
        ok = services.schedule_lesson(self.store, {
            "student_id": self.student["id"], "tutor_id": self.tutor["id"],
            "starts_at": "2026-12-20T16:15:00Z"}, allow_conflict=True)
        self.assertEqual(ok["status"], "scheduled")

    def test_schedule_without_tutor_never_conflicts(self):
        self.add_lesson()
        ok = services.schedule_lesson(self.store, {
            "student_id": self.student["id"],
            "starts_at": "2026-12-20T16:00:00Z"})
        self.assertEqual(ok["duration_minutes"], 60)

    def test_schedule_validates_package(self):
        expired_pkg = self.add_package(status="expired")
        with self.assertRaises(ConflictError):
            services.schedule_lesson(self.store, {
                "student_id": self.student["id"], "package_id": expired_pkg["id"],
                "starts_at": "2026-12-20T16:00:00Z"})
        window_pkg = self.add_package(valid_from="2026-01-01",
                                      valid_until="2026-06-30")
        with self.assertRaises(ConflictError):  # אחרי תוקף
            services.schedule_lesson(self.store, {
                "student_id": self.student["id"], "package_id": window_pkg["id"],
                "starts_at": "2026-12-20T16:00:00Z"})
        full_pkg = self.add_package(total=1, used=1)
        with self.assertRaises(ConflictError):  # אין יתרה
            services.schedule_lesson(self.store, {
                "student_id": self.student["id"], "package_id": full_pkg["id"],
                "starts_at": "2026-12-20T16:00:00Z"})
        good_pkg = self.add_package(valid_from="2026-01-01",
                                    valid_until="2027-01-01")
        ok = services.schedule_lesson(self.store, {
            "student_id": self.student["id"], "package_id": good_pkg["id"],
            "starts_at": "2026-12-20T16:00:00Z"})
        self.assertEqual(ok["package_id"], good_pkg["id"])
        other = self.store.add("students", {"name": "תלמיד אחר"})
        with self.assertRaises(ValidationError):  # חבילה של תלמיד אחר
            services.schedule_lesson(self.store, {
                "student_id": other["id"], "package_id": good_pkg["id"],
                "starts_at": "2026-12-22T16:00:00Z"})


class TestCompleteAndCancel(ServicesBase):
    def test_complete_deducts_package_and_exhausts(self):
        pkg = self.add_package(total=2, used=1)
        lesson = self.add_lesson(package_id=pkg["id"])
        done = services.complete_lesson(self.store, lesson["id"],
                                        topic="שברים", homework="עמ׳ 5")
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["topic"], "שברים")
        after = self.store.get("packages", pkg["id"])
        self.assertEqual(after["used_sessions"], 2)
        self.assertEqual(after["status"], "exhausted")

    def test_complete_is_idempotent_no_double_deduction(self):
        pkg = self.add_package(total=4, used=0)
        lesson = self.add_lesson(package_id=pkg["id"])
        services.complete_lesson(self.store, lesson["id"])
        again = services.complete_lesson(self.store, lesson["id"])
        self.assertEqual(again["status"], "completed")
        self.assertEqual(self.store.get("packages", pkg["id"])["used_sessions"], 1)

    def test_complete_with_full_package_conflicts_and_writes_nothing(self):
        pkg = self.add_package(total=1, used=1)  # מלאה אך עדיין active
        lesson = self.add_lesson(package_id=pkg["id"])
        with self.assertRaises(ConflictError):
            services.complete_lesson(self.store, lesson["id"])
        self.assertEqual(self.store.get("lessons", lesson["id"])["status"],
                         "scheduled")
        self.assertEqual(self.store.get("packages", pkg["id"])["used_sessions"], 1)

    def test_complete_without_package_and_missing(self):
        lesson = self.add_lesson()
        self.assertEqual(
            services.complete_lesson(self.store, lesson["id"])["status"],
            "completed")
        with self.assertRaises(NotFoundError):
            services.complete_lesson(self.store, 9999)

    def test_cancel_rules(self):
        lesson = self.add_lesson()
        cancelled = services.cancel_lesson(self.store, lesson["id"],
                                           status="no_show")
        self.assertEqual(cancelled["status"], "no_show")
        with self.assertRaises(ValidationError):
            services.cancel_lesson(self.store, lesson["id"], status="completed")
        done = self.add_lesson(starts_at="2026-12-21T16:00:00Z")
        services.complete_lesson(self.store, done["id"])
        with self.assertRaises(ConflictError):
            services.cancel_lesson(self.store, done["id"])
        # אי אפשר להשלים שיעור שכבר בוטל
        with self.assertRaises(ConflictError):
            services.complete_lesson(self.store, lesson["id"])


class TestPackagesPayments(ServicesBase):
    def test_package_balance_and_expired_flag(self):
        pkg = self.add_package(total=4, used=1, valid_until="2000-01-01")
        balance = services.package_balance(self.store, pkg["id"])
        self.assertEqual(balance, {"total": 4, "used": 1, "remaining": 3,
                                   "status": "active", "expired": True})
        future = self.add_package(valid_until="2999-01-01")
        self.assertFalse(services.package_balance(self.store, future["id"])["expired"])
        no_date = self.add_package()
        self.assertFalse(services.package_balance(self.store, no_date["id"])["expired"])

    def test_record_payment(self):
        pay = self.store.add("payments", {
            "student_id": self.student["id"], "amount_agorot": 10000,
            "due_date": "2026-12-01"})
        paid = services.record_payment(self.store, pay["id"], method="העברה")
        self.assertEqual(paid["status"], "paid")
        self.assertEqual(paid["method"], "העברה")
        self.assertTrue(paid["paid_at"])
        # שוב — לא נשבר ולא משנה paid_at
        again = services.record_payment(self.store, pay["id"])
        self.assertEqual(again["paid_at"], paid["paid_at"])

    def test_overdue_boundary_and_statuses(self):
        def pay(amount, due, status="pending"):
            return self.store.add("payments", {
                "student_id": self.student["id"], "amount_agorot": amount,
                "due_date": due, "status": status})
        pay(100, "2026-12-18")                    # באיחור
        pay(200, "2026-12-19")                    # היום — לא באיחור
        pay(300, "2026-12-20")                    # עתידי
        pay(400, "2026-12-01", status="paid")     # שולם
        pay(500, "2026-12-10", status="partial")  # חלקי באיחור
        pay(600, "2026-12-01", status="cancelled")
        overdue = services.overdue_payments(self.store, as_of=AS_OF)
        self.assertEqual([p["amount_agorot"] for p in overdue], [500, 100])


class TestKpisUpcomingSummary(ServicesBase):
    def test_kpis_exact_on_empty_and_populated(self):
        empty = Store(":memory:")
        try:
            k = services.kpis(empty, as_of=AS_OF)
        finally:
            empty.close()
        self.assertEqual(k["completion_rate"], 0)
        self.assertEqual(k["revenue_paid_agorot"], 0)
        self.assertEqual(k["students_active"], 0)

        self.store.add("students", {"name": "מושהה", "status": "paused"})
        pkg = self.add_package(total=4, used=1)
        self.add_lesson(status="completed")
        self.add_lesson(starts_at="2026-12-20T18:00:00Z", status="no_show")
        self.add_lesson(starts_at="2026-12-21T16:00:00Z")  # scheduled
        self.store.add("payments", {"student_id": self.student["id"],
                                    "amount_agorot": 65000, "status": "paid",
                                    "paid_at": "2026-12-01T10:00:00Z"})
        self.store.add("payments", {"student_id": self.student["id"],
                                    "amount_agorot": 32500,
                                    "due_date": "2026-12-01"})  # overdue
        self.store.add("payments", {"student_id": self.student["id"],
                                    "amount_agorot": 10000,
                                    "due_date": "2027-01-01"})  # pending
        k = services.kpis(self.store, as_of=AS_OF)
        self.assertEqual(k["students_active"], 1)
        self.assertEqual(k["tutors_active"], 1)
        self.assertEqual(k["lessons_scheduled"], 1)
        self.assertEqual(k["lessons_completed"], 1)
        self.assertEqual(k["lessons_no_show"], 1)
        self.assertEqual(k["completion_rate"], 0.5)
        self.assertEqual(k["revenue_paid_agorot"], 65000)
        self.assertEqual(k["revenue_pending_agorot"], 42500)
        self.assertEqual(k["revenue_overdue_agorot"], 32500)
        self.assertEqual(k["packages_active"], 1)
        self.assertEqual(k["sessions_remaining"], 3)
        self.assertEqual(pkg["id"], pkg["id"])  # sanity

    def test_upcoming_window_sort_and_status(self):
        self.add_lesson(starts_at="2026-12-25T16:00:00Z")
        self.add_lesson(starts_at="2026-12-20T16:00:00Z")
        self.add_lesson(starts_at="2026-12-18T16:00:00Z")  # לפני החלון
        self.add_lesson(starts_at="2027-01-10T16:00:00Z")  # אחרי החלון
        self.add_lesson(starts_at="2026-12-21T16:00:00Z", status="cancelled")
        upcoming = services.upcoming_lessons(self.store, days=7, as_of=AS_OF)
        self.assertEqual([l["starts_at"] for l in upcoming],
                         ["2026-12-20T16:00:00Z", "2026-12-25T16:00:00Z"])
        with self.assertRaises(ValidationError):
            services.upcoming_lessons(self.store, days=-1, as_of=AS_OF)

    def test_student_summary_averages_only_real_scores(self):
        pkg = self.add_package(total=4, used=1)
        self.store.add("progress_notes", {
            "student_id": self.student["id"], "skill": "שברים", "score": 80})
        self.store.add("progress_notes", {
            "student_id": self.student["id"], "skill": "שברים", "score": 90})
        self.store.add("progress_notes", {
            "student_id": self.student["id"], "skill": "גאומטריה"})  # בלי ציון
        self.store.add("payments", {"student_id": self.student["id"],
                                    "amount_agorot": 5000})
        summary = services.student_summary(self.store, self.student["id"])
        self.assertEqual(summary["student"]["id"], self.student["id"])
        self.assertEqual(summary["progress_by_skill"], {"שברים": 85.0})
        self.assertEqual(summary["open_payments_agorot"], 5000)
        self.assertEqual(summary["packages"][0]["remaining"], 3)
        self.assertEqual(summary["packages"][0]["id"], pkg["id"])
        with self.assertRaises(NotFoundError):
            services.student_summary(self.store, 9999)


class TestRemindersAndSeed(ServicesBase):
    def test_reminder_drafts_opt_out_and_kinds(self):
        self.add_lesson(starts_at="2026-12-20T16:00:00Z", subject="מתמטיקה")
        self.store.add("payments", {"student_id": self.student["id"],
                                    "amount_agorot": 32500,
                                    "due_date": "2026-12-01"})
        drafts = services.reminder_drafts(self.store, days=2, as_of=AS_OF)
        kinds = {d["kind"] for d in drafts}
        self.assertEqual(kinds, {"upcoming_lesson", "overdue_payment"})
        for draft in drafts:
            self.assertEqual(draft["student_id"], self.student["id"])
            self.assertIn("הסרה", draft["text"])       # שורת יציאה
            self.assertIn("TutorDesk", draft["text"])  # חתימה בלבד
            self.assertIn("תלמיד בדיקה", draft["text"])
        payment_draft = next(d for d in drafts if d["kind"] == "overdue_payment")
        self.assertIn("325.00 ₪", payment_draft["text"])

    def test_reminders_empty_when_nothing_due(self):
        self.assertEqual(
            services.reminder_drafts(self.store, days=2, as_of=AS_OF), [])

    def test_seed_demo_marked_and_not_duplicated(self):
        store = Store(":memory:")
        try:
            created = services.seed_demo(store)
            self.assertGreater(created["students"], 0)
            self.assertGreater(created["lessons"], 0)
            counts_after_first = store.counts()
            second = services.seed_demo(store)
            self.assertTrue(all(v == 0 for v in second.values()))
            self.assertEqual(store.counts(), counts_after_first)
            for student in store.list("students"):
                self.assertTrue(student["name"].startswith("דמו —"))
            for tutor in store.list("tutors"):
                self.assertTrue(tutor["name"].startswith("דמו —"))
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
