"""Tests for repairdesk.services, repairdesk.reports, repairdesk.io_csv.

All tests run against the real SQLite ``Store`` (in memory), so the
business rules are verified end to end including stock atomicity and
event auditing.
"""

import unittest
from datetime import date, timedelta

from repairdesk import io_csv, reports, services
from repairdesk.errors import ConflictError, NotFoundError, ValidationError
from repairdesk.store import Store


def make_store() -> Store:
    return Store(":memory:")


def make_device(store, name="Customer One", email="one@example.com"):
    customer = services.add_customer(store, name, email)
    device = services.add_device(
        store, customer["id"], "phone", "Brand", "Model", ""
    )
    return customer, device


def open_ticket(store, device_id, **kwargs):
    kwargs.setdefault("received_on", "2026-01-05")
    return services.open_ticket(store, device_id, "broken screen", **kwargs)


def walk(store, ticket_id, *statuses, on_date=None):
    ticket = None
    for status in statuses:
        ticket = services.change_status(
            store, ticket_id, status, on_date=on_date
        )
    return ticket


def deliver(store, ticket_id, on_date="2026-01-09"):
    return walk(
        store,
        ticket_id,
        "diagnosing",
        "in_repair",
        "quality_check",
        "ready",
        "delivered",
        on_date=on_date,
    )


class TestCustomersTechniciansDevicesParts(unittest.TestCase):
    def setUp(self):
        self.store = make_store()

    def test_customer_duplicate_email_case_insensitive(self):
        services.add_customer(self.store, "A", "Person@Example.com")
        with self.assertRaises(ConflictError):
            services.add_customer(self.store, "B", "person@example.COM")

    def test_customer_empty_emails_do_not_collide(self):
        services.add_customer(self.store, "A")
        services.add_customer(self.store, "B")
        self.assertEqual(len(self.store.list_customers()), 2)

    def test_customer_invalid_email_and_name(self):
        with self.assertRaises(ValidationError):
            services.add_customer(self.store, "A", "not-an-email")
        with self.assertRaises(ValidationError):
            services.add_customer(self.store, "   ")

    def test_archive_customer_blocked_by_open_ticket(self):
        customer, device = make_device(self.store)
        ticket = open_ticket(self.store, device["id"])
        with self.assertRaises(ConflictError):
            services.archive_customer(self.store, customer["id"])
        services.change_status(self.store, ticket["id"], "cancelled")
        archived = services.archive_customer(self.store, customer["id"])
        self.assertEqual(archived["archived"], 1)
        # Archiving again is a no-op, not an error.
        self.assertEqual(
            services.archive_customer(self.store, customer["id"])["archived"], 1
        )

    def test_archive_unknown_customer(self):
        with self.assertRaises(NotFoundError):
            services.archive_customer(self.store, 999)

    def test_technician_bounds_and_archive_guard(self):
        with self.assertRaises(ValidationError):
            services.add_technician(self.store, "T", max_open_tickets=0)
        with self.assertRaises(ValidationError):
            services.add_technician(self.store, "T", max_open_tickets=201)
        tech = services.add_technician(self.store, "Tech", "phones", 5)
        _, device = make_device(self.store)
        ticket = open_ticket(self.store, device["id"], technician_id=tech["id"])
        with self.assertRaises(ConflictError):
            services.archive_technician(self.store, tech["id"])
        deliver(self.store, ticket["id"])
        self.assertEqual(
            services.archive_technician(self.store, tech["id"])["archived"], 1
        )

    def test_device_serial_duplicate_case_insensitive(self):
        customer, _ = make_device(self.store)
        services.add_device(self.store, customer["id"], "laptop", serial="ABC123")
        with self.assertRaises(ConflictError):
            services.add_device(
                self.store, customer["id"], "tablet", serial="abc123"
            )
        # Empty serials never collide.
        services.add_device(self.store, customer["id"], "tablet")
        services.add_device(self.store, customer["id"], "tablet")

    def test_device_for_archived_customer_refused(self):
        customer = services.add_customer(self.store, "Gone")
        services.archive_customer(self.store, customer["id"])
        with self.assertRaises(ConflictError):
            services.add_device(self.store, customer["id"], "phone")

    def test_archive_device_blocked_by_open_ticket(self):
        _, device = make_device(self.store)
        open_ticket(self.store, device["id"])
        with self.assertRaises(ConflictError):
            services.archive_device(self.store, device["id"])

    def test_part_sku_duplicate_case_insensitive(self):
        services.add_part(self.store, "SCR-01", "Screen", 1000, 3, 1)
        with self.assertRaises(ConflictError):
            services.add_part(self.store, "scr-01", "Other screen", 1000)

    def test_restock_and_low_stock(self):
        low = services.add_part(self.store, "BAT-01", "Battery", 500, 1, 3)
        services.add_part(self.store, "SCR-01", "Screen", 1000, 10, 2)
        archived = services.add_part(self.store, "OLD-01", "Old", 100, 0, 5)
        services.archive_part(self.store, archived["id"])
        rows = services.low_stock(self.store)
        self.assertEqual([r["sku"] for r in rows], ["BAT-01"])
        restocked = services.restock_part(self.store, low["id"], 10)
        self.assertEqual(restocked["stock_qty"], 11)
        self.assertEqual(services.low_stock(self.store), [])
        with self.assertRaises(ValidationError):
            services.restock_part(self.store, low["id"], 0)


