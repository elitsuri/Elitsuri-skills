"""Regression tests for the independent-review fixes (C1-C3, M4-M12,
minors). Each test names the finding it guards."""

import copy
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from decimal import Decimal

from helpers import future, make_customer, make_product, make_service, produce

from bakerydesk import reports
from bakerydesk.cli import _fmt_value, main as cli_main
from bakerydesk.domain import parse_milli
from bakerydesk.errors import BakeryError, ConflictError, ValidationError
from bakerydesk.io_csv import export_csv, export_snapshot, import_csv, \
    import_snapshot
from bakerydesk.services import BakeryService
from bakerydesk.store import Store
from bakerydesk.web import _fmt_cell, make_server


def rich_service():
    """Service with production, a sale, an invoice and a cake order."""
    service = make_service()
    product = make_product(service, price=2000, yield_qty=10)
    produce(service, product, batches=3)  # 30 finished
    cafe = make_customer(service, kind="wholesale", tier="gold")
    service.create_sale([{"product_id": product["id"], "qty": 2}])
    service.create_invoice(cafe["id"],
                           [{"product_id": product["id"], "qty": 3}])
    retail = make_customer(service)
    cake = service.create_cake_order(
        retail["id"], future(10, hour=10), unit_price_cents=20000)
    service.transition_cake_order(cake["id"], "confirmed",
                                  deposit_cents=10000)
    baker = service.add_staff("Baker", hourly_rate_cents=6500)
    service.assign_shift(baker["id"], future(1, hour=4), future(1, hour=12))
    return service, product, cafe, retail


def mutated_snapshot(mutator):
    service, *_ = rich_service()
    data = json.loads(export_snapshot(service.store))
    mutator(data)
    return json.dumps(data)


