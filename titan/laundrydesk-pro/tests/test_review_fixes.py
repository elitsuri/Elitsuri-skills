"""Regression tests for the independent adversarial review
(docs/REVIEW.md): every Critical/Major/Minor finding has at least
one test here reproducing the reviewer's probe and asserting the
fixed behaviour."""
import copy
import io
import json
import os
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta

from helpers import LaundryTestCase

from laundrydesk import LaundryService, io_csv
from laundrydesk.cli import main
from laundrydesk.errors import LaundryError, ValidationError
from laundrydesk.store import empty_data
from laundrydesk.web import make_server, render_customers

ROOT = os.path.join(os.path.dirname(__file__), "..")


def two_lines():
    return [
        {"garment_type": "shirt", "service_type": "dry-clean",
         "quantity": 1, "color_group": "whites", "fabric": "cotton"},
        {"garment_type": "shirt", "service_type": "dry-clean",
         "quantity": 1, "color_group": "whites", "fabric": "cotton"},
    ]


class CriticalFixTests(LaundryTestCase):
    def test_c1_on_account_payment_cannot_be_cash_refunded(self):
        order = self.make_ready_order()
        self.svc.add_payment(1300, order_id=order["id"],
                             method="account")
        with self.assertRaises(LaundryError):
            self.svc.add_refund(order["id"], 1300, method="cash")
        # Reversing the account charge is the correct route.
        self.svc.add_refund(order["id"], 1300, method="account")
        customer = self.svc.get_customer(self.customer["id"])
        self.assertEqual(customer["account_balance_cents"], 0)
        self.assertEqual(
            self.svc.get_order(order["id"])["balance_due_cents"], 1300)
        # Paying on account again charges exactly once, not twice.
        self.svc.pickup_order(order["id"], allow_balance=True)
        customer = self.svc.get_customer(self.customer["id"])
        self.assertEqual(customer["account_balance_cents"], 1300)

    def test_c1_full_refund_after_pickup_claws_back_loyalty(self):
        order = self.make_ready_order()
        self.pay_full(order["id"])
        self.svc.pickup_order(order["id"])
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])
            ["loyalty_points"], 13)
        self.svc.add_refund(order["id"], 1300, method="cash")
        after = self.svc.get_order(order["id"])
        self.assertEqual(after["status"], "picked-up")
        self.assertEqual(after["balance_due_cents"], 0)
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])
            ["loyalty_points"], 0)

    def test_c2_restore_with_reset_counters_never_reuses_numbers(self):
        order = self.make_order()
        invoice = self.svc.create_invoice(order["id"])
        payload = json.loads(io_csv.backup(self.svc))
        payload["counters"] = {}
        other = LaundryService(":memory:")
        io_csv.restore(other, json.dumps(payload))
        new_order = other.create_order(
            self.customer["id"],
            [{"garment_type": "shirt", "service_type": "dry-clean",
              "quantity": 1}])
        new_invoice = other.create_invoice(new_order["id"])
        self.assertNotEqual(new_order["ticket_number"],
                            order["ticket_number"])
        old_tags = {g["tag_code"] for g in payload["garments"]}
        self.assertNotIn(
            other.order_garments(new_order["id"])[0]["tag_code"],
            old_tags)
        self.assertNotEqual(new_invoice["number"], invoice["number"])
        other.close()