class TestOpenTicketAndAssignment(unittest.TestCase):
    def setUp(self):
        self.store = make_store()
        self.customer, self.device = make_device(self.store)

    def test_due_date_defaults_by_priority(self):
        expected = {
            "urgent": "2026-01-06",
            "high": "2026-01-08",
            "normal": "2026-01-12",
            "low": "2026-01-19",
        }
        for priority, due in expected.items():
            ticket = open_ticket(
                self.store, self.device["id"], priority=priority
            )
            self.assertEqual(ticket["due_on"], due, priority)
            self.assertEqual(ticket["status"], "received")

    def test_explicit_due_before_received_rejected(self):
        with self.assertRaises(ValidationError):
            open_ticket(self.store, self.device["id"], due_on="2026-01-04")

    def test_open_on_archived_device_refused(self):
        services.archive_device(self.store, self.device["id"])
        with self.assertRaises(ConflictError):
            open_ticket(self.store, self.device["id"])

    def test_open_unknown_device_and_technician(self):
        with self.assertRaises(NotFoundError):
            open_ticket(self.store, 999)
        with self.assertRaises(NotFoundError):
            open_ticket(self.store, self.device["id"], technician_id=999)

    def test_capacity_enforced_on_open_and_assign(self):
        tech = services.add_technician(self.store, "Solo", "", 1)
        first = open_ticket(
            self.store, self.device["id"], technician_id=tech["id"]
        )
        with self.assertRaises(ConflictError):
            open_ticket(self.store, self.device["id"], technician_id=tech["id"])
        second = open_ticket(self.store, self.device["id"])
        with self.assertRaises(ConflictError):
            services.assign_ticket(self.store, second["id"], tech["id"])
        # Once the first ticket closes, capacity frees up.
        services.change_status(self.store, first["id"], "cancelled")
        assigned = services.assign_ticket(self.store, second["id"], tech["id"])
        self.assertEqual(assigned["technician_id"], tech["id"])

    def test_assign_archived_technician_refused(self):
        tech = services.add_technician(self.store, "Retired")
        services.archive_technician(self.store, tech["id"])
        ticket = open_ticket(self.store, self.device["id"])
        with self.assertRaises(ConflictError):
            services.assign_ticket(self.store, ticket["id"], tech["id"])

    def test_reassign_and_unassign(self):
        tech_a = services.add_technician(self.store, "A")
        tech_b = services.add_technician(self.store, "B")
        ticket = open_ticket(
            self.store, self.device["id"], technician_id=tech_a["id"]
        )
        moved = services.assign_ticket(self.store, ticket["id"], tech_b["id"])
        self.assertEqual(moved["technician_id"], tech_b["id"])
        # Reassigning to the same technician is a no-op.
        same = services.assign_ticket(self.store, ticket["id"], tech_b["id"])
        self.assertEqual(same["technician_id"], tech_b["id"])
        unassigned = services.assign_ticket(self.store, ticket["id"], None)
        self.assertIsNone(unassigned["technician_id"])

    def test_assign_terminal_ticket_refused(self):
        tech = services.add_technician(self.store, "A")
        ticket = open_ticket(self.store, self.device["id"])
        deliver(self.store, ticket["id"])
        with self.assertRaises(ConflictError):
            services.assign_ticket(self.store, ticket["id"], tech["id"])