class SnapshotFabricationTests(unittest.TestCase):
    """C1/C2/C3: tampered snapshots must be rejected atomically."""

    def assert_rejected(self, mutator):
        text = mutated_snapshot(mutator)
        target = make_service()
        with self.assertRaises(ValidationError):
            import_snapshot(target.store, text)
        self.assertEqual(sum(target.store.counts().values()), 0)

    def test_valid_snapshot_still_imports(self):
        service, *_ = rich_service()
        target = make_service()
        import_snapshot(target.store, export_snapshot(service.store))
        self.assertEqual(target.store.counts(), service.store.counts())

    # C1 empty-string bypass
    def test_empty_status_rejected(self):
        self.assert_rejected(lambda d: d["tables"]["production_orders"][0]
                             .update(status=""))

    def test_empty_name_and_unit_rejected(self):
        def mutate(d):
            d["tables"]["ingredients"][0]["name"] = ""
            d["tables"]["ingredients"][0]["unit"] = ""
        self.assert_rejected(mutate)

    def test_empty_sold_on_rejected(self):
        self.assert_rejected(
            lambda d: d["tables"]["sales"][0].update(sold_on=""))

    def test_empty_choice_and_datetime_rejected(self):
        self.assert_rejected(
            lambda d: d["tables"]["cake_orders"][0].update(size=""))
        self.assert_rejected(
            lambda d: d["tables"]["shifts"][0].update(start_at=""))

    def test_whitespace_required_text_rejected(self):
        self.assert_rejected(
            lambda d: d["tables"]["customers"][0].update(name="   "))

    # C2 fabrication
    def test_refund_only_negative_paid_rejected(self):
        def mutate(d):
            payment = dict(d["tables"]["payments"][0])
            payment.update(id=900, kind="refund", amount_cents=50000,
                           cake_order_id=None, invoice_id=None,
                           sale_id=d["tables"]["sales"][0]["id"],
                           customer_id=d["tables"]["sales"][0]
                           ["customer_id"])
            d["tables"]["payments"] = [payment]
        self.assert_rejected(mutate)

    def test_invoice_totals_without_lines_rejected(self):
        def mutate(d):
            invoice = dict(d["tables"]["invoices"][0])
            invoice.update(id=900, subtotal_cents=0, discount_cents=0,
                           net_cents=100000, vat_cents=18000,
                           gross_cents=118000, status="paid")
            d["tables"]["invoices"].append(invoice)
            payment = dict(d["tables"]["payments"][0])
            payment.update(id=901, kind="payment", amount_cents=118000,
                           cake_order_id=None, sale_id=None,
                           invoice_id=900,
                           customer_id=invoice["customer_id"])
            d["tables"]["payments"].append(payment)
        self.assert_rejected(mutate)

    def test_sale_totals_not_matching_lines_rejected(self):
        def mutate(d):
            sale = d["tables"]["sales"][0]
            # Keep the VAT split internally consistent but lie about
            # the total relative to the lines.
            sale.update(subtotal_cents=11800, discount_cents=0,
                        net_cents=10000, vat_cents=1800,
                        gross_cents=11800)
        self.assert_rejected(mutate)

    def test_allocation_not_matching_line_qty_rejected(self):
        self.assert_rejected(
            lambda d: d["tables"]["sale_allocations"][0]
            .update(qty=d["tables"]["sale_allocations"][0]["qty"] + 1))

    def test_finished_batch_without_production_rejected(self):
        def mutate(d):
            batch = dict(d["tables"]["finished_batches"][0])
            batch.update(id=900, production_id=None, qty_remaining=100000)
            d["tables"]["finished_batches"].append(batch)
        self.assert_rejected(mutate)

    def test_finished_batch_inflated_qty_rejected(self):
        self.assert_rejected(
            lambda d: d["tables"]["finished_batches"][0]
            .update(qty_remaining=100000))

    def test_arbitrary_cancellation_fee_rejected(self):
        def mutate(d):
            order = d["tables"]["cake_orders"][0]
            order.update(status="cancelled",
                         cancelled_at="2020-01-01T00:00:00",
                         cancellation_fee_cents=999999)
        self.assert_rejected(mutate)

    def test_non_cancelled_fee_rejected(self):
        self.assert_rejected(
            lambda d: d["tables"]["cake_orders"][0]
            .update(cancellation_fee_cents=500))

    def test_void_sale_holding_payment_rejected(self):
        self.assert_rejected(
            lambda d: d["tables"]["sales"][0].update(status="void"))

    def test_payment_customer_mismatch_rejected(self):
        def mutate(d):
            payment = d["tables"]["payments"][0]
            payment["customer_id"] = 999999
            # Point at a real but wrong customer instead.
            others = [c["id"] for c in d["tables"]["customers"]
                      if c["id"] != payment["customer_id"]]
            payment["customer_id"] = others[0]
        self.assert_rejected(mutate)

    def test_control_characters_rejected(self):
        self.assert_rejected(
            lambda d: d["tables"]["customers"][0]
            .update(name="Evil\x00\x1b[31mName"))

    def test_wrong_payment_kind_for_document_rejected(self):
        def mutate(d):
            for payment in d["tables"]["payments"]:
                if payment["invoice_id"] is not None:
                    payment["kind"] = "cancellation_fee"
        # The rich fixture invoice is unpaid; add a payment row.
        def mutate2(d):
            payment = dict(d["tables"]["payments"][0])
            payment.update(id=902, kind="cancellation_fee",
                           amount_cents=100, cake_order_id=None,
                           sale_id=None,
                           invoice_id=d["tables"]["invoices"][0]["id"],
                           customer_id=d["tables"]["invoices"][0]
                           ["customer_id"])
            d["tables"]["payments"].append(payment)
        self.assert_rejected(mutate2)

    def test_stock_not_matching_ledger_rejected(self):
        self.assert_rejected(
            lambda d: d["tables"]["ingredients"][0]
            .update(stock_milli=d["tables"]["ingredients"][0]
                    ["stock_milli"] + 1000))

    # C3 non-canonical datetimes
    def test_overlapping_shifts_space_vs_t_rejected(self):
        def mutate(d):
            base = dict(d["tables"]["shifts"][0])
            a = dict(base, id=900, start_at="2027-05-01 09:00:00",
                     end_at="2027-05-01 17:00:00", cost_cents=52000)
            b = dict(base, id=901, start_at="2027-05-01T10:00:00",
                     end_at="2027-05-01T18:00:00", cost_cents=52000)
            d["tables"]["shifts"] = [a, b]
        self.assert_rejected(mutate)

    def test_space_datetime_normalized_on_import(self):
        def mutate(d):
            shift = d["tables"]["shifts"][0]
            shift["start_at"] = shift["start_at"].replace("T", " ")
            shift["end_at"] = shift["end_at"].replace("T", " ")
        target = make_service()
        import_snapshot(target.store, mutated_snapshot(mutate))
        shift = target.list_shifts()[0]
        self.assertIn("T", shift["start_at"])

    def test_date_only_production_start_normalized(self):
        def mutate(d):
            order = d["tables"]["production_orders"][0]
            order["start_at"] = order["start_at"][:10]
        target = make_service()
        import_snapshot(target.store, mutated_snapshot(mutate))
        order = target.list_production_orders()[0]
        self.assertTrue(order["start_at"].endswith("T00:00:00"))

    def test_datetime_in_date_column_rejected(self):
        self.assert_rejected(
            lambda d: d["tables"]["ingredients"][0]
            .update(expiry_date="2027-05-01T23:59:59"))

    def test_48h_shift_rejected(self):
        def mutate(d):
            shift = d["tables"]["shifts"][0]
            shift.update(start_at="2027-05-01T00:00:00",
                         end_at="2027-05-03T00:00:00",
                         cost_cents=48 * shift["hourly_rate_cents"])
        self.assert_rejected(mutate)

    def test_legit_cancelled_cake_snapshot_round_trips(self):
        # Deposit paid before cancellation exceeds the (zero) fee:
        # refundable, not fabrication.
        service = make_service()
        customer = make_customer(service)
        order = service.create_cake_order(
            customer["id"], future(20, hour=10), unit_price_cents=20000)
        service.transition_cake_order(order["id"], "confirmed",
                                      deposit_cents=10000)
        service.cancel_cake_order(order["id"])
        target = make_service()
        import_snapshot(target.store, export_snapshot(service.store))
        self.assertEqual(target.store.counts(), service.store.counts())

    def test_legit_void_sale_snapshot_round_trips(self):
        service = make_service()
        product = make_product(service)
        produce(service, product)
        sale = service.create_sale(
            [{"product_id": product["id"], "qty": 3}])
        service.record_sale_payment(sale["id"], sale["gross_cents"],
                                    kind="refund")
        service.void_sale(sale["id"])
        target = make_service()
        import_snapshot(target.store, export_snapshot(service.store))
        self.assertEqual(target.store.counts(), service.store.counts())

    def test_huge_id_in_snapshot_rejected(self):
        self.assert_rejected(
            lambda d: d["tables"]["ingredients"][0]
            .update(id=99999999999999999999999))