class MajorFixTests(LaundryTestCase):
    def _rich_backup(self):
        order = self.make_ready_order()
        self.pay_full(order["id"])
        self.svc.create_invoice(order["id"])
        package = self.svc.sell_package(self.customer["id"], 10000,
                                        9000)
        order2 = self.make_order()
        self.svc.apply_package(package["id"], order2["id"], 500,
                               idempotency_key="K1")
        self.svc.add_claim(order["id"], "damage", "x", 100)
        self.svc.add_shift(self.presser["id"],
                           "2026-02-02T10:00:00+00:00",
                           "2026-02-02T11:00:00+00:00")
        self.svc.add_inventory_item("DET1", "Detergent", quantity=10)
        order3 = self.make_order()
        self.advance_to(order3["id"], "sorting")
        garment3 = self.svc.order_garments(order3["id"])[0]
        self.svc.create_load(self.drycleaner["id"], [garment3["id"]])
        stop = self.svc.schedule_delivery(
            order["id"], "delivery", "2026-02-03T10:00:00+00:00")
        due = self.svc.get_order(order["id"])["balance_due_cents"]
        if due:
            self.svc.add_payment(due, order_id=order["id"],
                                 method="cash")
        self.svc.create_route("2026-02-03", "north", [stop["id"]],
                              driver_id=self.driver["id"])
        return json.loads(io_csv.backup(self.svc)), order, order2

    def test_m1_backup_semantic_validation_holes_closed(self):
        base, order, order2 = self._rich_backup()
        cid = self.customer["id"]

        def payment_row(amount):
            row = copy.deepcopy(base["payments"][0])
            row.update(id=99, amount_cents=amount)
            return row

        mutations = {
            "refund over collected": lambda p: p["refunds"].append({
                "id": 99, "order_id": order["id"], "customer_id": cid,
                "amount_cents": 99999, "method": "cash", "reason": "",
                "created_at": "2026-02-02T09:00:00+00:00"}),
            "payment over order total": lambda p:
                p["payments"].append(payment_row(13000)),
            "package applied huge": lambda p: [
                o.update(package_applied_cents=99999)
                for o in p["orders"] if o["id"] == order2["id"]],
            "negative garment qty/weight": lambda p:
                p["garments"][0].update(quantity=-5, weight_grams=-1),
            "line total inconsistent": lambda p:
                p["garments"][0].update(line_total_cents=1),
            "negative inventory": lambda p:
                p["inventory"][0].update(quantity=-100),
            "negative machine capacity/cycles": lambda p:
                p["machines"][0].update(capacity_grams=-1, cycles=-9),
            "commission over 100%": lambda p:
                p["staff"][0].update(commission_bps=999999),
            "claim approved over claimed": lambda p:
                p["claims"][0].update(approved_cents=13000,
                                      claimed_cents=100,
                                      status="approved"),
            "claim cap inflated": lambda p:
                p["claims"][0].update(cap_cents=999999),
            "load dangling garment": lambda p:
                p["loads"][0].update(garment_ids=[999]),
            "route dangling delivery": lambda p:
                p["routes"][0].update(delivery_ids=[999]),
            "invoice line float": lambda p:
                p["invoices"][0].update(lines=[{
                    **p["invoices"][0]["lines"][0],
                    "amount_cents": 1.5}]),
            "duplicate email": lambda p: p["customers"].append({
                **copy.deepcopy(p["customers"][0]), "id": 99,
                "phone": "555-9999"}),
            "duplicate phone format": lambda p:
                p["customers"].append({
                    **copy.deepcopy(p["customers"][0]), "id": 99,
                    "email": "other@example.com",
                    "phone": p["customers"][0]["phone"]
                    .replace("-", "")}),
            "duplicate idempotency key": lambda p:
                p["package_ledger"].append({
                    **copy.deepcopy([e for e in p["package_ledger"]
                                     if e["idempotency_key"]][0]),
                    "id": 99}),
            "two open invoices": lambda p: p["invoices"].append({
                **copy.deepcopy(p["invoices"][0]), "id": 99,
                "number": "INV-9999", "status": "open"}),
            "paid plus duplicate open invoice": lambda p: (
                p["invoices"][0].update(status="paid"),
                p["invoices"].append({
                    **copy.deepcopy(p["invoices"][0]), "id": 99,
                    "number": "INV-9998", "status": "open"})),
            "delicate silk no ack": lambda p:
                p["garments"][0].update(fabric="silk", delicate=True,
                                        delicate_ack=False),
            "delicate silk flag off": lambda p:
                p["garments"][0].update(fabric="silk", delicate=False,
                                        delicate_ack=False),
            "shift reversed": lambda p: p["shifts"][0].update(
                minutes=-60, pay_cents=99999,
                ends_at="2026-02-02T09:00:00+00:00"),
            "order total inconsistent": lambda p:
                p["orders"][0].update(total_cents=1),
            "account over credit limit": lambda p:
                p["customers"][0].update(account_balance_cents=999999),
            "negative loyalty": lambda p:
                p["customers"][0].update(loyalty_points=-5),
            "package balance over face": lambda p:
                p["packages"][0].update(balance_cents=99999),
            "claim paid over approved": lambda p:
                p["claims"][0].update(status="paid",
                                      approved_cents=100,
                                      paid_cents=5000),
            "duplicate tag": lambda p: p["garments"].append({
                **copy.deepcopy(p["garments"][0]), "id": 99}),
            "duplicate ticket": lambda p: p["orders"].append({
                **copy.deepcopy(p["orders"][0]), "id": 99}),
            "duplicate invoice number": lambda p:
                p["invoices"].append({
                    **copy.deepcopy(p["invoices"][0]), "id": 99,
                    "order_id": order2["id"], "status": "void"}),
        }
        # The unmutated backup restores cleanly.
        clean = LaundryService(":memory:")
        io_csv.restore(clean, json.dumps(base), confirm_wipe=True)
        clean.close()
        for name, mutate in mutations.items():
            with self.subTest(mutation=name):
                payload = copy.deepcopy(base)
                mutate(payload)
                target = LaundryService(":memory:")
                with self.assertRaises(ValidationError):
                    io_csv.restore(target, json.dumps(payload),
                                   confirm_wipe=True)
                target.close()

    def test_m2_delicate_ack_cannot_be_bypassed(self):
        with self.assertRaises(LaundryError):
            self.svc.create_order(self.customer["id"], [{
                "garment_type": "dress", "service_type": "dry-clean",
                "quantity": 1, "fabric": "silk", "delicate": False,
                "unit_price_cents": 500}])
        with self.assertRaises(LaundryError):
            self.svc.create_order(self.customer["id"], [{
                "garment_type": "leather-jacket",
                "service_type": "leather-special", "quantity": 1,
                "fabric": "cotton", "delicate": False}])
        header = ("customer_id,garment_type,service_type,quantity,"
                  "weight_grams,color_group,fabric,unit_price_cents,"
                  "rush,tag_code")
        result = io_csv.import_orders(
            self.svc,
            f"{header}\n{self.customer['id']},dress,dry-clean,1,0,"
            "colors,silk,500,standard,\n")
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)
        result = io_csv.import_orders(
            self.svc,
            f"{header},delicate_ack\n{self.customer['id']},dress,"
            "dry-clean,1,0,colors,silk,500,standard,,true\n")
        self.assertEqual(result["imported"], 1)
        garment = self.svc.list_garments()[0]
        self.assertTrue(garment["delicate"])
        self.assertTrue(garment["delicate_ack"])

    def test_m3_qc_subset_pass_rejected(self):
        order = self.make_order(garments=two_lines())
        self.advance_to(order["id"], "quality-check")
        garments = self.svc.order_garments(order["id"])
        with self.assertRaises(LaundryError):
            self.svc.record_qc(order["id"], "pass",
                               garment_ids=[garments[0]["id"]])
        self.assertEqual(self.svc.get_order(order["id"])["status"],
                         "quality-check")
        self.svc.record_qc(
            order["id"], "pass",
            garment_ids=[g["id"] for g in garments])
        self.assertEqual(self.svc.get_order(order["id"])["status"],
                         "ready")

    def test_m4_unpaid_partial_pickup_blocked(self):
        order = self.make_ready_order(garments=two_lines())
        garments = self.svc.order_garments(order["id"])
        with self.assertRaises(LaundryError):
            self.svc.pickup_order(order["id"],
                                  garment_ids=[garments[0]["id"]])
        # Putting the balance on account charges it exactly once
        # across both partial handovers.
        self.svc.pickup_order(order["id"],
                              garment_ids=[garments[0]["id"]],
                              allow_balance=True)
        self.svc.pickup_order(order["id"],
                              garment_ids=[garments[1]["id"]],
                              allow_balance=True)
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])
            ["account_balance_cents"], 1300)
        self.assertEqual(self.svc.get_order(order["id"])["status"],
                         "picked-up")

    def test_m5_lost_and_damaged_garments_do_not_strand_orders(self):
        order = self.make_ready_order(garments=two_lines())
        self.pay_full(order["id"])
        garments = self.svc.order_garments(order["id"])
        self.svc.pickup_order(order["id"],
                              garment_ids=[garments[0]["id"]])
        with self.assertRaises(LaundryError):
            self.svc.deliver_order(order["id"])
        self.svc.mark_garment_lost(garments[1]["id"])
        self.assertEqual(self.svc.get_order(order["id"])["status"],
                         "picked-up")

        order2 = self.make_ready_order(garments=two_lines())
        self.pay_full(order2["id"])
        garments2 = self.svc.order_garments(order2["id"])
        self.svc.mark_garment_damaged(garments2[1]["id"])
        self.svc.pickup_order(order2["id"])
        # Damaged garment is still outstanding, order not complete.
        after = self.svc.get_order(order2["id"])
        self.assertEqual(after["status"], "ready")
        self.assertIn(garments2[1]["id"],
                      after["outstanding_garment_ids"])
        # Handing it back explicitly completes the order.
        self.svc.pickup_order(order2["id"],
                              garment_ids=[garments2[1]["id"]])
        self.assertEqual(self.svc.get_order(order2["id"])["status"],
                         "picked-up")

    def test_m6_loads_revalidated_at_start_and_complete(self):
        order = self.make_order()
        self.advance_to(order["id"], "sorting")
        garment = self.svc.order_garments(order["id"])[0]
        load = self.svc.create_load(self.drycleaner["id"],
                                    [garment["id"]])
        self.advance_to(order["id"], "ready")
        self.pay_full(order["id"])
        self.svc.pickup_order(order["id"])
        with self.assertRaises(LaundryError):
            self.svc.start_load(load["id"])
        self.assertEqual(
            self.svc.order_garments(order["id"])[0]["status"],
            "picked-up")

        order2 = self.make_order()
        self.advance_to(order2["id"], "sorting")
        garment2 = self.svc.order_garments(order2["id"])[0]
        load2 = self.svc.create_load(self.drycleaner["id"],
                                     [garment2["id"]])
        self.svc.update_machine(self.drycleaner["id"],
                                capacity_grams=10)
        with self.assertRaises(LaundryError):
            self.svc.start_load(load2["id"])
        self.svc.update_machine(self.drycleaner["id"],
                                capacity_grams=15000)
        self.svc.start_load(load2["id"])
        self.svc.mark_garment_lost(garment2["id"])
        with self.assertRaises(LaundryError):
            self.svc.complete_load(load2["id"])
        # A running load that can never complete can be cancelled.
        self.svc.cancel_load(load2["id"])
        self.assertEqual(self.svc.get_load(load2["id"])["status"],
                         "cancelled")

    def test_m7_cancel_returns_package_credit_and_points(self):
        package = self.svc.sell_package(self.customer["id"], 10000,
                                        9000)
        self.svc.adjust_loyalty(self.customer["id"], 200,
                                reason="test")
        order = self.make_order()
        self.svc.apply_package(package["id"], order["id"], 500)
        self.svc.redeem_loyalty(order["id"], 100)
        self.svc.add_payment(300, order_id=order["id"], method="cash",
                             kind="deposit")
        self.svc.cancel_order(order["id"])
        self.assertEqual(
            self.svc.get_package(package["id"])["balance_cents"],
            10000)
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])
            ["loyalty_points"], 200)
        # The cash deposit stays refundable after cancellation.
        self.svc.add_refund(order["id"], 300, method="cash")

    def test_m8_delivery_fee_is_charged_and_reversed(self):
        order = self.make_ready_order()
        self.pay_full(order["id"])
        stop = self.svc.schedule_delivery(
            order["id"], "delivery", "2026-02-03T10:00:00+00:00")
        self.assertEqual(stop["fee_cents"], 700)
        self.assertEqual(
            self.svc.get_order(order["id"])["balance_due_cents"], 700)
        with self.assertRaises(LaundryError):
            self.svc.set_delivery_status(stop["id"], "completed")
        self.svc.add_payment(700, order_id=order["id"], method="cash")
        self.svc.set_delivery_status(stop["id"], "completed")
        self.assertEqual(self.svc.get_order(order["id"])["status"],
                         "delivered")

        order2 = self.make_order()
        stop2 = self.svc.schedule_delivery(
            order2["id"], "pickup", "2026-02-03T10:00:00+00:00")
        self.assertEqual(
            self.svc.get_order(order2["id"])["balance_due_cents"],
            2000)
        self.svc.set_delivery_status(stop2["id"], "cancelled")
        self.assertEqual(
            self.svc.get_order(order2["id"])["balance_due_cents"],
            1300)

    def test_m9_claim_cap_is_aggregate(self):
        order = self.make_order()
        claim = self.svc.add_claim(order["id"], "loss", "lost", 13000)
        self.svc.set_claim_status(claim["id"], "approved",
                                  approved_cents=13000)
        self.svc.pay_claim(claim["id"], 13000)
        for _ in range(2):
            extra = self.svc.add_claim(order["id"], "loss", "lost",
                                       13000)
            with self.assertRaises(LaundryError):
                self.svc.set_claim_status(extra["id"], "approved",
                                          approved_cents=13000)
        cancelled = self.make_order()
        self.svc.cancel_order(cancelled["id"])
        with self.assertRaises(LaundryError):
            self.svc.add_claim(cancelled["id"], "loss", "x", 100)

    def test_m10_cash_out_events_recorded_for_end_of_day(self):
        package = self.svc.sell_package(self.customer["id"], 10000,
                                        9000)
        order = self.make_order()
        self.svc.apply_package(package["id"], order["id"], 500)
        result = self.svc.cancel_package(package["id"],
                                         refund_unused=True)
        self.assertEqual(result["refund_cents"], 8550)
        payouts = self.svc.list_payouts(kind="package-refund")
        self.assertEqual(len(payouts), 1)
        self.assertEqual(payouts[0]["amount_cents"], 8550)

        ready = self.make_ready_order()
        self.pay_full(ready["id"])
        claim = self.svc.add_claim(ready["id"], "damage", "x", 500)
        self.svc.set_claim_status(claim["id"], "approved",
                                  approved_cents=500)
        self.svc.pay_claim(claim["id"], 500, method="cash")
        day = self.reports.end_of_day()
        self.assertEqual(day["payouts_cents"], 8550 + 500)
        # 9000 package + 1300 order cash in, payouts out.
        self.assertEqual(day["cash_expected_cents"],
                         9000 + 1300 - 8550 - 500)

    def test_m11_invoice_tracks_storage_fees(self):
        order = self.make_ready_order()
        invoice = self.svc.create_invoice(order["id"])
        self.advance_clock(days=20)
        self.svc.accrue_storage_fees()
        self.assertEqual(
            self.svc.get_order(order["id"])["balance_due_cents"], 2600)
        self.assertEqual(
            self.svc.get_invoice(invoice["id"])["total_cents"], 2600)
        self.svc.set_invoice_status(invoice["id"], "paid")
        payments = self.svc.list_payments(order_id=order["id"])
        self.assertEqual([p["amount_cents"] for p in payments],
                         [2600])

    def test_m11_supplementary_invoice_for_later_charges(self):
        order = self.make_ready_order()
        invoice = self.svc.create_invoice(order["id"])
        self.svc.set_invoice_status(invoice["id"], "paid")
        self.svc.schedule_delivery(order["id"], "delivery",
                                   "2026-02-03T10:00:00+00:00")
        extra = self.svc.create_invoice(order["id"])
        self.assertEqual(extra["total_cents"], 700)
        self.svc.set_invoice_status(extra["id"], "paid")
        self.assertEqual(
            self.svc.get_order(order["id"])["balance_due_cents"], 0)

    def test_m12_second_writer_is_seen_and_not_lost(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "shop.json")
            first = LaundryService(path)
            first.add_customer("First", phone="555-0001")
            second = LaundryService(path)
            second.add_customer("Second", phone="555-0002")
            self.assertIn("Second", render_customers(first))
            # Backup from the stale instance sees the new record too.
            self.assertIn("Second", io_csv.backup(first))
            first.add_customer("Third", phone="555-0003")
            third = LaundryService(path)
            self.assertEqual(
                [c["name"] for c in third.list_customers()],
                ["First", "Second", "Third"])
            first.close()
            second.close()
            third.close()

    def test_m13_dashboard_refuses_non_loopback_bind(self):
        for host in ("0.0.0.0", "::", "192.168.1.10", "example.com"):
            with self.subTest(host=host):
                with self.assertRaises(ValidationError):
                    make_server(self.svc, host=host, port=0)
        server = make_server(self.svc, host="127.0.0.1", port=0)
        server.server_close()