class TestWorkflowAndEstimate(unittest.TestCase):
    def setUp(self):
        self.store = make_store()
        _, self.device = make_device(self.store)
        self.ticket = open_ticket(self.store, self.device["id"])

    def test_illegal_transitions(self):
        for target in ("in_repair", "ready", "delivered", "received"):
            with self.assertRaises(ConflictError, msg=target):
                services.change_status(self.store, self.ticket["id"], target)
        with self.assertRaises(ValidationError):
            services.change_status(self.store, self.ticket["id"], "bogus")

    def test_full_happy_path_and_delivered_on(self):
        ticket = deliver(self.store, self.ticket["id"], on_date="2026-01-09")
        self.assertEqual(ticket["status"], "delivered")
        self.assertEqual(ticket["delivered_on"], "2026-01-09")
        with self.assertRaises(ConflictError):
            services.change_status(self.store, self.ticket["id"], "in_repair")

    def test_delivered_before_received_rejected(self):
        walk(
            self.store,
            self.ticket["id"],
            "diagnosing",
            "in_repair",
            "quality_check",
            "ready",
        )
        with self.assertRaises(ValidationError):
            services.change_status(
                self.store,
                self.ticket["id"],
                "delivered",
                on_date="2026-01-01",
            )

    def test_approval_gate_from_awaiting_approval(self):
        walk(self.store, self.ticket["id"], "diagnosing")
        services.set_estimate(self.store, self.ticket["id"], 15000)
        walk(self.store, self.ticket["id"], "awaiting_approval")
        with self.assertRaises(ConflictError):
            services.change_status(self.store, self.ticket["id"], "in_repair")
        services.approve_estimate(self.store, self.ticket["id"])
        moved = services.change_status(self.store, self.ticket["id"], "in_repair")
        self.assertEqual(moved["status"], "in_repair")

    def test_diagnosing_to_repair_without_estimate_allowed(self):
        walk(self.store, self.ticket["id"], "diagnosing")
        moved = services.change_status(self.store, self.ticket["id"], "in_repair")
        self.assertEqual(moved["status"], "in_repair")

    def test_diagnosing_to_repair_with_unapproved_estimate_blocked(self):
        walk(self.store, self.ticket["id"], "diagnosing")
        services.set_estimate(self.store, self.ticket["id"], 15000)
        with self.assertRaises(ConflictError):
            services.change_status(self.store, self.ticket["id"], "in_repair")

    def test_approve_without_estimate_and_estimate_change_resets(self):
        with self.assertRaises(ConflictError):
            services.approve_estimate(self.store, self.ticket["id"])
        services.set_estimate(self.store, self.ticket["id"], 10000)
        approved = services.approve_estimate(self.store, self.ticket["id"])
        self.assertEqual(approved["estimate_approved"], 1)
        changed = services.set_estimate(self.store, self.ticket["id"], 12000)
        self.assertEqual(changed["estimate_approved"], 0)
        # Setting the same estimate again keeps the (reset) state, and
        # approving twice is a no-op.
        services.approve_estimate(self.store, self.ticket["id"])
        again = services.approve_estimate(self.store, self.ticket["id"])
        self.assertEqual(again["estimate_approved"], 1)

    def test_estimate_and_labor_on_terminal_ticket_refused(self):
        deliver(self.store, self.ticket["id"])
        with self.assertRaises(ConflictError):
            services.set_estimate(self.store, self.ticket["id"], 100)
        with self.assertRaises(ConflictError):
            services.set_labor(self.store, self.ticket["id"], 100)

    def test_negative_amounts_rejected(self):
        with self.assertRaises(ValidationError):
            services.set_estimate(self.store, self.ticket["id"], -1)
        with self.assertRaises(ValidationError):
            services.set_labor(self.store, self.ticket["id"], -5)


