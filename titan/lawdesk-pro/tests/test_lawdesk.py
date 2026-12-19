import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lawdesk import domain as d
from lawdesk import io_csv
from lawdesk.demo import seed_demo
from lawdesk.errors import ConflictError, NotFoundError, StateError, ValidationError
from lawdesk.services import LawDesk
from lawdesk.store import Store


def fresh():
    return LawDesk(Store(":memory:"))


class DomainTests(unittest.TestCase):
    def test_parse_shekels(self):
        self.assertEqual(d.parse_shekels_to_cents("1234.56"), 123456)
        self.assertEqual(d.parse_shekels_to_cents("1,000"), 100000)
        self.assertEqual(d.parse_shekels_to_cents("0.5"), 50)
        self.assertEqual(d.parse_shekels_to_cents("₪99.90"), 9990)

    def test_parse_shekels_rejects(self):
        for bad in ("", "abc", "-5", "1.234", "0", "1e3", None):
            with self.assertRaises(ValidationError):
                d.parse_shekels_to_cents(bad)

    def test_format_shekels(self):
        self.assertEqual(d.format_shekels(123456), "1,234.56 ₪")
        self.assertEqual(d.format_shekels(-500), "-5.00 ₪")
        self.assertEqual(d.format_shekels(0), "0.00 ₪")

    def test_vat_half_up(self):
        self.assertEqual(d.vat_on(10000), 1800)
        self.assertEqual(d.vat_on(25), 5)  # 4.5 -> 5
        self.assertEqual(d.vat_on(10000, 0), 0)
        with self.assertRaises(ValidationError):
            d.vat_on(100, 101)

    def test_time_charge(self):
        self.assertEqual(d.time_charge_cents(60, 45000), 45000)
        self.assertEqual(d.time_charge_cents(30, 45000), 22500)
        self.assertEqual(d.time_charge_cents(1, 6000), 100)
        with self.assertRaises(ValidationError):
            d.time_charge_cents(0, 45000)
        with self.assertRaises(ValidationError):
            d.time_charge_cents(True, 45000)

    def test_dates(self):
        self.assertEqual(d.parse_date("2026-12-19"), date(2026, 12, 19))
        with self.assertRaises(ValidationError):
            d.parse_date("19/12/2026")
        self.assertEqual(d.parse_datetime("2026-12-19 09:30").hour, 9)
        with self.assertRaises(ValidationError):
            d.parse_datetime("tomorrow")

    def test_validation(self):
        with self.assertRaises(ValidationError):
            d.validate_email("not-an-email")
        with self.assertRaises(ValidationError):
            d.validate_phone("call me!")
        with self.assertRaises(ValidationError):
            d.clean_text("", "name", required=True)
        with self.assertRaises(ValidationError):
            d.validate_cents(True, "amount")
        with self.assertRaises(ValidationError):
            d.validate_cents(10**14, "amount")


class ClientMatterTests(unittest.TestCase):
    def setUp(self):
        self.svc = fresh()

    def test_add_and_list_client(self):
        cid = self.svc.add_client("דנה לוי", phone="050-1234567",
                                  email="dana@example.com")
        self.assertEqual(self.svc.get_client(cid)["name"], "דנה לוי")
        self.assertEqual(len(self.svc.list_clients("דנה")), 1)
        self.assertEqual(len(self.svc.list_clients("אין")), 0)

    def test_duplicate_id_number(self):
        self.svc.add_client("א", id_number="123")
        with self.assertRaises(ConflictError):
            self.svc.add_client("ב", id_number="123")

    def test_missing_client(self):
        with self.assertRaises(NotFoundError):
            self.svc.get_client(999)
        with self.assertRaises(NotFoundError):
            self.svc.add_matter(999, "תיק")

    def test_conflict_check(self):
        cid = self.svc.add_client("דנה לוי")
        mid = self.svc.add_matter(cid, "תיק", opposing_party="יוסי כהן")
        self.assertEqual(self.svc.conflict_check("  יוסי   כהן ")[0]["type"],
                         "opposing_party")
        self.assertEqual(self.svc.conflict_check("דנה לוי")[0]["type"],
                         "existing_client")
        self.assertEqual(self.svc.conflict_check("אדם אחר"), [])
        self.assertEqual(mid, 1)

    def test_matter_lifecycle(self):
        cid = self.svc.add_client("א")
        mid = self.svc.add_matter(cid, "תיק", area="family")
        self.assertEqual(self.svc.get_matter(mid)["status"], "open")
        self.svc.set_matter_status(mid, "active")
        self.svc.add_deadline(mid, "דיון", "2030-01-01T09:00", kind="hearing")
        with self.assertRaises(StateError):
            self.svc.set_matter_status(mid, "archived")
        self.svc.set_deadline_status(1, "done")
        with self.assertRaises(StateError):
            self.svc.set_matter_status(mid, "archived")  # must close first
        self.svc.set_matter_status(mid, "closed")
        self.svc.set_matter_status(mid, "archived")
        with self.assertRaises(StateError):
            self.svc.set_matter_status(mid, "active")
        with self.assertRaises(StateError):
            self.svc.add_deadline(mid, "x", "2030-01-02T09:00")
        with self.assertRaises(StateError):
            self.svc.log_time(mid, 30)

    def test_invalid_area_status(self):
        cid = self.svc.add_client("א")
        with self.assertRaises(ValidationError):
            self.svc.add_matter(cid, "תיק", area="space")
        mid = self.svc.add_matter(cid, "תיק")
        with self.assertRaises(ValidationError):
            self.svc.set_matter_status(mid, "pending")


