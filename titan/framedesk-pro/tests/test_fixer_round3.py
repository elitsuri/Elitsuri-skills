"""Regression tests for fixer round 3: padded retired identifiers.

Retired-identifier normalisation was case-fold only, so a padded
value (" inv-000001 ", " frm-000001 ", " promo9 ") evaded the
live-clash check, is_retired, duplicate detection and the
sequence high-water merge, allowing identifier reuse. The same
padding evasion applied to the other unique identities
(artwork tag, service code, SKU, customer/staff email).
"""
import copy
import json

from helpers import FrameTestCase
from framedesk.errors import FrameDeskError
from framedesk.io_csv import backup, restore
from framedesk.services import FrameService


class Round3Case(FrameTestCase):
    def setUp(self):
        super().setUp()
        self.catalog()
        self.items = self.materials()

    def data(self):
        return json.loads(json.dumps(backup(self.service)))

    def restore_fresh(self, data):
        other = FrameService(":memory:", clock=self.clock)
        try:
            restore(other, copy.deepcopy(data))
        except Exception:
            other.close()
            raise
        return other

    def assert_restore_fails(self, data):
        other = FrameService(":memory:", clock=self.clock)
        try:
            with self.assertRaises(FrameDeskError):
                restore(other, copy.deepcopy(data))
        finally:
            other.close()

    @staticmethod
    def zero_counter(data, name):
        for counter in data["tables"]["counters"]:
            if counter["name"] == name:
                counter["value"] = 0

    @staticmethod
    def add_retired(data, kind, value, row_id=999):
        data["tables"]["retired_identifiers"].append(
            {"id": row_id, "kind": kind, "value": value})


class PaddedRetiredReuseTests(Round3Case):
    def test_padded_retired_invoice_not_reissued(self):
        s = self.service
        job = self.job(items=self.items)
        invoice = s.issue_invoice(job_id=job["id"])
        self.assertEqual(invoice["number"], "INV-000001")
        data = self.data()
        data["tables"]["invoices"] = []
        data["tables"]["invoice_lines"] = []
        self.zero_counter(data, "invoice")
        self.add_retired(data, "invoice", " inv-000001 ")
        other = self.restore_fresh(data)
        try:
            # Canonicalised on restore: padding is gone.
            values = [r["value"] for r in
                      other.store.all("retired_identifiers")]
            self.assertIn("inv-000001", values)
            self.assertTrue(other.store.is_retired(
                "invoice", "INV-000001"))
            issued = other.issue_invoice(job_id=job["id"])
            self.assertEqual(issued["number"], "INV-000002")
        finally:
            other.close()

    def test_padded_retired_ticket_not_reissued(self):
        s = self.service
        customer = self.customer()
        artwork = self.artwork(customer["id"])
        job = self.job(customer=customer, artwork=artwork,
                       items=self.items)
        self.assertEqual(job["ticket_number"], "FRM-000001")
        data = self.data()
        data["tables"]["jobs"] = []
        data["tables"]["job_lines"] = []
        self.zero_counter(data, "ticket")
        self.add_retired(data, "ticket", " frm-000001 ")
        other = self.restore_fresh(data)
        try:
            self.assertTrue(other.store.is_retired(
                "ticket", "FRM-000001"))
            created = other.create_job(
                customer["id"], artwork["id"], "custom_frame",
                [{"service_code": "FRAME"}],
                mat_border_mm=60, moulding_width_mm=30)
            self.assertEqual(created["ticket_number"],
                             "FRM-000002")
        finally:
            other.close()

    def test_padded_retired_artwork_tag_not_reissued(self):
        customer = self.customer()
        artwork = self.artwork(customer["id"])
        self.assertEqual(artwork["tag_code"], "ART-000001")
        data = self.data()
        data["tables"]["artworks"] = []
        self.zero_counter(data, "artwork_tag")
        self.add_retired(data, "artwork_tag", " art-000001 ")
        other = self.restore_fresh(data)
        try:
            created = other.add_artwork(
                customer_id=customer["id"], title="Next",
                width_mm=400, height_mm=300)
            self.assertEqual(created["tag_code"], "ART-000002")
        finally:
            other.close()

    def test_padded_retired_gift_code_not_reusable(self):
        data = self.data()
        self.zero_counter(data, "gift_card")
        self.add_retired(data, "gift_card", " promo9 ")
        self.add_retired(data, "gift_card", " gc-000001 ",
                         row_id=998)
        other = self.restore_fresh(data)
        try:
            self.assertTrue(other.store.is_retired(
                "gift_card", "PROMO9"))
            self.assertFails(other.issue_gift_card, 1000,
                             code="PROMO9")
            self.assertFails(other.issue_gift_card, 1000,
                             code=" Promo9 ")
            card = other.issue_gift_card(1000)
            self.assertEqual(card["code"], "GC-000002")
        finally:
            other.close()

    def test_retire_and_is_retired_strip_padding(self):
        store = self.service.store
        with store.transaction():
            store.retire_identifier("gift_card", " Promo9 ")
            store.retire_identifier("gift_card", "PROMO9")
        rows = store.all("retired_identifiers")
        self.assertEqual([r["value"] for r in rows], ["Promo9"])
        self.assertTrue(store.is_retired("gift_card", "promo9"))
        self.assertTrue(store.is_retired("gift_card",
                                         " PROMO9 "))