class TestPartsPaymentsTotals(unittest.TestCase):
    def setUp(self):
        self.store = make_store()
        _, self.device = make_device(self.store)
        self.ticket = open_ticket(self.store, self.device["id"])
        self.part = services.add_part(
            self.store, "SCR-01", "Screen", 10000, 5, 1
        )

    def stock(self):
        return self.store.get_part(self.part["id"])["stock_qty"]

    def test_add_part_decrements_stock_and_snapshots_price(self):
        line = services.add_part_to_ticket(
            self.store, self.ticket["id"], self.part["id"], 2
        )
        self.assertEqual(line["qty"], 2)
        self.assertEqual(line["unit_price_cents"], 10000)
        self.assertEqual(self.stock(), 3)
        # A later price change does not rewrite the snapshot or total.
        self.store.update_part(self.part["id"], unit_price_cents=20000)
        self.assertEqual(
            services.ticket_total_cents(self.store, self.ticket["id"]), 20000
        )

    def test_add_same_part_merges_at_same_price(self):
        services.add_part_to_ticket(self.store, self.ticket["id"], self.part["id"], 1)
        line = services.add_part_to_ticket(
            self.store, self.ticket["id"], self.part["id"], 2
        )
        self.assertEqual(line["qty"], 3)
        self.assertEqual(self.stock(), 2)

    def test_add_same_part_at_new_price_requires_remove_first(self):
        services.add_part_to_ticket(self.store, self.ticket["id"], self.part["id"], 1)
        self.store.update_part(self.part["id"], unit_price_cents=20000)
        with self.assertRaises(ConflictError) as ctx:
            services.add_part_to_ticket(
                self.store, self.ticket["id"], self.part["id"], 1
            )
        self.assertIn("remove", str(ctx.exception))
        self.assertEqual(self.stock(), 4)  # failed add changed nothing
        services.remove_part_from_ticket(
            self.store, self.ticket["id"], self.part["id"]
        )
        line = services.add_part_to_ticket(
            self.store, self.ticket["id"], self.part["id"], 1
        )
        self.assertEqual(line["unit_price_cents"], 20000)

    def test_insufficient_stock_changes_nothing(self):
        with self.assertRaises(ConflictError):
            services.add_part_to_ticket(
                self.store, self.ticket["id"], self.part["id"], 6
            )
        self.assertEqual(self.stock(), 5)
        self.assertEqual(self.store.list_ticket_parts(self.ticket["id"]), [])

    def test_remove_part_returns_stock(self):
        services.add_part_to_ticket(self.store, self.ticket["id"], self.part["id"], 2)
        services.remove_part_from_ticket(
            self.store, self.ticket["id"], self.part["id"]
        )
        self.assertEqual(self.stock(), 5)
        with self.assertRaises(NotFoundError):
            services.remove_part_from_ticket(
                self.store, self.ticket["id"], self.part["id"]
            )

    def test_archived_part_cannot_be_added_but_line_survives(self):
        services.add_part_to_ticket(self.store, self.ticket["id"], self.part["id"], 1)
        # Archiving a part used on an open ticket is allowed.
        services.archive_part(self.store, self.part["id"])
        with self.assertRaises(ConflictError):
            services.add_part_to_ticket(
                self.store, self.ticket["id"], self.part["id"], 1
            )
        # Removing the existing line still returns stock.
        services.remove_part_from_ticket(
            self.store, self.ticket["id"], self.part["id"]
        )
        self.assertEqual(self.stock(), 5)

    def test_cancel_returns_parts_exactly_once(self):
        services.add_part_to_ticket(self.store, self.ticket["id"], self.part["id"], 2)
        services.set_labor(self.store, self.ticket["id"], 3000)
        cancelled = services.change_status(
            self.store, self.ticket["id"], "cancelled"
        )
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(self.stock(), 5)
        lines = self.store.list_ticket_parts(self.ticket["id"])
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["stock_returned"], 1)
        # Returned parts no longer charge; labor still counts in total.
        self.assertEqual(
            services.ticket_total_cents(self.store, self.ticket["id"]), 3000
        )
        # Terminal: a second cancel (and any part change) is impossible.
        with self.assertRaises(ConflictError):
            services.change_status(self.store, self.ticket["id"], "cancelled")
        self.assertEqual(self.stock(), 5)
        kinds = [e["kind"] for e in self.store.list_events(self.ticket["id"])]
        self.assertIn("parts_returned", kinds)

    def test_payments_totals_and_overpayment_credit(self):
        services.add_part_to_ticket(self.store, self.ticket["id"], self.part["id"], 1)
        services.set_labor(self.store, self.ticket["id"], 5000)
        self.assertEqual(
            services.ticket_total_cents(self.store, self.ticket["id"]), 15000
        )
        payment = services.record_payment(
            self.store, self.ticket["id"], 6000,
            paid_on="2026-01-06", method="card", note="deposit",
        )
        self.assertEqual(payment["amount_cents"], 6000)
        self.assertEqual(
            services.ticket_paid_cents(self.store, self.ticket["id"]), 6000
        )
        self.assertEqual(
            services.ticket_balance_cents(self.store, self.ticket["id"]), 9000
        )
        services.record_payment(
            self.store, self.ticket["id"], 10000, paid_on="2026-01-07"
        )
        self.assertEqual(
            services.ticket_balance_cents(self.store, self.ticket["id"]), -1000
        )

    def test_payment_validation(self):
        with self.assertRaises(ValidationError):
            services.record_payment(self.store, self.ticket["id"], 0)
        with self.assertRaises(ValidationError):
            services.record_payment(
                self.store, self.ticket["id"], 100, method="barter"
            )
        services.change_status(self.store, self.ticket["id"], "cancelled")
        with self.assertRaises(ConflictError):
            services.record_payment(self.store, self.ticket["id"], 100)

    def test_ticket_detail_structure(self):
        tech = services.add_technician(self.store, "Tech")
        services.assign_ticket(self.store, self.ticket["id"], tech["id"])
        services.add_part_to_ticket(self.store, self.ticket["id"], self.part["id"], 1)
        services.record_payment(self.store, self.ticket["id"], 4000,
                                paid_on="2026-01-06")
        detail = services.ticket_detail(self.store, self.ticket["id"])
        self.assertEqual(detail["ticket"]["id"], self.ticket["id"])
        self.assertEqual(detail["device"]["id"], self.device["id"])
        self.assertEqual(detail["customer"]["name"], "Customer One")
        self.assertEqual(detail["technician"]["id"], tech["id"])
        self.assertEqual(detail["parts"][0]["sku"], "SCR-01")
        self.assertEqual(detail["parts"][0]["line_total_cents"], 10000)
        self.assertEqual(len(detail["payments"]), 1)
        self.assertEqual(detail["total_cents"], 10000)
        self.assertEqual(detail["paid_cents"], 4000)
        self.assertEqual(detail["balance_cents"], 6000)
        kinds = [e["kind"] for e in detail["events"]]
        self.assertEqual(
            kinds, ["opened", "assigned", "part_added", "payment"]
        )


