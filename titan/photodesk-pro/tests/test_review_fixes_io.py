"""Regression tests for the independent review fixes owned by the
reports / CLI / CSV / backup / web side (C2 restore side, C3, C4,
M11, M12, M15 reports side, m1-m6)."""
import copy
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout

from helpers import (MONDAY, add_booking, add_client, add_package,
                     add_photographer, make_service, shoot_booking)
from photodesk import domain as d
from photodesk import io_csv
from photodesk.cli import main, seed_demo
from photodesk.errors import ConflictError, ValidationError
from photodesk.reports import Reports
from photodesk.web import _host_is_local, make_server


class DomainSettingsTests(unittest.TestCase):
    def test_invoice_counter_is_internal_default(self):
        self.assertEqual(d.DEFAULT_SETTINGS["invoice_counter"], "0")
        self.assertIn("invoice_counter", d.INTERNAL_SETTING_KEYS)
        svc = make_service()
        self.assertEqual(svc.settings()["invoice_counter"], "0")
        with self.assertRaises(ValidationError):
            svc.update_settings(invoice_counter="99")

    def test_parse_money_rejects_absurd_digit_length(self):
        with self.assertRaises(ValidationError):
            d.parse_money("9" * 5000)
        with self.assertRaises(ValidationError):
            d.parse_money("1" + "0" * 20)
        self.assertEqual(d.parse_money("1234.56"), 123456)


class SingleCountReportsTests(unittest.TestCase):
    """C3/M6: collected money counted once."""

    def setUp(self):
        self.svc = make_service()
        self.reports = Reports(self.svc)

    def test_gift_sale_and_redemption_counted_once(self):
        client = add_client(self.svc)
        package = add_package(self.svc)
        booking = add_booking(self.svc, client=client, package=package)
        card = self.svc.add_gift_card(10000, code="GC-1",
                                      client_id=client["id"])
        self.svc.redeem_gift_card(card["code"], 10000,
                                  booking_id=booking["id"])
        summary = self.reports.summary()
        self.assertEqual(summary["by_currency"]["USD"]["net_cents"],
                         10000)
        self.assertEqual(summary["net_collected_cents"], 10000)
        months = self.reports.revenue_by_month()
        self.assertEqual(sum(m["net_cents"] for m in months), 10000)
        profit = self.reports.profit()
        self.assertEqual(profit[0]["collected_cents"], 10000)
        # The redemption is not package revenue; the sale (no booking)
        # is the collected money.
        rows = self.reports.revenue_by_package()
        self.assertEqual(rows[0]["collected_cents"], 0)

    def test_invoice_and_schedule_counted_once(self):
        client = add_client(self.svc)
        booking = add_booking(self.svc, client=client, price_cents=35000)
        for payment in self.svc.list_payments(booking_id=booking["id"]):
            self.svc.record_payment(payment["id"])
        invoice = self.svc.create_invoice(
            client["id"],
            [{"description": "Session", "quantity": 1,
              "unit_cents": 35000}], booking_id=booking["id"])
        # Recording a second payment for the same money is rejected;
        # the invoice can still be marked paid as a document.
        with self.assertRaises(ConflictError):
            self.svc.set_invoice_status(invoice["id"], "paid")
        self.svc.set_invoice_status(invoice["id"], "paid",
                                    record_payment=False)
        self.assertEqual(self.reports.summary()["net_collected_cents"],
                         35000)
        months = self.reports.revenue_by_month()
        self.assertEqual(sum(m["net_cents"] for m in months), 35000)
        self.assertEqual(self.reports.profit()[0]["collected_cents"],
                         35000)
        rows = self.reports.revenue_by_photographer()
        self.assertEqual(rows[0]["collected_cents"], 35000)

    def test_invoice_without_booking_counts(self):
        client = add_client(self.svc)
        invoice = self.svc.create_invoice(
            client["id"],
            [{"description": "Prints", "quantity": 1,
              "unit_cents": 20000}])
        self.svc.set_invoice_status(invoice["id"], "paid")
        self.assertEqual(self.reports.summary()["net_collected_cents"],
                         20000)

    def test_tip_counts_and_refund_subtracts(self):
        booking = add_booking(self.svc, price_cents=35000)
        deposit = [p for p in self.svc.list_payments(
            booking_id=booking["id"]) if p["kind"] == "deposit"][0]
        self.svc.record_payment(deposit["id"])
        self.svc.add_tip(booking["id"], 5000)
        self.svc.add_refund(2000, booking_id=booking["id"])
        # 10500 deposit + 5000 tip - 2000 refund.
        self.assertEqual(self.reports.summary()["net_collected_cents"],
                         13500)

    def test_gift_liability(self):
        card = self.svc.add_gift_card(10000, code="GC-L")
        self.svc.redeem_gift_card(card["code"], 4000)
        liability = self.reports.summary()[
            "gift_card_liability_by_currency"]
        self.assertEqual(liability, {"USD": 6000})
        self.svc.void_gift_card(card["id"])
        liability = self.reports.summary()[
            "gift_card_liability_by_currency"]
        self.assertEqual(liability.get("USD", 0), 0)


