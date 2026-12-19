"""Regression tests for the independent-review findings."""
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lawdesk import io_csv
from lawdesk.errors import ConflictError, StateError, ValidationError
from lawdesk.services import LawDesk
from lawdesk.store import Store


def fresh():
    return LawDesk(Store(":memory:"))


class RaceTests(unittest.TestCase):
    def test_concurrent_trust_withdrawals_never_negative(self):
        svc = fresh()
        cid = svc.add_client("א")
        svc.add_trust_entry(cid, "deposit", 10000)
        results = []

        def withdraw():
            try:
                svc.add_trust_entry(cid, "withdrawal", 10000)
                results.append("ok")
            except StateError:
                results.append("rejected")

        threads = [threading.Thread(target=withdraw) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results.count("ok"), 1)
        self.assertEqual(svc.trust_balance(cid), 0)

    def test_concurrent_bill_time_single_charge(self):
        svc = fresh()
        cid = svc.add_client("א")
        mid = svc.add_matter(cid, "תיק", hourly_rate_cents=60000)
        svc.log_time(mid, 60)
        results = []

        def bill():
            try:
                svc.bill_time(mid)
                results.append("ok")
            except StateError:
                results.append("rejected")

        threads = [threading.Thread(target=bill) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results.count("ok"), 1)
        self.assertEqual(svc.matter_balance(mid)["charged_cents"], 70800)


class HearingBypassTests(unittest.TestCase):
    def test_attorney_case_and_spacing_normalized(self):
        svc = fresh()
        cid = svc.add_client("א")
        m1 = svc.add_matter(cid, "תיק 1", attorney="Adv. Cohen")
        m2 = svc.add_matter(cid, "תיק 2", attorney="  adv.   cohen ")
        svc.add_deadline(m1, "דיון", "2030-01-01T09:00", kind="hearing",
                         duration_minutes=120)
        with self.assertRaises(ConflictError):
            svc.add_deadline(m2, "דיון", "2030-01-01T10:00", kind="hearing")

    def test_resurrected_hearing_rechecked(self):
        svc = fresh()
        cid = svc.add_client("א")
        mid = svc.add_matter(cid, "תיק", attorney="עו\"ד א")
        first = svc.add_deadline(mid, "דיון 1", "2030-01-01T09:00",
                                 kind="hearing", duration_minutes=120)
        svc.set_deadline_status(first, "done")
        svc.add_deadline(mid, "דיון 2", "2030-01-01T10:00", kind="hearing")
        with self.assertRaises(ConflictError):
            svc.set_deadline_status(first, "pending")


class StateAndTrustTests(unittest.TestCase):
    def test_archived_matter_rejects_money(self):
        svc = fresh()
        cid = svc.add_client("א")
        mid = svc.add_matter(cid, "תיק")
        svc.set_matter_status(mid, "closed")
        svc.set_matter_status(mid, "archived")
        with self.assertRaises(StateError):
            svc.add_charge(mid, 10000)
        with self.assertRaises(StateError):
            svc.add_payment(mid, 10000)

    def test_void_paid_charge_needs_force(self):
        svc = fresh()
        cid = svc.add_client("א")
        mid = svc.add_matter(cid, "תיק")
        charge = svc.add_charge(mid, 10000)
        svc.add_payment(mid, 11800)
        with self.assertRaises(StateError):
            svc.void_charge(charge["id"])
        svc.void_charge(charge["id"], force=True)

    def test_trust_per_matter_and_backdating(self):
        svc = fresh()
        cid = svc.add_client("א")
        m1 = svc.add_matter(cid, "תיק 1")
        m2 = svc.add_matter(cid, "תיק 2")
        svc.add_trust_entry(cid, "deposit", 100000, matter_id=m1,
                            entry_on="2026-01-10")
        with self.assertRaises(StateError):
            svc.add_trust_entry(cid, "withdrawal", 50000, matter_id=m2)
        with self.assertRaises(StateError):
            svc.add_trust_entry(cid, "withdrawal", 50000,
                                entry_on="2026-01-01")

    def test_fee_transfer_records_payment(self):
        svc = fresh()
        cid = svc.add_client("א")
        mid = svc.add_matter(cid, "תיק")
        svc.add_charge(mid, 100000)
        svc.add_trust_entry(cid, "deposit", 200000, matter_id=mid)
        svc.add_trust_entry(cid, "fee_transfer", 118000, matter_id=mid)
        self.assertEqual(svc.matter_balance(mid)["balance_cents"], 0)
        self.assertEqual(svc.trust_balance(cid), 82000)

    def test_court_fee_no_vat_by_default(self):
        svc = fresh()
        cid = svc.add_client("א")
        mid = svc.add_matter(cid, "תיק")
        charge = svc.add_charge(mid, 50000, kind="court_fee")
        self.assertEqual(charge["vat_cents"], 0)

    def test_huge_unbilled_time_still_bills(self):
        svc = fresh()
        cid = svc.add_client("א")
        mid = svc.add_matter(cid, "תיק", hourly_rate_cents=60000)
        for _ in range(50):
            svc.log_time(mid, 60 * 24)
        charge = svc.bill_time(mid)
        self.assertEqual(charge["net_cents"], 50 * 24 * 60000)