class ExpiryTests(unittest.TestCase):
    """M4: expired goods/ingredients do not silently flow."""

    def setUp(self):
        self.service = make_service()
        self.product = make_product(self.service, shelf_life_hours=24)

    def produce_expired(self):
        start = future(-3, hour=4)
        order = self.service.create_production_order(
            self.product["id"], 1, start, future(-3, hour=6))
        self.service.start_production(order["id"])
        self.service.complete_production(
            order["id"], completed_at=future(-3, hour=6))

    def test_expired_batch_not_sold(self):
        self.produce_expired()
        with self.assertRaises(ConflictError):
            self.service.create_sale(
                [{"product_id": self.product["id"], "qty": 1}])
        sale = self.service.create_sale(
            [{"product_id": self.product["id"], "qty": 1}],
            allow_expired=True)
        self.assertEqual(sale["gross_cents"], 2000)

    def test_expired_batch_not_invoiced(self):
        self.produce_expired()
        cafe = make_customer(self.service, kind="wholesale")
        with self.assertRaises(ConflictError):
            self.service.create_invoice(
                cafe["id"], [{"product_id": self.product["id"],
                              "qty": 1}])

    def test_fresh_batch_sold_despite_expired_older_batch(self):
        self.produce_expired()
        produce(self.service, self.product, batches=1)
        # FEFO would pick the expired batch; it is excluded, the
        # fresh batch serves the sale.
        sale = self.service.create_sale(
            [{"product_id": self.product["id"], "qty": 5}])
        self.assertEqual(sale["gross_cents"], 10000)

    def test_expired_ingredient_blocks_start(self):
        service = make_service()
        ingredient = service.add_ingredient(
            "Milk", stock=10,
            expiry_date=(date.today() - timedelta(days=1)).isoformat())
        product = service.add_product("Loaf", yield_qty=10,
                                      sale_price_cents=1000)
        service.set_recipe_line(product["id"], ingredient["id"], 1)
        order = service.create_production_order(
            product["id"], 1, future(1, hour=4), future(1, hour=6))
        with self.assertRaises(ConflictError):
            service.start_production(order["id"])
        started = service.start_production(
            order["id"], allow_expired_ingredients=True)
        self.assertEqual(started["status"], "in_production")