class PaddedClashAndDuplicateTests(Round3Case):
    def test_padded_retired_clash_with_live_invoice(self):
        job = self.job(items=self.items)
        self.service.issue_invoice(job_id=job["id"])
        data = self.data()
        self.add_retired(data, "invoice", " inv-000001 ")
        self.assert_restore_fails(data)

    def test_padded_retired_clash_with_live_gift_code(self):
        self.service.issue_gift_card(5000, code="PROMO9")
        data = self.data()
        self.add_retired(data, "gift_card", " promo9 ")
        self.assert_restore_fails(data)

    def test_clean_retired_clash_with_padded_live_gift(self):
        self.service.issue_gift_card(5000, code="PROMO9")
        data = self.data()
        data["tables"]["gift_cards"][0]["code"] = " promo9 "
        for payment in data["tables"]["payments"]:
            if payment["reference"] == "PROMO9":
                payment["reference"] = " promo9 "
        self.add_retired(data, "gift_card", "PROMO9")
        self.assert_restore_fails(data)

    def test_duplicate_padded_retired_rejected(self):
        data = self.data()
        self.add_retired(data, "invoice", "INV-000009")
        self.add_retired(data, "invoice", " inv-000009 ",
                         row_id=998)
        self.assert_restore_fails(data)

    def test_same_value_different_kind_is_not_duplicate(self):
        data = self.data()
        self.add_retired(data, "invoice", "INV-000009")
        self.add_retired(data, "ticket", " inv-000009 ",
                         row_id=998)
        other = self.restore_fresh(data)
        other.close()

    def test_restore_canonicalises_preexisting_retired(self):
        # Twins differing only by padding/case already sitting
        # in the target database collapse to one stripped row,
        # and the next backup still restores.
        target = FrameService(":memory:", clock=self.clock)
        try:
            target.store._conn.execute(
                "INSERT INTO retired_identifiers(kind, value) "
                "VALUES ('invoice', ' inv-000001 ')")
            target.store._conn.execute(
                "INSERT INTO retired_identifiers(kind, value) "
                "VALUES ('invoice', 'INV-000001')")
            restore(target, self.data())
            rows = [r for r in
                    target.store.all("retired_identifiers")
                    if r["kind"] == "invoice"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["value"].strip(),
                             rows[0]["value"])
            other = self.restore_fresh(
                json.loads(json.dumps(backup(target))))
            other.close()
        finally:
            target.close()