class TestWarranty(unittest.TestCase):
    def setUp(self):
        self.store = make_store()
        _, self.device = make_device(self.store)
        self.ticket = open_ticket(
            self.store, self.device["id"], warranty_days=90
        )
        deliver(self.store, self.ticket["id"], on_date="2026-01-09")

    def test_claim_within_warranty_is_zero_charge(self):
        claim = services.warranty_claim(
            self.store, self.ticket["id"], claim_on="2026-03-01",
            issue="screen flickers again",
        )
        self.assertEqual(claim["warranty_of_ticket_id"], self.ticket["id"])
        self.assertEqual(claim["priority"], "high")
        self.assertEqual(claim["issue"], "Warranty claim: screen flickers again")
        self.assertEqual(claim["device_id"], self.device["id"])
        part = services.add_part(self.store, "SCR-01", "Screen", 10000, 2, 0)
        line = services.add_part_to_ticket(
            self.store, claim["id"], part["id"], 1
        )
        self.assertEqual(line["unit_price_cents"], 0)
        self.assertEqual(self.store.get_part(part["id"])["stock_qty"], 1)
        with self.assertRaises(ConflictError):
            services.set_labor(self.store, claim["id"], 100)
        with self.assertRaises(ConflictError):
            services.set_estimate(self.store, claim["id"], 100)
        services.set_labor(self.store, claim["id"], 0)
        self.assertEqual(services.ticket_total_cents(self.store, claim["id"]), 0)
        self.assertEqual(
            services.ticket_balance_cents(self.store, claim["id"]), 0
        )
        original_kinds = [
            e["kind"] for e in self.store.list_events(self.ticket["id"])
        ]
        self.assertIn("warranty_claim", original_kinds)

    def test_claim_on_last_warranty_day_allowed(self):
        last_day = date(2026, 1, 9) + timedelta(days=90)
        claim = services.warranty_claim(
            self.store, self.ticket["id"], claim_on=last_day.isoformat()
        )
        self.assertEqual(claim["received_on"], last_day.isoformat())

    def test_claim_outside_warranty_refused(self):
        too_late = date(2026, 1, 9) + timedelta(days=91)
        with self.assertRaises(ConflictError):
            services.warranty_claim(
                self.store, self.ticket["id"], claim_on=too_late.isoformat()
            )

    def test_claim_requires_delivered_and_no_chaining(self):
        _, device2 = make_device(self.store, "Two", "two@example.com")
        open_t = open_ticket(self.store, device2["id"])
        with self.assertRaises(ConflictError):
            services.warranty_claim(self.store, open_t["id"],
                                    claim_on="2026-01-10")
        claim = services.warranty_claim(
            self.store, self.ticket["id"], claim_on="2026-02-01"
        )
        deliver(self.store, claim["id"], on_date="2026-02-05")
        with self.assertRaises(ConflictError):
            services.warranty_claim(
                self.store, claim["id"], claim_on="2026-02-06"
            )


class TestSeedDemo(unittest.TestCase):
    def test_seed_demo_scenario_and_refusal(self):
        store = make_store()
        summary = services.seed_demo(store)
        self.assertEqual(summary["customers"], 3)
        self.assertEqual(summary["tickets"], 5)
        dash = reports.dashboard(store)
        self.assertEqual(dash["overdue_count"], 1)
        self.assertEqual(dash["ready_count"], 1)
        self.assertGreater(dash["arrears_total_cents"], 0)
        self.assertGreaterEqual(dash["low_stock_count"], 1)
        # The delivered demo ticket is still in warranty.
        claim = services.warranty_claim(store, summary["delivered_ticket_id"])
        self.assertEqual(
            claim["warranty_of_ticket_id"], summary["delivered_ticket_id"]
        )
        with self.assertRaises(ConflictError):
            services.seed_demo(store)