class StationCapacityTests(unittest.TestCase):
    """M5/M6: sweep-line capacity, shrink guard."""

    def setUp(self):
        self.service = make_service()
        self.product = make_product(self.service, yield_qty=1)
        self.station = self.service.add_station("Oven", capacity_qty=10)

    def plan(self, batches, start_h, end_h):
        return self.service.create_production_order(
            self.product["id"], batches, future(1, hour=start_h),
            future(1, hour=end_h), station_id=self.station["id"])

    def test_sequential_bookings_do_not_stack(self):
        self.plan(6, 9, 10)
        self.plan(6, 10, 11)
        # Peak instantaneous load with this order is 10, not 16.
        order = self.plan(4, 9, 11)
        self.assertEqual(order["qty_planned"], 4)

    def test_true_peak_over_capacity_rejected(self):
        self.plan(6, 9, 11)
        with self.assertRaises(ConflictError):
            self.plan(5, 10, 12)

    def test_availability_reports_peak_not_sum(self):
        self.plan(6, 9, 10)
        self.plan(6, 10, 11)
        avail = self.service.station_availability(
            self.station["id"], future(1, hour=9), future(1, hour=11))
        self.assertEqual(avail["booked_qty"], 6)
        self.assertEqual(avail["free_qty"], 4)

    def test_capacity_shrink_below_booked_rejected(self):
        self.plan(10, 9, 10)
        with self.assertRaises(ConflictError):
            self.service.update_station(self.station["id"],
                                        capacity_qty=1)
        updated = self.service.update_station(self.station["id"],
                                              capacity_qty=10)
        self.assertEqual(updated["capacity_qty"], 10)


class ReservationTests(unittest.TestCase):
    """M6: recipe lock and stock-adjustment floor."""

    def setUp(self):
        self.service = make_service()
        self.product = make_product(self.service, stock=10,
                                    qty_per_batch=2)
        self.ingredient_id = self.product["ingredient_id"]

    def test_recipe_locked_while_planned(self):
        self.service.create_production_order(
            self.product["id"], 2, future(1, hour=4), future(1, hour=6))
        with self.assertRaises(ConflictError):
            self.service.set_recipe_line(
                self.product["id"], self.ingredient_id, 5)
        with self.assertRaises(ConflictError):
            self.service.remove_recipe_line(
                self.product["id"], self.ingredient_id)

    def test_recipe_editable_after_cancel(self):
        order = self.service.create_production_order(
            self.product["id"], 2, future(1, hour=4), future(1, hour=6))
        self.service.cancel_production(order["id"])
        self.service.set_recipe_line(
            self.product["id"], self.ingredient_id, 5)

    def test_adjust_below_reserved_rejected(self):
        self.service.create_production_order(
            self.product["id"], 5, future(1, hour=4), future(1, hour=6))
        with self.assertRaises(ConflictError):
            self.service.adjust_stock(self.ingredient_id, -1)
        # Receiving more is always fine.
        self.service.adjust_stock(self.ingredient_id, 5)