class OtherIdentifierPaddingTests(Round3Case):
    def test_padded_unique_duplicates_rejected_in_backup(self):
        s = self.service
        customer = self.customer()
        artwork = self.artwork(customer["id"])
        job = self.job(customer=customer, artwork=artwork,
                       items=self.items)
        s.issue_invoice(job_id=job["id"])
        s.issue_gift_card(5000, code="PROMO9")
        base = self.data()
        clones = (
            ("service_catalog", "code", " frame "),
            ("inventory_items", "sku", " mould-oak-30 "),
            ("artworks", "tag_code", " art-000001 "),
            ("jobs", "ticket_number", " frm-000001 "),
            ("invoices", "number", " inv-000001 "),
            ("gift_cards", "code", " promo9 "),
        )
        for table, column, padded in clones:
            data = copy.deepcopy(base)
            clone = dict(data["tables"][table][0])
            clone["id"] = 999
            clone[column] = padded
            data["tables"][table].append(clone)
            with self.subTest(table=table):
                self.assert_restore_fails(data)

    def test_padded_service_and_sku_block_reuse(self):
        data = self.data()
        for row in data["tables"]["service_catalog"]:
            if row["code"] == "FRAME":
                row["code"] = " frame "
        for row in data["tables"]["inventory_items"]:
            if row["sku"] == "MOULD-OAK-30":
                row["sku"] = " mould-oak-30 "
        other = self.restore_fresh(data)
        try:
            self.assertEqual(
                other.get_service_by_code("FRAME")["code"],
                " frame ")
            self.assertFails(other.add_service, "FRAME",
                             "Duplicate")
            self.assertEqual(
                other.get_inventory_by_sku("MOULD-OAK-30")["sku"],
                " mould-oak-30 ")
            self.assertFails(other.add_inventory_item,
                             "MOULD-OAK-30", "Duplicate")
        finally:
            other.close()

    def test_padded_customer_email_blocks_reuse(self):
        customer = self.customer()
        data = self.data()
        data["tables"]["customers"][0]["email"] = \
            f" {customer['email'].upper()} "
        other = self.restore_fresh(data)
        try:
            self.assertFails(
                other.add_customer, "Clone", phone="555-9999",
                email=customer["email"])
        finally:
            other.close()

    def test_padded_duplicate_emails_rejected_in_backup(self):
        self.customer()
        self.staff(email="framer@example.com")
        base = self.data()
        for table in ("customers", "staff"):
            data = copy.deepcopy(base)
            clone = dict(data["tables"][table][0])
            clone["id"] = 999
            clone["phone"] = "555-8888"
            clone["email"] = f" {clone['email'].upper()} "
            data["tables"][table].append(clone)
            with self.subTest(table=table):
                self.assert_restore_fails(data)


class CustomCodeSequenceTests(Round3Case):
    """Custom gift codes are not part of the GC sequence: their
    trailing digits must not advance the counter (PROMO9 once
    pushed the next auto code to GC-000010), while GC-shaped
    identifiers still raise the high-water mark."""

    def test_custom_codes_do_not_advance_gc_sequence(self):
        self.service.issue_gift_card(5000, code="SALE2026")
        data = self.data()
        self.zero_counter(data, "gift_card")
        self.add_retired(data, "gift_card", " promo99 ")
        other = self.restore_fresh(data)
        try:
            self.assertFails(other.issue_gift_card, 1000,
                             code="PROMO99")
            card = other.issue_gift_card(1000)
            self.assertEqual(card["code"], "GC-000001")
        finally:
            other.close()

    def test_gc_shaped_retired_still_raises_high_water(self):
        data = self.data()
        self.zero_counter(data, "gift_card")
        self.add_retired(data, "gift_card", " gc-000007 ")
        self.add_retired(data, "gift_card", " promo99 ",
                         row_id=998)
        other = self.restore_fresh(data)
        try:
            card = other.issue_gift_card(1000)
            self.assertEqual(card["code"], "GC-000008")
        finally:
            other.close()


class AutoGiftCodeSkipTests(Round3Case):
    """Auto-generated GC codes skip numbers taken by custom
    GC-shaped codes (live or retired) instead of failing."""

    def test_auto_code_skips_custom_gc_code(self):
        s = self.service
        s.issue_gift_card(1000, code="GC-000001")
        self.assertEqual(s.issue_gift_card(1000)["code"],
                         "GC-000002")

    def test_auto_code_skips_ahead_custom_gc_code(self):
        s = self.service
        s.issue_gift_card(1000, code="gc-000002")
        self.assertEqual(s.issue_gift_card(1000)["code"],
                         "GC-000001")
        self.assertEqual(s.issue_gift_card(1000)["code"],
                         "GC-000003")

    def test_auto_code_skips_retired_gc_code(self):
        s = self.service
        card = s.issue_gift_card(1000, code="GC-000001")
        s.cancel_gift_card(card["id"])
        self.assertEqual(s.issue_gift_card(1000)["code"],
                         "GC-000002")
        # Explicit reuse of the retired code still conflicts.
        self.assertFails(s.issue_gift_card, 1000,
                         code="GC-000001")


if __name__ == "__main__":
    import unittest
    unittest.main()