class ConversionAndRevenueRowsTests(unittest.TestCase):
    """M12."""

    def setUp(self):
        self.svc = make_service()
        self.reports = Reports(self.svc)

    def test_no_show_counted_once(self):
        booking = add_booking(self.svc, price_cents=35000)
        self.svc.set_booking_status(booking["id"], "no-show")
        conversion = self.reports.conversion()
        self.assertEqual(conversion["converted"], 1)
        self.assertEqual(conversion["no_shows"], 1)
        self.assertEqual(conversion["denominators"]["decided"], 1)
        self.assertEqual(conversion["no_show_rate"], 1.0)
        self.assertEqual(conversion["conversion_rate"], 1.0)

    def test_cancelled_collected_money_in_revenue_rows(self):
        package = add_package(self.svc)
        booking = add_booking(self.svc, package=package)
        deposit = [p for p in self.svc.list_payments(
            booking_id=booking["id"]) if p["kind"] == "deposit"][0]
        self.svc.record_payment(deposit["id"])
        self.svc.cancel_booking(booking["id"], on_date="2026-12-21")
        rows = self.reports.revenue_by_package()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["collected_cents"], 10500)
        rows = self.reports.revenue_by_photographer()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["collected_cents"], 10500)

    def test_no_show_collected_money_in_revenue_rows(self):
        package = add_package(self.svc)
        booking = add_booking(self.svc, package=package)
        deposit = [p for p in self.svc.list_payments(
            booking_id=booking["id"]) if p["kind"] == "deposit"][0]
        self.svc.record_payment(deposit["id"])
        self.svc.set_booking_status(booking["id"], "no-show")
        rows = self.reports.revenue_by_package()
        self.assertEqual(rows[0]["collected_cents"], 10500)


class OutstandingOverdueTests(unittest.TestCase):
    """m5: fee rows on cancelled/no-show count in both figures;
    schedule rows on such bookings count in neither."""

    def setUp(self):
        self.svc = make_service()
        self.reports = Reports(self.svc)

    def _insert_due(self, booking, kind, amount, due="2026-12-01"):
        return self.svc.store.insert("payments", {
            "booking_id": booking["id"],
            "client_id": booking["client_id"], "order_id": None,
            "gift_card_id": None, "pack_id": None, "invoice_id": None,
            "kind": kind, "amount_cents": amount, "currency": "USD",
            "method": "card", "status": "due", "due_date": due,
            "paid_date": "", "notes": "", "created_at": ""})

    def test_fee_due_on_cancelled_counts_schedule_does_not(self):
        booking = add_booking(self.svc, price_cents=35000)
        self.svc.cancel_booking(booking["id"], on_date="2026-12-21")
        self._insert_due(booking, "deposit", 1111)
        self._insert_due(booking, "final", 2222)
        self._insert_due(booking, "fee", 3333)
        summary = self.reports.summary()
        self.assertEqual(summary["outstanding_cents"], 3333)
        self.assertEqual(summary["overdue_payments"], 1)
        overdue = self.reports.overdue()["payments"]
        self.assertEqual([p["kind"] for p in overdue], ["fee"])

    def test_no_show_fee_outstanding_and_overdue(self):
        booking = add_booking(self.svc, price_cents=35000)
        self.svc.set_booking_status(booking["id"], "no-show",
                                    on_date="2026-12-20")
        summary = self.reports.summary()
        self.assertEqual(summary["outstanding_cents"], 17500)
        self.assertEqual(summary["overdue_payments"], 1)