class CreditAndCustomerTests(unittest.TestCase):
    """M7/M12: credit limits, inactive parties, tier discount reset."""

    def setUp(self):
        self.service = make_service()
        self.product = make_product(self.service, price=10000)
        produce(self.service, self.product, batches=2)

    def test_inquiry_cake_does_not_block_invoice(self):
        cafe = make_customer(self.service, kind="wholesale",
                             credit_limit_cents=15000)
        self.service.create_cake_order(
            cafe["id"], future(10, hour=10), unit_price_cents=14000)
        invoice = self.service.create_invoice(
            cafe["id"], [{"product_id": self.product["id"], "qty": 1}])
        self.assertEqual(invoice["gross_cents"], 10000)

    def test_cake_confirmation_enforces_credit_limit(self):
        customer = make_customer(self.service, credit_limit_cents=1000)
        order = self.service.create_cake_order(
            customer["id"], future(10, hour=10), unit_price_cents=20000)
        with self.assertRaises(ConflictError):
            self.service.transition_cake_order(
                order["id"], "confirmed", deposit_cents=10000)
        # The failed confirmation rolled the deposit back.
        self.assertEqual(
            self.service.get_cake_order(order["id"])["paid_cents"], 0)

    def test_cake_confirmation_within_credit_limit(self):
        customer = make_customer(self.service, credit_limit_cents=15000)
        order = self.service.create_cake_order(
            customer["id"], future(10, hour=10), unit_price_cents=20000)
        confirmed = self.service.transition_cake_order(
            order["id"], "confirmed", deposit_cents=10000)
        self.assertEqual(confirmed["status"], "confirmed")

    def test_inactive_customer_sale_rejected(self):
        customer = make_customer(self.service)
        self.service.update_customer(customer["id"], active=False)
        with self.assertRaises(ConflictError):
            self.service.create_sale(
                [{"product_id": self.product["id"], "qty": 1}],
                customer_id=customer["id"])

    def test_inactive_product_sale_and_invoice_rejected(self):
        cafe = make_customer(self.service, kind="wholesale")
        self.service.update_product(self.product["id"], active=False)
        with self.assertRaises(ConflictError):
            self.service.create_sale(
                [{"product_id": self.product["id"], "qty": 1}])
        with self.assertRaises(ConflictError):
            self.service.create_invoice(
                cafe["id"], [{"product_id": self.product["id"],
                              "qty": 1}])

    def test_clearing_tier_resets_discount(self):
        cafe = make_customer(self.service, kind="wholesale", tier="gold")
        updated = self.service.update_customer(cafe["id"], tier="")
        self.assertEqual(updated["discount_percent"], 0)

    def test_switching_to_retail_resets_discount(self):
        cafe = make_customer(self.service, kind="wholesale", tier="gold")
        updated = self.service.update_customer(
            cafe["id"], kind="retail", tier="")
        self.assertEqual(updated["discount_percent"], 0)
        cafe2 = make_customer(self.service, kind="wholesale", tier="gold")
        updated2 = self.service.update_customer(cafe2["id"],
                                                kind="retail")
        self.assertEqual(updated2["tier"], "")
        self.assertEqual(updated2["discount_percent"], 0)

    def test_explicit_discount_survives_tier_clear(self):
        cafe = make_customer(self.service, kind="wholesale", tier="gold")
        updated = self.service.update_customer(
            cafe["id"], tier="", discount_percent=7)
        self.assertEqual(updated["discount_percent"], 7)


class ReportFixTests(unittest.TestCase):
    """M10/m19: revenue by month, arrears fees, argument validation."""

    def test_revenue_by_month_includes_cakes(self):
        service = make_service()
        customer = make_customer(service)
        order = service.create_cake_order(
            customer["id"], "2027-03-15 10:00", unit_price_cents=11800)
        service.transition_cake_order(order["id"], "confirmed",
                                      deposit_cents=5900)
        rows = reports.revenue_by_month(service)
        march = [r for r in rows if r["month"] == "2027-03"]
        self.assertEqual(len(march), 1)
        self.assertEqual(march[0]["gross_cents"], 11800)

    def test_arrears_includes_unpaid_cancellation_fee(self):
        service = make_service()
        customer = make_customer(service)
        order = service.create_cake_order(
            customer["id"], future(1, hour=10), unit_price_cents=20000)
        cancelled = service.cancel_cake_order(order["id"])
        self.assertGreater(cancelled["cancellation_fee_cents"], 0)
        rows = reports.arrears(service)
        fees = [r for r in rows if r["id"] == order["id"]]
        self.assertEqual(len(fees), 1)
        self.assertEqual(fees[0]["balance_cents"],
                         cancelled["cancellation_fee_cents"])

    def test_report_argument_validation(self):
        service = make_service()
        make_product(service)
        with self.assertRaises(ValidationError):
            reports.expiry_report(service, within_days="x")
        with self.assertRaises(ValidationError):
            reports.expiry_report(service, within_days=-5)
        with self.assertRaises(ValidationError):
            reports.food_cost_report(service, target_percent="x")
        with self.assertRaises(ValidationError):
            reports.food_cost_report(service, target_percent=-5)
        with self.assertRaises(ValidationError):
            reports.food_cost_report(service, target_percent=0)