class DeadlineTests(unittest.TestCase):
    def setUp(self):
        self.svc = fresh()
        self.cid = self.svc.add_client("א")
        self.mid = self.svc.add_matter(self.cid, "תיק", attorney="עו\"ד א")

    def test_hearing_conflict_same_attorney(self):
        self.svc.add_deadline(self.mid, "דיון 1", "2030-01-01T09:00",
                              kind="hearing", duration_minutes=120)
        with self.assertRaises(ConflictError):
            self.svc.add_deadline(self.mid, "דיון 2", "2030-01-01T10:00",
                                  kind="hearing", duration_minutes=60)
        # back-to-back is fine, non-hearing overlap is fine
        self.svc.add_deadline(self.mid, "דיון 3", "2030-01-01T11:00",
                              kind="hearing", duration_minutes=60)
        self.svc.add_deadline(self.mid, "הגשה", "2030-01-01T09:30",
                              kind="filing")

    def test_hearing_no_conflict_other_attorney(self):
        other = self.svc.add_matter(self.cid, "תיק 2", attorney="עו\"ד ב")
        self.svc.add_deadline(self.mid, "דיון", "2030-01-01T09:00",
                              kind="hearing", duration_minutes=120)
        self.svc.add_deadline(other, "דיון", "2030-01-01T09:30",
                              kind="hearing", duration_minutes=60)

    def test_upcoming_and_overdue(self):
        today = date.today()
        self.svc.add_deadline(self.mid, "מחר", f"{today + timedelta(days=1)}T09:00")
        self.svc.add_deadline(self.mid, "אתמול", f"{today - timedelta(days=1)}T09:00")
        self.svc.add_deadline(self.mid, "רחוק", f"{today + timedelta(days=60)}T09:00")
        self.assertEqual(len(self.svc.upcoming_deadlines(7, today)), 1)
        self.assertEqual(len(self.svc.overdue_deadlines()), 1)
        self.svc.set_deadline_status(2, "done")
        self.assertEqual(len(self.svc.overdue_deadlines()), 0)

    def test_deadline_validation(self):
        with self.assertRaises(ValidationError):
            self.svc.add_deadline(self.mid, "x", "not-a-date")
        with self.assertRaises(ValidationError):
            self.svc.add_deadline(self.mid, "x", "2030-01-01T09:00",
                                  duration_minutes=0)
        with self.assertRaises(NotFoundError):
            self.svc.set_deadline_status(999, "done")