class TestReports(unittest.TestCase):
    def setUp(self):
        self.store = make_store()
        self.customer, self.device = make_device(self.store)

    def test_dashboard_counts(self):
        tech = services.add_technician(self.store, "Tech")
        ticket = open_ticket(
            self.store, self.device["id"],
            due_on="2026-01-06", technician_id=tech["id"],
        )
        walk(self.store, ticket["id"], "diagnosing")
        services.set_labor(self.store, ticket["id"], 7000)
        services.record_payment(
            self.store, ticket["id"], 2000, paid_on="2026-01-10"
        )
        services.add_part(self.store, "BAT-01", "Battery", 500, 0, 2)
        dash = reports.dashboard(self.store, as_of="2026-01-10")
        self.assertEqual(dash["customers"], 1)
        self.assertEqual(dash["open_tickets"], 1)
        self.assertEqual(dash["open_by_status"]["diagnosing"], 1)
        self.assertEqual(dash["overdue_count"], 1)
        self.assertEqual(dash["low_stock_count"], 1)
        self.assertEqual(dash["arrears_total_cents"], 5000)
        self.assertEqual(dash["revenue_this_month_cents"], 2000)
        self.assertEqual(dash["revenue_period"], "2026-01")

    def test_overdue_order_and_boundaries(self):
        late = open_ticket(self.store, self.device["id"], due_on="2026-01-06")
        later = open_ticket(self.store, self.device["id"], due_on="2026-01-08")
        due_today = open_ticket(self.store, self.device["id"], due_on="2026-01-10")
        done = open_ticket(self.store, self.device["id"], due_on="2026-01-06")
        deliver(self.store, done["id"], on_date="2026-01-09")
        rows = reports.overdue(self.store, as_of="2026-01-10")
        self.assertEqual(
            [r["ticket_id"] for r in rows], [late["id"], later["id"]]
        )
        self.assertEqual(rows[0]["days_overdue"], 4)
        self.assertEqual(rows[0]["customer_name"], "Customer One")
        self.assertNotIn(due_today["id"], [r["ticket_id"] for r in rows])

    def test_arrears_rule_and_sorting(self):
        # Received tickets are excluded even with a balance.
        received = open_ticket(self.store, self.device["id"])
        services.set_labor(self.store, received["id"], 9000)
        self.assertEqual(reports.arrears(self.store), [])
        walk(self.store, received["id"], "diagnosing")
        small = open_ticket(self.store, self.device["id"])
        walk(self.store, small["id"], "diagnosing")
        services.set_labor(self.store, small["id"], 1000)
        cancelled = open_ticket(self.store, self.device["id"])
        walk(self.store, cancelled["id"], "diagnosing")
        services.set_labor(self.store, cancelled["id"], 50000)
        services.change_status(self.store, cancelled["id"], "cancelled")
        paid_up = open_ticket(self.store, self.device["id"])
        deliver(self.store, paid_up["id"])
        rows = reports.arrears(self.store)
        self.assertEqual(
            [r["ticket_id"] for r in rows], [received["id"], small["id"]]
        )
        self.assertEqual(rows[0]["balance_cents"], 9000)
        self.assertEqual(rows[0]["customer_name"], "Customer One")
        self.assertIn("due_on", rows[0])
        self.assertIn("status", rows[0])

    def test_workload(self):
        tech = services.add_technician(self.store, "Busy", "phones", 4)
        idle = services.add_technician(self.store, "Idle", "", 4)
        gone = services.add_technician(self.store, "Gone", "", 4)
        services.archive_technician(self.store, gone["id"])
        open_ticket(self.store, self.device["id"],
                    due_on="2026-01-06", technician_id=tech["id"])
        open_ticket(self.store, self.device["id"],
                    due_on="2026-02-01", technician_id=tech["id"])
        rows = reports.workload(self.store, as_of="2026-01-10")
        self.assertEqual([r["technician_name"] for r in rows], ["Busy", "Idle"])
        self.assertEqual(rows[0]["open_count"], 2)
        self.assertEqual(rows[0]["capacity"], 4)
        self.assertEqual(rows[0]["overdue_count"], 1)
        self.assertEqual(rows[1]["open_count"], 0)

    def test_revenue_and_turnaround(self):
        first = open_ticket(self.store, self.device["id"],
                            received_on="2026-01-05")
        deliver(self.store, first["id"], on_date="2026-01-09")  # 4 days
        services.record_payment(self.store, first["id"], 3000,
                                paid_on="2026-01-09")
        second = open_ticket(self.store, self.device["id"],
                             received_on="2026-01-20")
        deliver(self.store, second["id"], on_date="2026-01-26")  # 6 days
        services.record_payment(self.store, second["id"], 4000,
                                paid_on="2026-02-01")
        jan = reports.revenue(self.store, "2026-01")
        self.assertEqual(jan["revenue_cents"], 3000)
        self.assertEqual(jan["payments_count"], 1)
        self.assertEqual(jan["delivered_count"], 2)
        feb = reports.revenue(self.store, "2026-02")
        self.assertEqual(feb["revenue_cents"], 4000)
        self.assertEqual(feb["delivered_count"], 0)
        with self.assertRaises(ValidationError):
            reports.revenue(self.store, "2026-13")
        turn = reports.turnaround(self.store, "2026-01")
        self.assertEqual(turn["count"], 2)
        self.assertEqual(turn["average_days"], 5.0)
        empty = reports.turnaround(self.store, "2025-01")
        self.assertEqual(empty["count"], 0)
        self.assertIsNone(empty["average_days"])
        self.assertEqual(reports.turnaround(self.store)["count"], 2)

    def test_low_stock_report_shortage(self):
        services.add_part(self.store, "BAT-01", "Battery", 500, 1, 4)
        rows = reports.low_stock_report(self.store)
        self.assertEqual(rows[0]["shortage"], 3)
        self.assertEqual(rows[0]["sku"], "BAT-01")

    def test_render_markdown_all_kinds_and_pipe_escaping(self):
        customer, device = make_device(
            self.store, "A|B Repair", "pipe@example.com"
        )
        ticket = open_ticket(self.store, device["id"], due_on="2026-01-06")
        walk(self.store, ticket["id"], "diagnosing")
        services.set_labor(self.store, ticket["id"], 12345)
        tech = services.add_technician(self.store, "Tech|One")
        services.assign_ticket(self.store, ticket["id"], tech["id"])
        services.add_part(self.store, "BAT-01", "Battery|X", 500, 0, 2)
        for kind in ("dashboard", "arrears", "overdue", "workload",
                     "low-stock", "low_stock"):
            text = reports.render_markdown(
                self.store, kind, as_of="2026-01-10"
            )
            self.assertTrue(text.startswith("#"), kind)
            self.assertTrue(text.endswith("\n"), kind)
        arrears_md = reports.render_markdown(
            self.store, "arrears", as_of="2026-01-10"
        )
        self.assertIn("A\\|B Repair", arrears_md)
        self.assertIn("123.45", arrears_md)
        self.assertIn("Total arrears: 123.45", arrears_md)
        workload_md = reports.render_markdown(self.store, "workload")
        self.assertIn("Tech\\|One", workload_md)
        with self.assertRaises(ValidationError):
            reports.render_markdown(self.store, "nonsense")

    def test_render_markdown_empty_states(self):
        self.assertIn(
            "No tickets in arrears.",
            reports.render_markdown(self.store, "arrears"),
        )
        self.assertIn(
            "No overdue tickets.",
            reports.render_markdown(self.store, "overdue"),
        )