class CsvGuardTests(unittest.TestCase):
    def test_phone_plus_not_prefixed_and_bom(self):
        svc = fresh()
        svc.add_client("א", phone="+972-50-1234567")
        text = io_csv.export_csv(svc.list_clients(), io_csv.CLIENT_FIELDS)
        self.assertTrue(text.startswith("\ufeff"))
        self.assertIn("+972-50-1234567", text)
        self.assertNotIn("'+972", text)

    def test_leading_space_formula_prefixed(self):
        svc = fresh()
        svc.add_client("  =2+2")
        text = io_csv.export_csv(svc.list_clients(), io_csv.CLIENT_FIELDS)
        self.assertIn("'=2+2", text)


if __name__ == "__main__":
    unittest.main()


class Round2Tests(unittest.TestCase):
    def test_unallocated_deposit_can_pay_matter(self):
        svc = fresh()
        cid = svc.add_client("א")
        mid = svc.add_matter(cid, "תיק")
        svc.add_charge(mid, 100000)
        svc.add_trust_entry(cid, "deposit", 200000)  # no matter
        svc.add_trust_entry(cid, "fee_transfer", 118000, matter_id=mid)
        self.assertEqual(svc.matter_balance(mid)["balance_cents"], 0)

    def test_fee_transfer_requires_matter(self):
        svc = fresh()
        cid = svc.add_client("א")
        svc.add_trust_entry(cid, "deposit", 10000)
        with self.assertRaises(ValidationError):
            svc.add_trust_entry(cid, "fee_transfer", 5000)

    def test_attorney_punctuation_and_blank(self):
        svc = fresh()
        cid = svc.add_client("א")
        m1 = svc.add_matter(cid, "תיק 1", attorney='עו"ד כהן')
        m2 = svc.add_matter(cid, "תיק 2", attorney="עו״ד כהן")
        svc.add_deadline(m1, "דיון", "2030-01-01T09:00", kind="hearing",
                         duration_minutes=120)
        with self.assertRaises(ConflictError):
            svc.add_deadline(m2, "דיון", "2030-01-01T10:00", kind="hearing")
        m3 = svc.add_matter(cid, "תיק 3")
        m4 = svc.add_matter(cid, "תיק 4")
        svc.add_deadline(m3, "דיון", "2030-02-01T09:00", kind="hearing",
                         duration_minutes=120)
        with self.assertRaises(ConflictError):
            svc.add_deadline(m4, "דיון", "2030-02-01T10:00", kind="hearing")

    def test_archived_deadline_and_trust_blocked(self):
        svc = fresh()
        cid = svc.add_client("א")
        mid = svc.add_matter(cid, "תיק")
        did = svc.add_deadline(mid, "הגשה", "2030-01-01T09:00",
                               kind="filing")
        svc.set_deadline_status(did, "done")
        svc.set_matter_status(mid, "closed")
        svc.set_matter_status(mid, "archived")
        with self.assertRaises(StateError):
            svc.set_deadline_status(did, "pending")
        svc.add_trust_entry(cid, "deposit", 100000, matter_id=mid)
        with self.assertRaises(StateError):
            svc.add_trust_entry(cid, "fee_transfer", 10000, matter_id=mid)