class UtilizationTests(unittest.TestCase):
    """m6."""

    def test_time_off_subtracted_from_denominator(self):
        svc = make_service()
        person = add_photographer(svc)
        svc.add_time_off(person["id"], MONDAY, MONDAY)
        result = Reports(svc).utilization(MONDAY, "2027-01-05")
        entry = result["photographers"][0]
        self.assertEqual(entry["working_minutes"], 720)

    def test_full_time_off_null_rate(self):
        svc = make_service()
        person = add_photographer(svc)
        svc.add_time_off(person["id"], MONDAY, "2027-01-10")
        result = Reports(svc).utilization(MONDAY, "2027-01-10")
        entry = result["photographers"][0]
        self.assertEqual(entry["working_minutes"], 0)
        self.assertIsNone(entry["utilization_rate"])


class CliCurrencyTests(unittest.TestCase):
    """C4: CLI money parses use the entity currency, not settings."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", self.db, *argv])
        self.assertEqual(code, 0, err.getvalue())
        return json.loads(out.getvalue())

    def test_jpy_package_and_addon_edit(self):
        package = self.run_cli("package-add", "JP", "--price", "10000",
                               "--currency", "JPY")
        self.assertEqual(package["price_cents"], 10000)
        edited = self.run_cli("package-edit", str(package["id"]),
                              "--price", "20000")
        self.assertEqual(edited["price_cents"], 20000)
        addon = self.run_cli("addon-add", str(package["id"]), "Extra",
                             "--price", "5000")
        self.assertEqual(addon["price_cents"], 5000)
        edited = self.run_cli("addon-edit", str(addon["id"]),
                              "--price", "6000")
        self.assertEqual(edited["price_cents"], 6000)

    def test_jpy_payment_refund_assignment_expense_invoice(self):
        client = self.run_cli("client-add", "Emma")
        person = self.run_cli("photographer-add", "Maya",
                              "--work-days", "0,1,2,3,4,5,6")
        second = self.run_cli("photographer-add", "Jonas",
                              "--work-days", "0,1,2,3,4,5,6")
        booking = self.run_cli(
            "booking-add", str(client["id"]), "--photographer",
            str(person["id"]), "--date", MONDAY, "--start", "10:00",
            "--status", "booked", "--price", "35000",
            "--currency", "JPY")
        self.assertEqual(booking["price_cents"], 35000)
        self.assertEqual(booking["deposit_cents"], 10500)
        payments = self.run_cli("payment-list", "--booking",
                                str(booking["id"]))
        deposit = [p for p in payments if p["kind"] == "deposit"][0]
        edited = self.run_cli("payment-edit", str(deposit["id"]),
                              "--amount", "5000")
        self.assertEqual(edited["amount_cents"], 5000)
        self.run_cli("payment-record", str(deposit["id"]))
        refund = self.run_cli("refund-add", "2000", "--booking",
                              str(booking["id"]))
        self.assertEqual(refund["amount_cents"], 2000)
        self.assertEqual(refund["currency"], "JPY")
        added = self.run_cli("payment-add", "7000", "--booking",
                             str(booking["id"]))
        self.assertEqual(added["amount_cents"], 7000)
        self.assertEqual(added["currency"], "JPY")
        assignment = self.run_cli(
            "staff-assign", str(booking["id"]), str(second["id"]),
            "--flat-fee", "10000")
        self.assertEqual(assignment["flat_fee_cents"], 10000)
        edited = self.run_cli("assignment-edit", str(assignment["id"]),
                              "--flat-fee", "12000",
                              "--hourly-rate", "3000")
        self.assertEqual(edited["flat_fee_cents"], 12000)
        self.assertEqual(edited["hourly_rate_cents"], 3000)
        expense = self.run_cli("expense-add", "lab", "10000",
                               "--currency", "JPY")
        self.assertEqual(expense["amount_cents"], 10000)
        edited = self.run_cli("expense-edit", str(expense["id"]),
                              "--amount", "20000")
        self.assertEqual(edited["amount_cents"], 20000)
        order = self.run_cli("order-add", str(client["id"]),
                             "--booking", str(booking["id"]),
                             "--unit-price", "8000",
                             "--lab-cost", "3000")
        self.assertEqual(order["unit_price_cents"], 8000)
        self.assertEqual(order["currency"], "JPY")
        edited = self.run_cli("order-edit", str(order["id"]),
                              "--unit-price", "9000")
        self.assertEqual(edited["unit_price_cents"], 9000)
        invoice = self.run_cli("invoice-create", str(client["id"]),
                               "--booking", str(booking["id"]),
                               "--line", "Session|1|35000")
        self.assertEqual(invoice["total_cents"], 35000)
        self.assertEqual(invoice["currency"], "JPY")


def rich_service():
    svc = make_service()
    client = add_client(svc)
    other = add_client(svc, "Other Person", email="other@example.com")
    person = add_photographer(svc)
    second = add_photographer(svc, "Jonas Weber",
                              email="jonas@example.com")
    package = add_package(svc)
    booking = add_booking(svc, client=client, photographer=person,
                          package=package)
    svc.assign_staff(booking["id"], second["id"], flat_fee_cents=10000)
    card = svc.add_gift_card(10000, code="GC-RICH",
                             client_id=client["id"])
    svc.redeem_gift_card(card["code"], 4000, booking_id=booking["id"])
    pack = svc.add_pack(client["id"], 4, price_cents=40000)
    svc.use_pack_credit(pack["id"], booking_id=booking["id"])
    invoice = svc.create_invoice(
        client["id"],
        [{"description": "Session", "quantity": 1,
          "unit_cents": 10000}], booking_id=booking["id"])
    svc.set_invoice_status(invoice["id"], "paid")
    for payment in svc.list_payments(booking_id=booking["id"]):
        if payment["status"] == "due":
            svc.record_payment(payment["id"])
    order = svc.add_order(client["id"], booking_id=booking["id"],
                          quantity=1, unit_price_cents=5000)
    svc.add_payment(5000, order_id=order["id"], kind="order",
                    status="paid")
    svc.add_expense("lab", 1000, booking_id=booking["id"])
    svc.add_contract(client["id"], kind="contract",
                     booking_id=booking["id"], status="signed")
    ids = {"client": client["id"], "other": other["id"],
           "person": person["id"], "second": second["id"],
           "booking": booking["id"], "invoice": invoice["id"],
           "order": order["id"]}
    return svc, ids


class BackupSemanticTests(unittest.TestCase):
    """M11 + C2 restore side."""

    def setUp(self):
        self.svc, self.ids = rich_service()
        self.payload = json.loads(io_csv.backup(self.svc))

    def assert_rejected(self, mutate):
        payload = copy.deepcopy(self.payload)
        mutate(payload, self.ids)
        with self.assertRaises(ValidationError):
            io_csv.restore(make_service(), json.dumps(payload))

    def test_rich_backup_round_trips(self):
        other = make_service()
        io_csv.restore(other, json.dumps(self.payload))
        self.assertEqual(len(other.list_bookings()), 1)

    def test_demo_backup_round_trips(self):
        svc = make_service()
        seed_demo(svc)
        other = make_service()
        counts = io_csv.restore(other, io_csv.backup(svc))
        self.assertEqual(counts["bookings"], 6)

    def test_mutated_backups_rejected(self):
        def payment(payload, kind):
            return [p for p in payload["tables"]["payments"]
                    if p["kind"] == kind][0]

        cases = {
            "gift balance != ledger": lambda p, i: p["tables"][
                "gift_cards"][0].update(balance_cents=10000),
            "pack used != ledger": lambda p, i: p["tables"][
                "packs"][0].update(used_credits=3),
            "booked without photographer": lambda p, i: p["tables"][
                "bookings"][0].update(photographer_id=None),
            "minor without guardian": lambda p, i: p["tables"][
                "clients"][0].update(is_minor=1, guardian_name=""),
            "invoice payment_id is deposit": lambda p, i: p["tables"][
                "invoices"][0].update(
                    payment_id=payment(p, "deposit")["id"]),
            "extra_images inconsistent": lambda p, i: p["tables"][
                "bookings"][0].update(extra_images=100),
            "proof selected over zero total": lambda p, i: p["tables"][
                "bookings"][0].update(proof_selected=5),
            "gift redeemed with balance": lambda p, i: p["tables"][
                "gift_cards"][0].update(status="redeemed"),
            "gift void with balance": lambda p, i: p["tables"][
                "gift_cards"][0].update(status="void"),
            "pack exhausted with credits": lambda p, i: p["tables"][
                "packs"][0].update(status="exhausted"),
            "schema_version bool": lambda p, i: p.update(
                schema_version=True),
            "schema_version string": lambda p, i: p.update(
                schema_version="1"),
            "invoice wrong client": lambda p, i: p["tables"][
                "invoices"][0].update(client_id=i["other"]),
            "invoice wrong currency": lambda p, i: p["tables"][
                "invoices"][0].update(currency="EUR"),
            "payment wrong client": lambda p, i: payment(
                p, "deposit").update(client_id=i["other"]),
            "payment wrong currency": lambda p, i: payment(
                p, "deposit").update(currency="EUR"),
            "order payment wrong client": lambda p, i: payment(
                p, "order").update(client_id=i["other"]),
            "gift payment wrong currency": lambda p, i: [
                x for x in p["tables"]["payments"]
                if x["kind"] == "gift-card"
                and x["booking_id"] is None][0].update(currency="EUR"),
            "gift-card kind without card": lambda p, i: [
                x for x in p["tables"]["payments"]
                if x["kind"] == "gift-card"
                and x["booking_id"] is not None][0].update(
                    gift_card_id=None),
            "pack payment wrong client": lambda p, i: payment(
                p, "pack").update(client_id=i["other"]),
            "order wrong currency": lambda p, i: p["tables"][
                "orders"][0].update(currency="EUR"),
            "order wrong client": lambda p, i: p["tables"][
                "orders"][0].update(client_id=i["other"]),
            "contract wrong client": lambda p, i: p["tables"][
                "contracts"][0].update(client_id=i["other"]),
            "expense wrong currency": lambda p, i: p["tables"][
                "expenses"][0].update(currency="EUR"),
            "unknown booking column": lambda p, i: p["tables"][
                "bookings"][0].update(bogus=1),
            "missing booking column": lambda p, i: p["tables"][
                "bookings"][0].pop("notes"),
            "counter garbage": lambda p, i: [
                r for r in p["tables"]["settings"]
                if r["key"] == "invoice_counter"][0].update(
                    value="abc"),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name):
                self.assert_rejected(mutate)

    def test_invoice_line_vat_recomputed(self):
        def mutate(payload, ids):
            line = payload["tables"]["invoice_lines"][0]
            line["line_vat_cents"] = 9999
            invoice = payload["tables"]["invoices"][0]
            invoice["vat_cents"] = 9999
            invoice["subtotal_cents"] = invoice["total_cents"] - 9999
        self.assert_rejected(mutate)

    def test_refunds_exceeding_paid_rejected(self):
        def add_refund(payload, **overrides):
            row = {"id": 999, "booking_id": None, "client_id": None,
                   "order_id": None, "gift_card_id": None,
                   "pack_id": None, "invoice_id": None,
                   "kind": "refund", "amount_cents": 999999,
                   "currency": "USD", "method": "bank-transfer",
                   "status": "paid", "due_date": "",
                   "paid_date": "2026-12-21", "notes": "",
                   "created_at": ""}
            row.update(overrides)
            payload["tables"]["payments"].append(row)

        with self.subTest("per booking"):
            self.assert_rejected(lambda p, i: add_refund(
                p, booking_id=i["booking"], client_id=i["client"]))
        with self.subTest("per booking, other currency"):
            self.assert_rejected(lambda p, i: add_refund(
                p, booking_id=i["booking"], client_id=i["client"],
                currency="EUR", amount_cents=1000))
        with self.subTest("client level, no payments"):
            self.assert_rejected(lambda p, i: add_refund(
                p, client_id=i["other"], amount_cents=1000))

    def test_overlapping_bookings_rejected(self):
        def duplicate(payload, **overrides):
            row = copy.deepcopy(payload["tables"]["bookings"][0])
            row["id"] = 999
            row.update(overrides)
            payload["tables"]["bookings"].append(row)

        with self.subTest("identical slot, same photographer/space"):
            self.assert_rejected(lambda p, i: duplicate(p))
        with self.subTest("same space, other photographer"):
            self.assert_rejected(lambda p, i: duplicate(
                p, photographer_id=i["second"]))
        with self.subTest("staff member double-booked as lead"):
            self.assert_rejected(lambda p, i: duplicate(
                p, photographer_id=i["second"], space_id=None))
        with self.subTest("buffer crossing midnight"):
            def mutate(payload, ids):
                booking = payload["tables"]["bookings"][0]
                booking.update(start_min=22 * 60, duration_min=60,
                               buffer_min=480)
                duplicate(payload, shoot_date="2027-01-05",
                          start_min=60, duration_min=60, buffer_min=0)
            self.assert_rejected(mutate)

    def test_duplicate_gift_code_rejected(self):
        def mutate(payload, ids):
            card = copy.deepcopy(payload["tables"]["gift_cards"][0])
            card["id"] = 999
            payload["tables"]["gift_cards"].append(card)
            payload["tables"]["gift_card_ledger"].append({
                "id": 999, "gift_card_id": 999, "booking_id": None,
                "delta_cents": card["balance_cents"],
                "reason": "issued", "idempotency_key": "issue:999",
                "created_at": ""})
        self.assert_rejected(mutate)

    def test_settings_normalized_on_restore(self):
        payload = copy.deepcopy(self.payload)
        for row in payload["tables"]["settings"]:
            if row["key"] == "currency":
                row["value"] = "usd"
        other = make_service()
        io_csv.restore(other, json.dumps(payload))
        self.assertEqual(other.settings()["currency"], "USD")

    def test_old_backup_without_cancel_columns_restores(self):
        payload = copy.deepcopy(self.payload)
        for booking in payload["tables"]["bookings"]:
            for column in ("cancelled_on", "cancel_forfeit_percent",
                           "cancel_forfeited_cents",
                           "cancel_refund_due_cents"):
                booking.pop(column, None)
        other = make_service()
        io_csv.restore(other, json.dumps(payload))
        booking = other.list_bookings()[0]
        self.assertEqual(booking.get("cancel_forfeit_percent", -1), -1)

    def test_restore_never_rolls_invoice_counter_backwards(self):
        svc = make_service()
        client = add_client(svc)
        old_backup = io_csv.backup(svc)
        invoice = svc.create_invoice(
            client["id"],
            [{"description": "Session", "quantity": 1,
              "unit_cents": 10000}])
        self.assertEqual(invoice["number"], "INV-0001")
        io_csv.restore(svc, old_backup)
        self.assertGreaterEqual(
            int(svc.settings()["invoice_counter"]), 1)
        client = svc.list_clients()[0]
        invoice = svc.create_invoice(
            client["id"],
            [{"description": "Other work", "quantity": 1,
              "unit_cents": 20000}])
        self.assertEqual(invoice["number"], "INV-0002")

    def test_counter_derived_from_invoices_in_old_backup(self):
        payload = copy.deepcopy(self.payload)
        payload["tables"]["settings"] = [
            row for row in payload["tables"]["settings"]
            if row["key"] != "invoice_counter"]
        other = make_service()
        io_csv.restore(other, json.dumps(payload))
        self.assertEqual(other.settings()["invoice_counter"], "1")

    def test_restored_counter_ahead_of_invoices_kept(self):
        payload = copy.deepcopy(self.payload)
        for row in payload["tables"]["settings"]:
            if row["key"] == "invoice_counter":
                row["value"] = "41"
        other = make_service()
        io_csv.restore(other, json.dumps(payload))
        self.assertEqual(other.settings()["invoice_counter"], "41")


class CsvFixTests(unittest.TestCase):
    """m1, m2, m3."""

    def setUp(self):
        self.svc = make_service()

    def test_expense_duplicate_blank_date_uses_today(self):
        self.svc.add_expense("lab", 1000, description="Film")
        result = io_csv.import_expenses(
            self.svc,
            "category,description,amount,currency,expense_date\n"
            "lab,Film,10.00,USD,\n", skip_duplicates=True)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["skipped_duplicates"], 1)

    def test_empty_header_column_is_error(self):
        with self.assertRaises(ValidationError):
            io_csv.import_clients(
                self.svc, "name,,email\nEmma,SECRET,emma@example.com\n")
        with self.assertRaises(ValidationError):
            io_csv.import_clients(
                self.svc, "name,email,\nEmma,emma@example.com,x\n")

    def test_huge_money_digits_per_row_error(self):
        text = ("category,description,amount,currency,expense_date\n"
                f"lab,Big,{'9' * 5000},USD,2026-12-21\n"
                "lab,Small,10.00,USD,2026-12-21\n")
        result = io_csv.import_expenses(self.svc, text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["errors"][0]["row"], 2)

    def test_active_round_trip(self):
        client = add_client(self.svc)
        self.svc.deactivate_client(client["id"])
        person = add_photographer(self.svc)
        self.svc.deactivate_photographer(person["id"])
        package = add_package(self.svc)
        self.svc.deactivate_package(package["id"])
        gear = self.svc.add_gear("Camera")
        self.svc.deactivate_gear(gear["id"])
        other = make_service()
        io_csv.import_clients(other, io_csv.export_clients(self.svc))
        io_csv.import_photographers(
            other, io_csv.export_photographers(self.svc))
        io_csv.import_packages(other, io_csv.export_packages(self.svc))
        io_csv.import_gear(other, io_csv.export_gear(self.svc))
        self.assertEqual(
            other.list_clients(include_inactive=True)[0]["active"], 0)
        self.assertEqual(other.list_photographers(
            include_inactive=True)[0]["active"], 0)
        self.assertEqual(
            other.list_packages(include_inactive=True)[0]["active"], 0)
        self.assertEqual(
            other.list_gear(include_inactive=True)[0]["active"], 0)

    def test_import_without_active_column_defaults_active(self):
        result = io_csv.import_clients(
            self.svc, "name,email\nEmma,emma@example.com\n")
        self.assertEqual(result["imported"], 1)
        self.assertEqual(self.svc.list_clients()[0]["active"], 1)

    def test_shot_booking_round_trip(self):
        client = add_client(self.svc)
        person = add_photographer(self.svc)
        package = add_package(self.svc)
        booking = add_booking(
            self.svc, client=client, photographer=person,
            package=package, deposit_cents=12345, buffer_min=45,
            travel_min=20, travel_km=10, location_type="outdoor")
        shoot_booking(self.svc, booking)
        text = io_csv.export_bookings(self.svc)
        header = text.splitlines()[0]
        for column in ("deposit", "buffer_min", "travel_min",
                       "included_digitals"):
            self.assertIn(column, header)
        other = make_service()
        io_csv.import_clients(other, io_csv.export_clients(self.svc))
        io_csv.import_photographers(
            other, io_csv.export_photographers(self.svc))
        io_csv.import_packages(other, io_csv.export_packages(self.svc))
        result = io_csv.import_bookings(other, text)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["imported"], 1)
        imported = other.list_bookings()[0]
        self.assertEqual(imported["status"], "shot")
        self.assertEqual(imported["deposit_cents"], 12345)
        self.assertEqual(imported["buffer_min"], 45)
        self.assertEqual(imported["travel_min"], 20)
        self.assertEqual(imported["travel_km"], 10)
        self.assertEqual(imported["included_digitals"], 15)
        self.assertEqual(imported["price_cents"], 35000)

    def test_historical_statuses_import(self):
        add_client(self.svc)
        add_photographer(self.svc)
        rows = ["client,photographer,shoot_date,start,status,price,"
                "currency"]
        for index, status in enumerate(
                ("culling", "editing", "proofing", "delivered",
                 "archived", "cancelled", "no-show")):
            rows.append(
                f"Emma Wilson,Maya Chen,2027-02-{index + 1:02d},10:00,"
                f"{status},350.00,USD")
        result = io_csv.import_bookings(self.svc, "\n".join(rows) + "\n")
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["imported"], 7)
        statuses = {b["status"] for b in self.svc.list_bookings()}
        self.assertEqual(statuses, {"culling", "editing", "proofing",
                                    "delivered", "archived",
                                    "cancelled", "no-show"})

    def test_booking_import_bad_status_row_error(self):
        add_client(self.svc)
        result = io_csv.import_bookings(
            self.svc,
            "client,shoot_date,status\nEmma Wilson,2027-01-04,bogus\n")
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)


class WebHostTests(unittest.TestCase):
    """m4."""

    def test_host_parsing_strict(self):
        for host in ("localhost", "LOCALHOST", "localhost:8769",
                     "127.0.0.1", "127.0.0.1:8769", "[::1]",
                     "[::1]:8769", "::1"):
            self.assertTrue(_host_is_local(host), host)
        for host in ("", None, "evil.example.com", "localhost:evil",
                     "[::1]evil", "127.0.0.1:8769@evil.com",
                     "localhost.", "localhost:0", "localhost:65536",
                     "localhost:", "user@localhost", "127.0.0.1:80:90",
                     "[::1", "::1:8769", "localhost/path",
                     "sub.localhost", "127.0.0.2"):
            self.assertFalse(_host_is_local(host), host)

    def test_non_get_post_methods_405_with_headers(self):
        svc = make_service()
        server = make_server(svc, "127.0.0.1", 0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever,
                                  daemon=True)
        thread.start()
        try:
            for method in ("PUT", "DELETE", "PATCH", "OPTIONS",
                           "TRACE", "POST"):
                conn = http.client.HTTPConnection("127.0.0.1", port,
                                                  timeout=5)
                conn.request(method, "/")
                response = conn.getresponse()
                body = response.read()
                conn.close()
                self.assertEqual(response.status, 405, method)
                self.assertEqual(
                    response.getheader("X-Content-Type-Options"),
                    "nosniff")
                self.assertTrue(body)
            conn = http.client.HTTPConnection("127.0.0.1", port,
                                              timeout=5)
            conn.request("HEAD", "/")
            response = conn.getresponse()
            self.assertEqual(response.status, 405)
            self.assertEqual(response.read(), b"")
            self.assertEqual(
                response.getheader("X-Frame-Options"), "DENY")
            conn.close()
            for method in ("PUT", "POST", "HEAD"):
                conn = http.client.HTTPConnection("127.0.0.1", port,
                                                  timeout=5)
                conn.request(method, "/",
                             headers={"Host": "evil.example.com"})
                response = conn.getresponse()
                response.read()
                conn.close()
                self.assertEqual(response.status, 403, method)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