class TestCsvExport(unittest.TestCase):
    def setUp(self):
        self.store = make_store()

    def test_export_headers_and_rows(self):
        services.add_customer(self.store, "Alice", "alice@example.com", "050")
        text = io_csv.export_csv(self.store, "customers")
        lines = text.strip().split("\n")
        self.assertEqual(lines[0], "id,name,email,phone,archived")
        self.assertEqual(lines[1], "1,Alice,alice@example.com,050,0")
        with self.assertRaises(ValidationError):
            io_csv.export_csv(self.store, "tickets")

    def test_formula_injection_guard_and_round_trip(self):
        for name in ("=2+5", "+cmd", "-cmd", "@cmd"):
            services.add_customer(self.store, name)
        text = io_csv.export_csv(self.store, "customers")
        for guarded in ("'=2+5", "'+cmd", "'-cmd", "'@cmd"):
            self.assertIn(guarded, text)
        fresh = make_store()
        result = io_csv.import_csv(fresh, "customers", text)
        self.assertEqual(result["imported"], 4)
        names = [c["name"] for c in fresh.list_customers()]
        self.assertEqual(names, ["=2+5", "+cmd", "-cmd", "@cmd"])

    def test_round_trip_parts_technicians_archived(self):
        part = services.add_part(self.store, "SCR-01", "Screen", 14900, 5, 2)
        services.archive_part(self.store, part["id"])
        tech = services.add_technician(self.store, "Tech", "phones", 7)
        services.archive_technician(self.store, tech["id"])
        fresh = make_store()
        self.assertEqual(
            io_csv.import_csv(
                fresh, "parts", io_csv.export_csv(self.store, "parts")
            )["imported"],
            1,
        )
        imported_part = fresh.list_parts(include_archived=True)[0]
        self.assertEqual(imported_part["archived"], 1)
        self.assertEqual(imported_part["unit_price_cents"], 14900)
        self.assertEqual(
            io_csv.import_csv(
                fresh,
                "technicians",
                io_csv.export_csv(self.store, "technicians"),
            )["imported"],
            1,
        )
        imported_tech = fresh.list_technicians(include_archived=True)[0]
        self.assertEqual(imported_tech["archived"], 1)
        self.assertEqual(imported_tech["max_open_tickets"], 7)