class BillingTests(unittest.TestCase):
    def setUp(self):
        self.svc = fresh()
        self.cid = self.svc.add_client("א")
        self.mid = self.svc.add_matter(self.cid, "תיק",
                                       hourly_rate_cents=45000)

    def test_bill_time_with_vat(self):
        self.svc.log_time(self.mid, 90, "פגישה")
        self.svc.log_time(self.mid, 30, "טלפון")
        self.svc.log_time(self.mid, 60, "פנימי", billable=False)
        pending = self.svc.unbilled_time(self.mid)
        self.assertEqual(pending["minutes"], 120)
        self.assertEqual(pending["amount_cents"], 90000)
        charge = self.svc.bill_time(self.mid)
        self.assertEqual(charge["net_cents"], 90000)
        self.assertEqual(charge["vat_cents"], 16200)
        self.assertEqual(charge["total_cents"], 106200)
        self.assertEqual(self.svc.unbilled_time(self.mid)["minutes"], 0)
        with self.assertRaises(StateError):
            self.svc.bill_time(self.mid)

    def test_bill_time_no_rate(self):
        mid = self.svc.add_matter(self.cid, "בלי תעריף")
        self.svc.log_time(mid, 60)
        with self.assertRaises(StateError):
            self.svc.bill_time(mid)

    def test_void_charge_restores_time(self):
        self.svc.log_time(self.mid, 60)
        charge = self.svc.bill_time(self.mid)
        self.svc.void_charge(charge["id"])
        self.assertEqual(self.svc.unbilled_time(self.mid)["minutes"], 60)
        self.assertEqual(self.svc.matter_balance(self.mid)["balance_cents"], 0)
        with self.assertRaises(StateError):
            self.svc.void_charge(charge["id"])

    def test_balance_and_arrears(self):
        self.svc.add_charge(self.mid, 100000, kind="retainer")
        self.svc.add_payment(self.mid, 50000)
        balance = self.svc.matter_balance(self.mid)
        self.assertEqual(balance["charged_cents"], 118000)
        self.assertEqual(balance["balance_cents"], 68000)
        arrears = self.svc.arrears()
        self.assertEqual(len(arrears), 1)
        self.svc.add_payment(self.mid, 68000)
        self.assertEqual(self.svc.arrears(), [])

    def test_overpayment_negative_balance_not_arrears(self):
        self.svc.add_charge(self.mid, 10000)
        self.svc.add_payment(self.mid, 50000)
        self.assertLess(self.svc.matter_balance(self.mid)["balance_cents"], 0)
        self.assertEqual(self.svc.arrears(), [])


class TrustTests(unittest.TestCase):
    def setUp(self):
        self.svc = fresh()
        self.cid = self.svc.add_client("א")
        self.mid = self.svc.add_matter(self.cid, "תיק")

    def test_trust_flow(self):
        self.svc.add_trust_entry(self.cid, "deposit", 500000,
                                 matter_id=self.mid)
        self.svc.add_trust_entry(self.cid, "fee_transfer", 100000, matter_id=self.mid)
        self.assertEqual(self.svc.trust_balance(self.cid), 400000)
        statement = self.svc.trust_statement(self.cid)
        self.assertEqual(statement[-1]["running_balance_cents"], 400000)

    def test_trust_cannot_go_negative(self):
        self.svc.add_trust_entry(self.cid, "deposit", 10000)
        with self.assertRaises(StateError):
            self.svc.add_trust_entry(self.cid, "withdrawal", 10001)
        self.assertEqual(self.svc.trust_balance(self.cid), 10000)

    def test_trust_matter_wrong_client(self):
        other = self.svc.add_client("ב")
        with self.assertRaises(ValidationError):
            self.svc.add_trust_entry(other, "deposit", 1000,
                                     matter_id=self.mid)


class CsvDemoDashboardTests(unittest.TestCase):
    def test_csv_roundtrip_and_formula_guard(self):
        svc = fresh()
        svc.add_client("=SUM(A1:A2)", notes="@evil")
        text = io_csv.export_csv(svc.list_clients(), io_csv.CLIENT_FIELDS)
        self.assertIn("'=SUM", text)
        self.assertIn("'@evil", text)
        result = io_csv.import_clients(
            svc, "name,phone\nלקוח חדש,050-1111111\n,050\n")
        self.assertEqual(len(result["created_ids"]), 1)
        self.assertEqual(len(result["errors"]), 1)

    def test_csv_bad_header(self):
        with self.assertRaises(ValidationError):
            io_csv.import_clients(fresh(), "foo,bar\n1,2\n")

    def test_demo_and_dashboard(self):
        svc = fresh()
        self.assertTrue(seed_demo(svc)["seeded"])
        self.assertFalse(seed_demo(svc)["seeded"])
        dash = svc.dashboard()
        self.assertEqual(dash["clients"], 2)
        self.assertEqual(dash["open_matters"], 2)
        self.assertEqual(dash["trust_total_cents"], 500000)
        self.assertGreater(dash["arrears_cents"], 0)
        self.assertEqual(dash["unbilled_minutes"], 195)


if __name__ == "__main__":
    unittest.main()