class MinorFixTests(LaundryTestCase):
    def test_m1_idempotency_replay_with_different_amount(self):
        package = self.svc.sell_package(self.customer["id"], 10000,
                                        9000)
        order = self.make_order()
        self.svc.apply_package(package["id"], order["id"], 500,
                               idempotency_key="K")
        with self.assertRaises(LaundryError):
            self.svc.apply_package(package["id"], order["id"], 800,
                                   idempotency_key="K")
        replay = self.svc.apply_package(package["id"], order["id"],
                                        500, idempotency_key="K")
        self.assertTrue(replay["already_applied"])

    def test_m2_storage_future_accrual_and_early_warning(self):
        order = self.make_ready_order()
        with self.assertRaises(LaundryError):
            self.svc.accrue_storage_fees(
                as_of=self._now + timedelta(days=365))
        with self.assertRaises(LaundryError):
            self.svc.record_unclaimed_warning(order["id"])
        self.advance_clock(days=8)
        self.svc.record_unclaimed_warning(order["id"])

    def test_m3_load_plan_mixed_bags_planned_alone(self):
        order = self.make_order(garments=[
            {"garment_type": "shirt", "service_type": "wash",
             "quantity": 1, "color_group": "mixed",
             "fabric": "cotton"},
            {"garment_type": "shirt", "service_type": "wash",
             "quantity": 1, "color_group": "mixed",
             "fabric": "cotton"}])
        self.advance_to(order["id"], "sorting")
        plan = self.svc.plan_loads(self.washer["id"])
        self.assertEqual(len(plan), 2)
        for batch in plan:
            self.assertEqual(len(batch["garment_ids"]), 1)
            # Every planned batch is actually creatable.
            self.svc.create_load(self.washer["id"],
                                 batch["garment_ids"])

    def test_m4_payroll_leaks_closed(self):
        order = self.make_order()
        garment = self.svc.order_garments(order["id"])[0]
        with self.assertRaises(LaundryError):
            self.svc.record_piece_work(self.presser["id"],
                                       [garment["id"]])
        self.advance_to(order["id"], "pressing")
        self.svc.mark_garment_lost(garment["id"])
        with self.assertRaises(LaundryError):
            self.svc.record_piece_work(self.presser["id"],
                                       [garment["id"]])

        ready = self.make_ready_order()
        self.svc.add_payment(1300, order_id=ready["id"],
                             method="cash",
                             staff_id=self.counter_staff["id"])
        self.svc.add_refund(ready["id"], 1300, method="cash")
        row = self.svc.payroll(staff_id=self.counter_staff["id"])[0]
        self.assertEqual(row["commission_cents"], 0)
        self.assertEqual(row["collected_cents"], 0)

        shift = self.svc.add_shift(self.presser["id"],
                                   "2026-02-02T10:00:00+00:00",
                                   "2026-02-02T10:00:59+00:00")
        self.assertEqual(shift["minutes"], 1)
        self.assertGreater(shift["pay_cents"], 0)

    def test_m5_jpy_loyalty_per_whole_unit(self):
        self.svc.update_settings(currency="JPY")
        order = self.make_ready_order()
        self.pay_full(order["id"])
        self.svc.pickup_order(order["id"])
        self.assertEqual(
            self.svc.get_customer(self.customer["id"])
            ["loyalty_points"], 1300)

    def test_m6_totals_cannot_exceed_money_cap(self):
        with self.assertRaises(LaundryError):
            self.svc.create_order(self.customer["id"], [{
                "garment_type": "shirt", "service_type": "dry-clean",
                "quantity": 1000, "unit_price_cents": 10 ** 12}])

    def test_m7_csv_quirks(self):
        result = io_csv.import_customers(
            self.svc,
            "name, phone, email, address, zone, starch, fragrance,"
            " allergy_notes, preferences, credit_limit_cents, notes\n"
            "Spaced Person, 555-7777, spaced@example.com,,,,,,,0,\n")
        self.assertEqual(result["imported"], 1)
        header = ("customer_id,garment_type,service_type,quantity,"
                  "weight_grams,color_group,fabric,unit_price_cents,"
                  "rush,tag_code")
        result = io_csv.import_orders(
            self.svc,
            f"{header}\n{self.customer['id']},shirt,dry-clean,1_0,0,"
            "whites,cotton,650,standard,\n")
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)
        self.svc.add_customer("'=literal", phone="555-8888")
        exported = io_csv.export_customers(self.svc)
        other = LaundryService(":memory:")
        io_csv.import_customers(other, exported, skip_duplicates=True)
        self.assertIn("'=literal",
                      [c["name"] for c in other.list_customers()])
        other.close()

    def _cli(self, db, *args):
        out, err = io.StringIO(), io.StringIO()
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["--db", db, *args])
        except SystemExit as exc:  # argparse clean error exit
            code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_m8_cli_clean_errors_no_tracebacks(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "shop.json")
            self.assertEqual(self._cli(db, "demo")[0], 0)
            for args in (("machine-add", "X", "washer", "nan"),
                         ("machine-add", "X", "washer", "inf"),
                         ("restore", tmp),
                         ("import-customers", tmp)):
                code, _out, err = self._cli(db, *args)
                self.assertNotEqual(code, 0, args)
                self.assertNotIn("Traceback", err)
            sparse = empty_data()
            sparse["customers"] = [{"id": 1}]
            bad_db = os.path.join(tmp, "bad.json")
            with open(bad_db, "w", encoding="utf-8") as handle:
                json.dump(sparse, handle)
            code, _out, err = self._cli(bad_db, "report", "summary")
            self.assertEqual(code, 1)
            self.assertNotIn("Traceback", err)

    def test_m9_export_refuses_to_overwrite_live_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "shop.json")
            self.assertEqual(self._cli(db, "demo")[0], 0)
            for args in (("export-customers", "--out", db),
                         ("backup", "--out", db),
                         ("export-orders", "--out",
                          os.path.join(tmp, ".", "shop.json"))):
                code, _out, err = self._cli(db, *args)
                self.assertEqual(code, 1, args)
                self.assertIn("refusing to overwrite", err)
            link = os.path.join(tmp, "link.json")
            os.symlink(db, link)
            code, _out, err = self._cli(
                db, "export-customers", "--out", link)
            self.assertEqual(code, 1)
            self.assertIn("refusing to overwrite", err)
            # The database is intact.
            self.assertEqual(self._cli(db, "report", "summary")[0], 0)

    def test_m10_phone_uniqueness_ignores_formatting(self):
        with self.assertRaises(LaundryError):
            self.svc.add_customer("Dup", phone="5550101")
        with self.assertRaises(LaundryError):
            self.svc.add_customer("Dup", phone="(555) 0101")

    def test_m11_readme_example_session_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "shop.json")
            session = [
                ("demo",),
                ("customer-add", "Maya Chen", "--phone", "555-0205",
                 "--zone", "north", "--starch", "light"),
                ("order-create", "5", "--garment-type", "shirt",
                 "--service", "dry-clean", "--quantity", "3"),
                ("order-advance", "5"),
                ("load-plan", "4"),
                ("order-advance", "5"),
                ("order-advance", "5"),
                ("order-advance", "5"),
                ("order-qc", "5", "pass"),
                ("payment-add", "19.50", "--order", "5",
                 "--method", "card"),
                ("order-pickup", "5"),
                ("report", "end-of-day"),
            ]
            for args in session:
                code, _out, err = self._cli(db, *args)
                self.assertEqual(code, 0, f"{args}: {err}")
        with open(os.path.join(ROOT, "README.md"),
                  encoding="utf-8") as handle:
            readme = handle.read()
        self.assertIn('customer-add "Maya Chen" --phone 555-0205',
                      readme)
        self.assertIn("over-large discount is rejected", readme)
        with open(os.path.join(ROOT, "run.bat"),
                  encoding="utf-8") as handle:
            run_bat = handle.read()
        self.assertIn("py -3", run_bat)
        self.assertIn("WindowsApps", run_bat)

    def test_m12_invoice_pay_validates_method_when_nothing_due(self):
        order = self.make_ready_order()
        self.pay_full(order["id"])
        invoice = self.svc.create_invoice(order["id"])
        with self.assertRaises(LaundryError):
            self.svc.set_invoice_status(invoice["id"], "paid",
                                        method="bogus")


class FixInteractionTests(LaundryTestCase):
    def test_claim_cap_survives_setting_change_and_backup(self):
        order = self.make_order()
        claim = self.svc.add_claim(order["id"], "loss", "lost", 13000)
        self.svc.update_settings(claim_cap_multiple="5")
        payload = io_csv.backup(self.svc)
        other = LaundryService(":memory:")
        io_csv.restore(other, payload)
        restored = other.get_claim(claim["id"])
        self.assertEqual(restored["cap_cents"], 13000)
        self.assertEqual(restored["cap_multiple"], 10)
        other.close()

    def test_supplementary_invoice_backup_restores(self):
        order = self.make_ready_order()
        invoice = self.svc.create_invoice(order["id"])
        self.svc.set_invoice_status(invoice["id"], "paid")
        self.svc.schedule_delivery(order["id"], "delivery",
                                   "2026-02-03T10:00:00+00:00")
        self.svc.create_invoice(order["id"])
        other = LaundryService(":memory:")
        io_csv.restore(other, io_csv.backup(self.svc))
        self.assertEqual(len(other.list_invoices(order_id=order["id"])),
                         2)
        other.close()