class TestCsvImport(unittest.TestCase):
    def setUp(self):
        self.store = make_store()

    def test_import_customers_row_errors_collected(self):
        text = (
            "name,email,phone\n"
            "Alice,alice@example.com,050-1\n"
            ",noname@example.com,\n"
            "Bob,not-an-email,\n"
            "Alice Clone,ALICE@example.com,\n"
            "\n"
            "Carol,carol@example.com,\n"
        )
        result = io_csv.import_csv(self.store, "customers", text)
        self.assertEqual(result["imported"], 2)
        self.assertEqual(result["skipped"], 3)
        self.assertEqual([e["row"] for e in result["errors"]], [3, 4, 5])
        names = [c["name"] for c in self.store.list_customers()]
        self.assertEqual(names, ["Alice", "Carol"])

    def test_import_header_validation(self):
        for text in (
            "email,phone\na@example.com,1\n",          # missing name
            "name,surprise\nAlice,x\n",                 # unknown column
            "name,name\nAlice,Alice\n",                 # duplicate column
            "",                                         # empty
            "   \n",                                    # blank
        ):
            with self.assertRaises(ValidationError, msg=repr(text)):
                io_csv.import_csv(self.store, "customers", text)
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "parts", "sku,name\nSCR,Screen\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "payments", "ticket_id\n1\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "devices", "name\nX\n")

    def test_import_bounds(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(
                self.store, "customers", "name\n" + "x" * 1_000_001
            )
        with self.assertRaises(ValidationError):
            io_csv.import_csv(
                self.store, "customers", "name\n" + "x\n" * 10_001
            )

    def test_import_field_count_mismatch_is_row_error(self):
        result = io_csv.import_csv(
            self.store, "customers", "name,email\nAlice\nBob,bob@example.com,x\n"
        )
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["skipped"], 2)

    def test_import_parts_decimal_price_and_duplicates(self):
        text = (
            "sku,name,unit_price,stock_qty,reorder_level\n"
            "SCR-01,Screen,149.90,5,2\n"
            "scr-01,Duplicate,10.00,1,0\n"
            "BAT-01,Battery,not-money,1,0\n"
        )
        result = io_csv.import_csv(self.store, "parts", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(result["skipped"], 2)
        part = self.store.find_part_by_sku("SCR-01")
        self.assertEqual(part["unit_price_cents"], 14990)
        self.assertEqual(part["stock_qty"], 5)

    def test_import_payments_duplicates_and_decimal_amount(self):
        _, device = make_device(self.store)
        ticket = open_ticket(self.store, device["id"])
        text = (
            "ticket_id,amount,paid_on,method,note\n"
            f"{ticket['id']},49.90,2026-01-06,card,deposit\n"
            f"{ticket['id']},49.90,2026-01-06,card,deposit\n"
            f"{ticket['id']},10.00,2026-01-07,cash,\n"
            "999,5.00,2026-01-07,cash,ghost ticket\n"
        )
        result = io_csv.import_csv(self.store, "payments", text)
        self.assertEqual(result["imported"], 2)
        self.assertEqual(result["skipped"], 2)
        self.assertIn("duplicate", result["errors"][0]["error"])
        self.assertEqual(
            services.ticket_paid_cents(self.store, ticket["id"]), 5990
        )
        # Re-importing the export is all duplicates, never double-charges.
        exported = io_csv.export_csv(self.store, "payments")
        again = io_csv.import_csv(self.store, "payments", exported)
        self.assertEqual(again["imported"], 0)
        self.assertEqual(again["skipped"], 2)
        self.assertEqual(
            services.ticket_paid_cents(self.store, ticket["id"]), 5990
        )

    def test_import_payment_both_amount_columns_rejected_per_row(self):
        _, device = make_device(self.store)
        ticket = open_ticket(self.store, device["id"])
        text = (
            "ticket_id,amount_cents,amount,paid_on\n"
            f"{ticket['id']},1000,10.00,2026-01-06\n"
        )
        result = io_csv.import_csv(self.store, "payments", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["skipped"], 1)

    def test_import_technicians_defaults_and_archived(self):
        text = (
            "name,specialty,max_open_tickets,archived\n"
            "Tech One,phones,,0\n"
            "Tech Two,laptops,3,1\n"
            "Tech Three,,999,0\n"
        )
        result = io_csv.import_csv(self.store, "technicians", text)
        self.assertEqual(result["imported"], 2)
        self.assertEqual(result["skipped"], 1)
        techs = self.store.list_technicians(include_archived=True)
        self.assertEqual(techs[0]["max_open_tickets"], 20)
        self.assertEqual(techs[1]["archived"], 1)


if __name__ == "__main__":
    unittest.main()