class WebFixTests(unittest.TestCase):
    """M8/m14/m20: host, token, port, percent formatting."""

    def setUp(self):
        self.service = make_service()

    def test_empty_host_rejected(self):
        with self.assertRaises(ValidationError):
            make_server(self.service, host="", port=0,
                        token="x" * 32)

    def test_short_token_rejected_even_on_loopback(self):
        with self.assertRaises(ValidationError):
            make_server(self.service, host="127.0.0.1", port=0,
                        token="short")

    def test_token_charset_validated(self):
        for token in ("tok;en with spaces123456", "token\n123456789012",
                      "token=12345678901234"):
            with self.assertRaises(ValidationError):
                make_server(self.service, host="127.0.0.1", port=0,
                            token=token)

    def test_port_range_validated(self):
        for port in (99999, -1, "8769"):
            with self.assertRaises(ValidationError):
                make_server(self.service, host="127.0.0.1", port=port,
                            token="x" * 32)

    def test_negative_percent_formatting(self):
        self.assertEqual(_fmt_cell("x_percent_x100", -150), "-1.50%")
        self.assertEqual(_fmt_cell("x_percent_x100", -50), "-0.50%")
        self.assertEqual(_fmt_value("x_percent_x100", -150), "-1.50%")


class CliFixTests(unittest.TestCase):
    """M9: clean CLI errors, never tracebacks."""

    def run_cli(self, argv, db=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_huge_id_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _out, err = self.run_cli([
                "--db", os.path.join(tmp, "t.db"), "ingredient-show",
                "99999999999999999999999"])
        self.assertEqual(code, 1)
        self.assertIn("Error", err)
        self.assertNotIn("Traceback", err)

    def test_huge_line_product_id_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _out, err = self.run_cli([
                "--db", os.path.join(tmp, "t.db"), "sale-add",
                "--line", "99999999999999999999999:1"])
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)

    def test_port_out_of_range_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            for port in ("99999", "-1"):
                code, _out, err = self.run_cli([
                    "--db", os.path.join(tmp, "t.db"), "serve",
                    "--port", port])
                self.assertEqual(code, 1)
                self.assertNotIn("Traceback", err)

    def test_db_directory_clean_error(self):
        code, _out, err = self.run_cli(
            ["--db", tempfile.gettempdir(), "dashboard"])
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)

    def test_corrupt_db_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "corrupt.db")
            with open(path, "wb") as handle:
                handle.write(b"this is not sqlite at all" * 10)
            code, _out, err = self.run_cli(["--db", path, "dashboard"])
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)


class MinorFixTests(unittest.TestCase):
    """m13/m15/m16/m18/m21 and friends."""

    def test_deposit_paid_tracks_net_paid(self):
        service = make_service()
        customer = make_customer(service)
        order = service.create_cake_order(
            customer["id"], future(10, hour=10), unit_price_cents=20000)
        # Paid as a plain payment, not kind=deposit.
        service.record_cake_payment(order["id"], 10000, kind="payment")
        view = service.get_cake_order(order["id"])
        self.assertEqual(view["deposit_paid_cents"], 10000)
        service.record_cake_payment(order["id"], 10000, kind="refund")
        view = service.get_cake_order(order["id"])
        self.assertEqual(view["deposit_paid_cents"], 0)

    def test_payment_kinds_restricted_per_document(self):
        service, product, cafe, _retail = rich_service()
        invoice = service.list_invoices()[0]
        with self.assertRaises(ValidationError):
            service.record_invoice_payment(
                invoice["id"], 100, kind="cancellation_fee")
        sale = service.list_sales()[0]
        with self.assertRaises(ValidationError):
            service.record_sale_payment(sale["id"], 100, kind="deposit")
        cake = service.list_cake_orders()[0]
        with self.assertRaises(ValidationError):
            service.record_cake_payment(
                cake["id"], 100, kind="cancellation_fee")

    def test_zero_gross_invoice_born_paid(self):
        service = make_service()
        product = make_product(service, price=0)
        produce(service, product)
        cafe = make_customer(service, kind="wholesale")
        invoice = service.create_invoice(
            cafe["id"], [{"product_id": product["id"], "qty": 2}])
        self.assertEqual(invoice["status"], "paid")
        self.assertEqual(invoice["balance_cents"], 0)

    def test_produced_qty_capped_at_twice_planned(self):
        service = make_service()
        product = make_product(service)
        order = service.create_production_order(
            product["id"], 1, future(1, hour=4), future(1, hour=6))
        service.start_production(order["id"])
        with self.assertRaises(ValidationError):
            service.complete_production(order["id"],
                                        produced_qty=100000)
        done = service.complete_production(order["id"], produced_qty=20)
        self.assertEqual(done["produced_qty"], 20)

    def test_waste_attribution_capped_and_done_only(self):
        service = make_service()
        product = make_product(service)
        first = produce(service, product, batches=1, days=1)
        produce(service, product, batches=1, days=2)
        with self.assertRaises(ConflictError):
            service.record_waste(product["id"], 20,
                                 production_id=first["id"])
        planned = service.create_production_order(
            product["id"], 1, future(3, hour=4), future(3, hour=6))
        with self.assertRaises(ConflictError):
            service.record_waste(product["id"], 1,
                                 production_id=planned["id"])

    def test_shift_minors(self):
        service = make_service()
        baker = service.add_staff("Baker", hourly_rate_cents=6000)
        # 30-second shift costs one minute, not zero.
        shift = service.assign_shift(
            baker["id"], "2027-01-01 09:00:00", "2027-01-01 09:00:30")
        self.assertEqual(shift["minutes"], 1)
        self.assertEqual(shift["cost_cents"], 100)
        day = service.assign_shift(
            baker["id"], future(1, hour=9), future(1, hour=17))
        service.update_shift_status(day["id"], "completed")
        with self.assertRaises(ConflictError):
            service.update_shift_status(day["id"], "assigned")
        station = service.add_station("Oven", capacity_qty=10)
        service.update_station(station["id"], active=False)
        with self.assertRaises(ConflictError):
            service.assign_shift(baker["id"], future(2, hour=9),
                                 future(2, hour=10),
                                 station_id=station["id"])

    def test_parse_milli_rejects_scientific_and_underscores(self):
        for bad in ("1e3", "1_0", "1,5"):
            with self.assertRaises(ValidationError):
                parse_milli(bad)
        self.assertEqual(parse_milli("1.5"), 1500)
        service = make_service()
        ingredient = service.add_ingredient("Flour", stock=10)
        result = service.adjust_stock(ingredient["id"],
                                      Decimal("-1.5"))
        self.assertEqual(result["ingredient"]["stock_milli"], 8500)

    def test_csv_bom_semicolon_and_formula_leaders(self):
        service = make_service()
        names = [";=2+2", "\ufeff=2+2", "%2+2", "|=2+2"]
        for index, name in enumerate(names):
            service.add_customer(name, phone=f"050-{2000000 + index}")
        text = export_csv(service.store, "customers")
        other = make_service()
        import_csv(other.store, "customers", text)
        self.assertEqual([c["name"] for c in other.list_customers()],
                         [c["name"] for c in service.list_customers()])
        # BOM + semicolon-delimited import.
        import csv as csv_module
        buffer = io.StringIO()
        writer = csv_module.writer(buffer, delimiter=";",
                                   lineterminator="\n")
        writer.writerows(csv_module.reader(io.StringIO(text)))
        semicolon = "\ufeff" + buffer.getvalue()
        third = make_service()
        import_csv(third.store, "customers", semicolon)
        self.assertEqual(len(third.list_customers()), len(names))

    def test_seed_demo_refuses_any_non_empty_table(self):
        service = make_service()
        service.add_ingredient("MyRealFlour", stock=5)
        with self.assertRaises(ConflictError):
            service.seed_demo()
        self.assertEqual(len(service.list_ingredients()), 1)
        service2 = make_service()
        service2.set_setting("business_name", "Mine")
        with self.assertRaises(ConflictError):
            service2.seed_demo()

    def test_setting_numeric_validation(self):
        service = make_service()
        with self.assertRaises(ValidationError):
            service.set_setting("default_deposit_percent", "banana")
        with self.assertRaises(ValidationError):
            service.set_setting("target_food_cost_percent", "0")
        service.set_setting("default_deposit_percent", "40")
        self.assertEqual(service.default_deposit_percent(), 40)


if __name__ == "__main__":
    unittest.main()
