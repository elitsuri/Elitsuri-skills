"""Tests for garagedesk.reports and garagedesk.io_csv.

Money expectations in the scenario tests are hand-checked:
labor 2h x 200.00 = 400.00, parts 3 x 50.00 = 150.00, subtotal
550.00; 10% discount = 55.00; 18% tax on 495.00 = 89.10; total
584.10; a 200.00 payment leaves a 384.10 balance.
"""

import unittest

from garagedesk import io_csv, reports, services
from garagedesk.errors import ConflictError, NotFoundError, ValidationError
from garagedesk.store import Store


def fresh_store():
    return Store(":memory:")


def build_scenario(store, deliver=False):
    """One customer/vehicle/mechanic/bay/part, billed work order."""
    customer = services.create_customer(
        store, "Dana Levi", email="dana@example.com", phone="+972-50-1234567")
    vehicle = services.create_vehicle(
        store, customer["id"], "12-345-67", make="Toyota", model="Corolla",
        year=2019, odometer_km=100000)
    mechanic = services.create_mechanic(
        store, "Noam Cohen", role="senior", hourly_rate="200")
    bay = services.create_bay(store, "Bay 1", kind="lift")
    part = services.create_part(
        store, "BRK-001", "Brake pads", category="brakes",
        unit_cost="30", unit_price="50", stock_qty=10, reorder_level=2)
    appointment = services.create_appointment(
        store, vehicle["id"], "2026-01-05 09:00", "2026-01-05 11:00",
        mechanic_id=mechanic["id"], bay_id=bay["id"], service_kind="brakes")
    work_order = services.create_work_order(
        store, vehicle["id"], complaint="Squeaking brakes",
        mechanic_id=mechanic["id"], bay_id=bay["id"],
        odometer_in_km=100000, opened_on="2026-01-05",
        promised_on="2026-01-07")
    services.add_work_order_line(
        store, work_order["id"], "labor", "Replace brake pads", qty="2",
        mechanic_id=mechanic["id"])
    services.add_work_order_line(
        store, work_order["id"], "part", "Brake pads", qty="3",
        part_id=part["id"])
    for status in ("approved", "in_progress", "quality_check", "ready"):
        services.set_work_order_status(
            store, work_order["id"], status, on_date="2026-01-06")
    charge = services.bill_work_order(
        store, work_order["id"], "2026-01-10", discount_bps=1000,
        on_date="2026-01-06")
    payment = services.record_payment(
        store, charge["id"], "2026-01-08", "200", method="card",
        reference="REF-1")
    services.record_service(
        store, vehicle["id"], "oil", "2025-07-05", odometer_km=100000,
        next_due_on="2026-01-20", next_due_km=105000)
    if deliver:
        services.update_setting(store, "warranty_days", "10")
        services.deliver_work_order(
            store, work_order["id"], odometer_out_km=100010,
            on_date="2026-01-07")
    return {
        "customer": customer, "vehicle": vehicle, "mechanic": mechanic,
        "bay": bay, "part": part, "appointment": appointment,
        "work_order": work_order, "charge": charge, "payment": payment,
    }


def add_customer_vehicle(store, name="Test Person", plate="99-888-77"):
    customer = services.create_customer(store, name)
    vehicle = services.create_vehicle(store, customer["id"], plate)
    return customer, vehicle


def count_rows(store, table):
    return store.one(f"SELECT COUNT(*) AS n FROM {table}")["n"]


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.store = fresh_store()

    def tearDown(self):
        self.store.close()

    def test_dashboard_empty(self):
        result = reports.dashboard(self.store, on_date="2026-01-15")
        self.assertEqual(result["customers"], 0)
        self.assertEqual(result["vehicles"], 0)
        self.assertEqual(result["open_work_orders"], 0)
        self.assertEqual(result["appointments_today"], 0)
        self.assertEqual(result["revenue_billed_cents"], 0)
        self.assertEqual(result["revenue_collected_cents"], 0)
        self.assertEqual(result["outstanding_cents"], 0)
        self.assertEqual(result["overdue_count"], 0)
        self.assertEqual(result["overdue_cents"], 0)
        self.assertEqual(result["low_stock_count"], 0)
        self.assertEqual(result["warranties_active"], 0)
        self.assertEqual(result["service_due_count"], 0)
        self.assertEqual(result["outstanding_display"], "0.00")

    def test_dashboard_scenario_money_and_counts(self):
        build_scenario(self.store)
        result = reports.dashboard(self.store, on_date="2026-01-15")
        self.assertEqual(result["customers"], 1)
        self.assertEqual(result["vehicles"], 1)
        self.assertEqual(result["work_orders_by_status"]["ready"], 1)
        self.assertEqual(result["open_work_orders"], 1)
        self.assertEqual(result["revenue_billed_cents"], 58410)
        self.assertEqual(result["revenue_collected_cents"], 20000)
        self.assertEqual(result["outstanding_cents"], 38410)
        self.assertEqual(result["outstanding_display"], "384.10")
        self.assertEqual(result["overdue_count"], 1)
        self.assertEqual(result["overdue_cents"], 38410)
        self.assertEqual(result["low_stock_count"], 0)  # 7 left, reorder 2
        self.assertEqual(result["service_due_count"], 1)

    def test_dashboard_appointments_today(self):
        ids = build_scenario(self.store)
        result = reports.dashboard(self.store, on_date="2026-01-05")
        self.assertEqual(result["appointments_today"], 1)
        self.assertEqual(result["overdue_count"], 0)  # due 2026-01-10
        # A cancelled appointment the same day does not count as today's.
        _, vehicle2 = add_customer_vehicle(self.store)
        appt = services.create_appointment(
            self.store, vehicle2["id"], "2026-01-05 13:00",
            "2026-01-05 14:00")
        services.set_appointment_status(self.store, appt["id"], "cancelled")
        result = reports.dashboard(self.store, on_date="2026-01-05")
        self.assertEqual(result["appointments_today"], 1)
        self.assertEqual(result["appointments_today_total"], 2)
        self.assertIsNotNone(ids)

    def test_dashboard_low_stock(self):
        services.create_part(self.store, "LOW-1", "Filter", stock_qty=2,
                             reorder_level=5)
        services.create_part(self.store, "OK-1", "Belt", stock_qty=9,
                             reorder_level=5)
        inactive = services.create_part(
            self.store, "LOW-2", "Plug", stock_qty=0, reorder_level=5)
        services.set_part_active(self.store, inactive["id"], False)
        result = reports.dashboard(self.store, on_date="2026-01-15")
        self.assertEqual(result["low_stock_count"], 1)

    def test_dashboard_demo_smoke(self):
        services.load_demo(self.store)
        result = reports.dashboard(self.store)  # today; demo is relative
        self.assertEqual(result["customers"], 3)
        self.assertEqual(result["vehicles"], 4)
        self.assertGreaterEqual(result["open_work_orders"], 1)
        self.assertGreater(result["revenue_billed_cents"], 0)
        self.assertEqual(
            result["revenue_billed_cents"]
            - result["revenue_collected_cents"],
            result["outstanding_cents"])
        self.assertGreaterEqual(result["overdue_count"], 1)
        self.assertGreaterEqual(result["warranties_active"], 1)
        self.assertGreaterEqual(result["service_due_count"], 1)


class PipelineWorkloadBayTests(unittest.TestCase):
    def setUp(self):
        self.store = fresh_store()

    def tearDown(self):
        self.store.close()

    def test_pipeline_empty_lists_all_statuses(self):
        pipeline = reports.work_order_pipeline(self.store)
        self.assertEqual(
            [row["status"] for row in pipeline],
            ["open", "diagnosing", "awaiting_approval", "approved",
             "in_progress", "quality_check", "ready", "delivered",
             "cancelled"])
        self.assertTrue(all(row["count"] == 0 and row["value_cents"] == 0
                            for row in pipeline))

    def test_pipeline_scenario_ready_value(self):
        build_scenario(self.store)
        pipeline = {row["status"]: row
                    for row in reports.work_order_pipeline(self.store)}
        self.assertEqual(pipeline["ready"]["count"], 1)
        self.assertEqual(pipeline["ready"]["value_cents"], 55000)
        self.assertEqual(pipeline["ready"]["value_display"], "550.00")
        self.assertEqual(pipeline["open"]["count"], 0)

    def test_pipeline_multiple_statuses(self):
        _, vehicle = add_customer_vehicle(self.store)
        wo1 = services.create_work_order(self.store, vehicle["id"],
                                         opened_on="2026-01-05")
        services.add_work_order_line(self.store, wo1["id"], "service",
                                     "Inspection", qty="1", unit_price="100")
        wo2 = services.create_work_order(self.store, vehicle["id"],
                                         opened_on="2026-01-05")
        services.add_work_order_line(self.store, wo2["id"], "other",
                                     "Cleaning", qty="2", unit_price="25")
        services.set_work_order_status(self.store, wo2["id"], "cancelled")
        pipeline = {row["status"]: row
                    for row in reports.work_order_pipeline(self.store)}
        self.assertEqual(pipeline["open"]["count"], 1)
        self.assertEqual(pipeline["open"]["value_cents"], 10000)
        self.assertEqual(pipeline["cancelled"]["count"], 1)
        self.assertEqual(pipeline["cancelled"]["value_cents"], 5000)

    def test_workload_scenario(self):
        ids = build_scenario(self.store)
        workload = reports.mechanic_workload(self.store)
        self.assertEqual(len(workload), 1)
        row = workload[0]
        self.assertEqual(row["mechanic_id"], ids["mechanic"]["id"])
        self.assertEqual(row["open_work_orders"], 1)
        self.assertEqual(row["labor_qty_milli"], 2000)
        self.assertEqual(row["labor_hours"], 2.0)
        self.assertEqual(row["labor_value_cents"], 40000)

    def test_workload_zero_mechanic_and_unassigned(self):
        services.create_mechanic(self.store, "Idle Ivan")
        _, vehicle = add_customer_vehicle(self.store)
        wo = services.create_work_order(self.store, vehicle["id"],
                                        opened_on="2026-01-05")
        services.add_work_order_line(self.store, wo["id"], "labor",
                                     "Diagnosis", qty="1.5",
                                     unit_price="100")
        workload = reports.mechanic_workload(self.store)
        by_name = {row["full_name"]: row for row in workload}
        self.assertEqual(by_name["Idle Ivan"]["open_work_orders"], 0)
        self.assertEqual(by_name["Idle Ivan"]["labor_hours"], 0)
        self.assertEqual(by_name["Unassigned"]["open_work_orders"], 1)
        self.assertEqual(by_name["Unassigned"]["labor_qty_milli"], 1500)
        self.assertIsNone(by_name["Unassigned"]["mechanic_id"])

    def test_workload_excludes_delivered(self):
        build_scenario(self.store, deliver=True)
        workload = reports.mechanic_workload(self.store)
        self.assertEqual(workload[0]["open_work_orders"], 0)
        self.assertEqual(workload[0]["labor_qty_milli"], 0)

    def test_workload_appointments_on_date(self):
        build_scenario(self.store)
        workload = reports.mechanic_workload(self.store,
                                             on_date="2026-01-05")
        self.assertEqual(workload[0]["appointments_on_date"], 1)
        workload = reports.mechanic_workload(self.store,
                                             on_date="2026-01-06")
        self.assertEqual(workload[0]["appointments_on_date"], 0)

    def test_bay_utilization_scenario(self):
        build_scenario(self.store)
        result = reports.bay_utilization(
            self.store, "2026-01-05", "2026-01-05")
        self.assertEqual(result["days"], 1)
        self.assertEqual(result["capacity_minutes_per_bay"], 600)
        bay = result["bays"][0]
        self.assertEqual(bay["booked_minutes"], 120)
        self.assertEqual(bay["appointment_count"], 1)
        self.assertEqual(bay["utilization_bps"], 2000)  # 120/600 = 20%
        self.assertEqual(bay["utilization_percent"], 20.0)

    def test_bay_utilization_excludes_cancelled_and_no_show(self):
        _, vehicle = add_customer_vehicle(self.store)
        bay = services.create_bay(self.store, "Bay A")
        kept = services.create_appointment(
            self.store, vehicle["id"], "2026-02-01 09:00",
            "2026-02-01 10:00", bay_id=bay["id"])
        cancelled = services.create_appointment(
            self.store, vehicle["id"], "2026-02-01 10:00",
            "2026-02-01 11:00", bay_id=bay["id"])  # back-to-back is fine
        no_show = services.create_appointment(
            self.store, vehicle["id"], "2026-02-01 11:00",
            "2026-02-01 12:30", bay_id=bay["id"])
        services.set_appointment_status(self.store, cancelled["id"],
                                        "cancelled")
        services.set_appointment_status(self.store, no_show["id"], "no_show")
        result = reports.bay_utilization(
            self.store, "2026-02-01", "2026-02-01")
        self.assertEqual(result["bays"][0]["booked_minutes"], 60)
        self.assertEqual(result["bays"][0]["appointment_count"], 1)
        self.assertIsNotNone(kept)

    def test_bay_utilization_clamps_to_range(self):
        _, vehicle = add_customer_vehicle(self.store)
        bay = services.create_bay(self.store, "Bay B")
        services.create_appointment(
            self.store, vehicle["id"], "2026-02-01 22:00",
            "2026-02-02 02:00", bay_id=bay["id"])
        result = reports.bay_utilization(
            self.store, "2026-02-02", "2026-02-02")
        self.assertEqual(result["bays"][0]["booked_minutes"], 120)
        result = reports.bay_utilization(
            self.store, "2026-02-01", "2026-02-02")
        self.assertEqual(result["bays"][0]["booked_minutes"], 240)
        self.assertEqual(result["capacity_minutes_per_bay"], 1200)

    def test_bay_utilization_invalid_range(self):
        with self.assertRaises(ValidationError):
            reports.bay_utilization(self.store, "2026-02-02", "2026-02-01")


class MoneyReportTests(unittest.TestCase):
    def setUp(self):
        self.store = fresh_store()

    def tearDown(self):
        self.store.close()

    def test_revenue_scenario(self):
        build_scenario(self.store)
        result = reports.revenue_report(
            self.store, "2026-01-01", "2026-01-31")
        self.assertEqual(result["charge_count"], 1)
        self.assertEqual(result["subtotal_cents"], 55000)
        self.assertEqual(result["discount_cents"], 5500)
        self.assertEqual(result["tax_cents"], 8910)
        self.assertEqual(result["billed_cents"], 58410)
        self.assertEqual(result["collected_cents"], 20000)
        self.assertEqual(result["collected_for_billed_cents"], 20000)
        self.assertEqual(result["outstanding_cents"], 38410)
        by_kind = result["by_kind"]["work_order"]
        self.assertEqual(by_kind["total_cents"], 58410)
        self.assertEqual(by_kind["outstanding_cents"], 38410)
        self.assertEqual(result["by_kind"]["service"]["total_cents"], 0)

    def test_revenue_empty_range(self):
        build_scenario(self.store)
        result = reports.revenue_report(
            self.store, "2025-01-01", "2025-01-31")
        self.assertEqual(result["charge_count"], 0)
        self.assertEqual(result["billed_cents"], 0)
        self.assertEqual(result["collected_cents"], 0)
        self.assertEqual(set(result["by_kind"]),
                         {"work_order", "service", "other"})

    def test_revenue_manual_charge_void_and_payment_window(self):
        customer, _ = add_customer_vehicle(self.store)
        charge = services.create_charge(
            self.store, customer["id"], "service", "Annual inspection",
            "100", "2026-03-10", taxable=True,
            on_date="2026-03-05")  # billed in March: 100 + 18% = 118.00
        self.assertEqual(charge["total_cents"], 11800)
        services.record_payment(self.store, charge["id"], "2026-04-01",
                                "118", method="transfer")
        voided = services.create_charge(
            self.store, customer["id"], "other", "Mistake", "50",
            "2026-03-15", taxable=False, on_date="2026-03-06")
        services.void_charge(self.store, voided["id"])
        result = reports.revenue_report(
            self.store, "2026-03-01", "2026-03-31")
        self.assertEqual(result["charge_count"], 1)  # void excluded
        self.assertEqual(result["billed_cents"], 11800)
        self.assertEqual(result["by_kind"]["service"]["total_cents"], 11800)
        self.assertEqual(result["by_kind"]["other"]["total_cents"], 0)
        # Payment was in April: not collected in March, but the March
        # charge has no outstanding balance.
        self.assertEqual(result["collected_cents"], 0)
        self.assertEqual(result["collected_for_billed_cents"], 11800)
        self.assertEqual(result["outstanding_cents"], 0)

    def test_revenue_invalid_range(self):
        with self.assertRaises(ValidationError):
            reports.revenue_report(self.store, "2026-02-02", "2026-02-01")

    def test_arrears_scenario(self):
        ids = build_scenario(self.store)
        result = reports.arrears_report(self.store, on_date="2026-01-15")
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["balance_cents"], 38410)
        row = result["charges"][0]
        self.assertEqual(row["charge_id"], ids["charge"]["id"])
        self.assertEqual(row["days_overdue"], 5)
        self.assertEqual(row["paid_cents"], 20000)
        self.assertEqual(row["balance_cents"], 38410)
        group = result["by_customer"][0]
        self.assertEqual(group["customer_id"], ids["customer"]["id"])
        self.assertEqual(group["balance_cents"], 38410)
        self.assertEqual(group["max_days_overdue"], 5)

    def test_arrears_grouping_and_exclusions(self):
        customer_a, _ = add_customer_vehicle(self.store, "A Person",
                                             "11-111-11")
        customer_b, _ = add_customer_vehicle(self.store, "B Person",
                                             "22-222-22")
        services.create_charge(self.store, customer_a["id"], "other",
                               "Old debt", "100", "2026-01-01",
                               taxable=False)
        services.create_charge(self.store, customer_a["id"], "other",
                               "Older debt", "50", "2025-12-01",
                               taxable=False)
        services.create_charge(self.store, customer_b["id"], "other",
                               "Small debt", "10", "2026-01-05",
                               taxable=False)
        services.create_charge(self.store, customer_b["id"], "other",
                               "Not due yet", "999", "2026-02-01",
                               taxable=False)
        paid = services.create_charge(self.store, customer_b["id"], "other",
                                      "Settled", "20", "2026-01-02",
                                      taxable=False)
        services.record_payment(self.store, paid["id"], "2026-01-03", "20")
        result = reports.arrears_report(self.store, on_date="2026-01-10")
        self.assertEqual(result["count"], 3)
        self.assertEqual(result["balance_cents"], 16000)
        self.assertEqual(result["customer_count"], 2)
        # Largest balance first: A owes 150.00, B owes 10.00.
        self.assertEqual(result["by_customer"][0]["customer_id"],
                         customer_a["id"])
        self.assertEqual(result["by_customer"][0]["balance_cents"], 15000)
        self.assertEqual(result["by_customer"][0]["charge_count"], 2)
        self.assertEqual(result["by_customer"][1]["balance_cents"], 1000)
        # Charges sorted oldest due date first.
        self.assertEqual(result["charges"][0]["due_date"], "2025-12-01")

    def test_arrears_none_when_not_due(self):
        build_scenario(self.store)
        result = reports.arrears_report(self.store, on_date="2026-01-10")
        self.assertEqual(result["count"], 0)  # due date itself is not late
        self.assertEqual(result["balance_cents"], 0)

    def test_parts_report_scenario(self):
        build_scenario(self.store)
        result = reports.parts_report(self.store)
        self.assertEqual(result["part_count"], 1)
        self.assertEqual(result["total_units"], 7)  # 10 - 3 consumed
        self.assertEqual(result["stock_value_cost_cents"], 7 * 3000)
        self.assertEqual(result["stock_value_price_cents"], 7 * 5000)
        self.assertEqual(result["low_stock_count"], 0)
        movements = result["movements_summary"]
        self.assertEqual(movements["units_in"], 10)
        self.assertEqual(movements["units_out"], 3)
        self.assertEqual(movements["net_qty"], 7)
        self.assertEqual(movements["count"], 2)

    def test_parts_report_low_stock(self):
        services.create_part(self.store, "LOW-1", "Filter",
                             unit_cost="10", unit_price="20", stock_qty=1,
                             reorder_level=5)
        result = reports.parts_report(self.store)
        self.assertEqual(result["low_stock_count"], 1)
        self.assertEqual(result["low_stock"][0]["sku"], "LOW-1")
        self.assertTrue(result["parts"][0]["low_stock"])
        self.assertEqual(result["stock_value_cost_cents"], 1000)
        self.assertEqual(result["stock_value_price_cents"], 2000)

    def test_parts_report_empty(self):
        result = reports.parts_report(self.store)
        self.assertEqual(result["part_count"], 0)
        self.assertEqual(result["stock_value_cost_cents"], 0)
        self.assertEqual(result["movements_summary"]["count"], 0)


class StatementHistoryTests(unittest.TestCase):
    def setUp(self):
        self.store = fresh_store()

    def tearDown(self):
        self.store.close()

    def test_customer_statement_scenario(self):
        ids = build_scenario(self.store)
        result = reports.customer_statement(
            self.store, ids["customer"]["id"])
        self.assertEqual(result["customer_name"], "Dana Levi")
        self.assertEqual(result["charge_count"], 1)
        self.assertEqual(result["payment_count"], 1)
        self.assertEqual(result["total_billed_cents"], 58410)
        self.assertEqual(result["total_paid_cents"], 20000)
        self.assertEqual(result["balance_cents"], 38410)
        self.assertEqual(result["charges"][0]["balance_cents"], 38410)
        self.assertEqual(result["payments"][0]["amount_cents"], 20000)
        self.assertEqual(result["payments"][0]["amount_display"], "200.00")

    def test_customer_statement_void_charge_excluded(self):
        customer, _ = add_customer_vehicle(self.store)
        charge = services.create_charge(
            self.store, customer["id"], "other", "Mistake", "50",
            "2026-03-15", taxable=False)
        services.void_charge(self.store, charge["id"])
        result = reports.customer_statement(self.store, customer["id"])
        self.assertEqual(result["charge_count"], 1)  # still listed
        self.assertEqual(result["total_billed_cents"], 0)
        self.assertEqual(result["balance_cents"], 0)

    def test_customer_statement_not_found(self):
        with self.assertRaises(NotFoundError):
            reports.customer_statement(self.store, 9999)

    def test_vehicle_history_scenario(self):
        ids = build_scenario(self.store, deliver=True)
        result = reports.vehicle_history(self.store, ids["vehicle"]["id"])
        self.assertEqual(result["plate"], "12-345-67")
        self.assertEqual(result["work_order_count"], 1)
        wo = result["work_orders"][0]
        self.assertEqual(wo["status"], "delivered")
        self.assertEqual(wo["value_cents"], 55000)
        self.assertEqual(wo["labor_cents"], 40000)
        self.assertEqual(wo["parts_cents"], 15000)
        self.assertEqual(result["service_record_count"], 1)
        self.assertEqual(result["warranty_count"], 1)
        self.assertEqual(result["total_work_order_value_cents"], 55000)

    def test_vehicle_history_not_found(self):
        with self.assertRaises(NotFoundError):
            reports.vehicle_history(self.store, 9999)

    def test_service_due_report_scenario(self):
        ids = build_scenario(self.store)
        due = reports.service_due_report(self.store, on_date="2026-01-15")
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0]["vehicle_id"], ids["vehicle"]["id"])
        self.assertEqual(due[0]["service_kind"], "oil")
        self.assertEqual(due[0]["days_until"], 5)

    def test_service_due_report_none_due(self):
        build_scenario(self.store)
        due = reports.service_due_report(self.store, on_date="2025-08-01")
        self.assertEqual(due, [])

    def test_warranty_report_delivered_scenario(self):
        build_scenario(self.store, deliver=True)  # 10-day warranty
        result = reports.warranty_report(self.store, on_date="2026-01-10")
        self.assertEqual(result["counts_by_status"]["active"], 1)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["expiring_count"], 1)
        expiring = result["expiring_within_30_days"][0]
        self.assertEqual(expiring["expires_on"], "2026-01-17")
        self.assertEqual(expiring["days_until_expiry"], 7)
        self.assertEqual(expiring["plate"], "12-345-67")

    def test_warranty_report_counts_and_expired_active(self):
        ids = build_scenario(self.store, deliver=True)
        vehicle_id = ids["vehicle"]["id"]
        wo_id = ids["work_order"]["id"]
        with self.store.transaction():
            self.store.execute(
                "INSERT INTO warranties (work_order_id, vehicle_id, "
                "description, starts_on, expires_on, status) "
                "VALUES (?, ?, 'Old cover', '2025-01-01', '2025-06-01', "
                "'active')", (wo_id, vehicle_id))
            self.store.execute(
                "INSERT INTO warranties (work_order_id, vehicle_id, "
                "description, starts_on, expires_on, status) "
                "VALUES (?, ?, 'Claimed cover', '2025-01-01', "
                "'2027-01-01', 'claimed')", (wo_id, vehicle_id))
        result = reports.warranty_report(self.store, on_date="2026-01-10")
        self.assertEqual(result["counts_by_status"]["active"], 2)
        self.assertEqual(result["counts_by_status"]["claimed"], 1)
        self.assertEqual(result["counts_by_status"]["void"], 0)
        self.assertEqual(result["expired_but_active_count"], 1)
        self.assertEqual(result["expiring_count"], 1)


class CsvTableOrderTests(unittest.TestCase):
    def test_tables_complete_and_fk_safe_order(self):
        expected = {
            "settings", "customers", "mechanics", "bays", "parts",
            "vehicles", "appointments", "work_orders", "estimates",
            "estimate_lines", "work_order_lines", "stock_movements",
            "charges", "payments", "warranties", "service_records",
        }
        self.assertEqual(set(io_csv.TABLES), expected)
        self.assertEqual(len(io_csv.TABLES), len(expected))
        self.assertEqual(io_csv.TABLES[0], "settings")
        position = {name: i for i, name in enumerate(io_csv.TABLES)}
        # Every parent table precedes its children.
        for parent, child in [
                ("customers", "vehicles"), ("vehicles", "appointments"),
                ("mechanics", "appointments"), ("bays", "appointments"),
                ("vehicles", "work_orders"),
                ("appointments", "work_orders"),
                ("work_orders", "estimates"),
                ("estimates", "estimate_lines"),
                ("parts", "estimate_lines"),
                ("work_orders", "work_order_lines"),
                ("parts", "work_order_lines"),
                ("parts", "stock_movements"),
                ("work_orders", "stock_movements"),
                ("customers", "charges"), ("work_orders", "charges"),
                ("charges", "payments"), ("work_orders", "warranties"),
                ("vehicles", "warranties"),
                ("vehicles", "service_records"),
                ("work_orders", "service_records")]:
            self.assertLess(position[parent], position[child],
                            f"{parent} must precede {child}")


class CsvExportTests(unittest.TestCase):
    def setUp(self):
        self.store = fresh_store()

    def tearDown(self):
        self.store.close()

    def test_export_header_and_row(self):
        services.create_customer(self.store, "Dana Levi",
                                 email="dana@example.com")
        text = io_csv.export_csv(self.store, "customers")
        lines = text.splitlines()
        self.assertIn("full_name", lines[0].split(","))
        self.assertIn("Dana Levi", lines[1])
        self.assertIn("dana@example.com", lines[1])

    def test_export_unknown_table(self):
        with self.assertRaises(ValidationError):
            io_csv.export_csv(self.store, "nope")
        with self.assertRaises(ValidationError):
            io_csv.export_csv(self.store, "customers; DROP TABLE customers")

    def test_export_rows_ordered_by_id(self):
        with self.store.transaction():
            for customer_id, name in [(30, "Third"), (10, "First"),
                                      (20, "Second")]:
                self.store.execute(
                    "INSERT INTO customers (id, full_name, kind, email, "
                    "phone, address, tax_id, notes, active) VALUES "
                    "(?, ?, 'private', '', '', '', '', '', 1)",
                    (customer_id, name))
        text = io_csv.export_csv(self.store, "customers")
        self.assertLess(text.index("First"), text.index("Second"))
        self.assertLess(text.index("Second"), text.index("Third"))

    def test_export_formula_guard_prefixes(self):
        with self.store.transaction():
            for name in ["=2+2", "+cmd", "-cmd", "@cmd"]:
                self.store.execute(
                    "INSERT INTO customers (full_name, kind, email, phone, "
                    "address, tax_id, notes, active) VALUES "
                    "(?, 'private', '', '', '', '', '', 1)", (name,))
        text = io_csv.export_csv(self.store, "customers")
        for guarded in ["'=2+2", "'+cmd", "'-cmd", "'@cmd"]:
            self.assertIn(guarded, text)

    def test_export_negative_movement_not_prefixed(self):
        build_scenario(self.store)
        text = io_csv.export_csv(self.store, "stock_movements")
        self.assertIn(",-3,", text)
        self.assertNotIn("'-3", text)

    def test_export_all_keys_in_table_order(self):
        result = io_csv.export_all(self.store)
        self.assertEqual(list(result), list(io_csv.TABLES))


class CsvRoundTripTests(unittest.TestCase):
    def setUp(self):
        self.store = fresh_store()

    def tearDown(self):
        self.store.close()

    def test_demo_round_trip_reproduces_snapshot(self):
        services.load_demo(self.store)
        snapshot = io_csv.export_all(self.store)
        restored = fresh_store()
        try:
            counts = io_csv.import_all(restored, snapshot)
            self.assertEqual(counts["customers"], 3)
            self.assertEqual(counts["vehicles"], 4)
            self.assertEqual(io_csv.export_all(restored), snapshot)
            for table in io_csv.TABLES:
                self.assertEqual(count_rows(restored, table),
                                 count_rows(self.store, table), table)
        finally:
            restored.close()

    def test_demo_round_trip_dashboard_money_matches(self):
        services.load_demo(self.store)
        restored = fresh_store()
        try:
            io_csv.import_all(restored, io_csv.export_all(self.store))
            original = reports.dashboard(self.store)
            copy = reports.dashboard(restored)
            for field in ("customers", "vehicles", "open_work_orders",
                          "revenue_billed_cents", "revenue_collected_cents",
                          "outstanding_cents", "overdue_count",
                          "overdue_cents", "warranties_active",
                          "service_due_count"):
                self.assertEqual(copy[field], original[field], field)
        finally:
            restored.close()

    def test_scenario_round_trip(self):
        build_scenario(self.store, deliver=True)
        snapshot = io_csv.export_all(self.store)
        restored = fresh_store()
        try:
            io_csv.import_all(restored, snapshot)
            self.assertEqual(io_csv.export_all(restored), snapshot)
            statement = reports.customer_statement(restored, 1)
            self.assertEqual(statement["balance_cents"], 38410)
        finally:
            restored.close()

    def test_formula_guard_round_trip_is_reversible(self):
        # Tab/CR-leading names are control characters and are now
        # rejected on import, so they are not part of the round trip.
        names = ["=2+2", "+cmd", "-cmd", "@cmd",
                 "'=literal", "'plain", "plain", " =2+2"]
        with self.store.transaction():
            for name in names:
                self.store.execute(
                    "INSERT INTO customers (full_name, kind, email, phone, "
                    "address, tax_id, notes, active) VALUES "
                    "(?, 'private', '', '', '', '', '', 1)", (name,))
        restored = fresh_store()
        try:
            io_csv.import_csv(
                restored, "customers",
                io_csv.export_csv(self.store, "customers"))
            got = [row["full_name"] for row in restored.all(
                "SELECT full_name FROM customers ORDER BY id")]
            self.assertEqual(got, names)
        finally:
            restored.close()

    def test_text_with_comma_and_quote_round_trip(self):
        note = 'Said "fix it, please", then left'
        with self.store.transaction():
            self.store.execute(
                "INSERT INTO customers (full_name, kind, email, phone, "
                "address, tax_id, notes, active) VALUES "
                "('Note Person', 'private', '', '', '', '', ?, 1)", (note,))
        restored = fresh_store()
        try:
            io_csv.import_csv(
                restored, "customers",
                io_csv.export_csv(self.store, "customers"))
            row = restored.one("SELECT notes FROM customers")
            self.assertEqual(row["notes"], note)
        finally:
            restored.close()

    def test_empty_string_null_round_trip(self):
        _, vehicle = add_customer_vehicle(self.store)
        appointment = services.create_appointment(
            self.store, vehicle["id"], "2026-02-01 09:00",
            "2026-02-01 10:00")  # no mechanic, no bay
        self.assertIsNone(appointment.get("mechanic_id"))
        restored = fresh_store()
        try:
            io_csv.import_all(restored, io_csv.export_all(self.store))
            row = restored.one("SELECT mechanic_id, bay_id FROM appointments")
            self.assertIsNone(row["mechanic_id"])
            self.assertIsNone(row["bay_id"])
            vehicle_row = restored.one("SELECT year FROM vehicles")
            self.assertIsNone(vehicle_row["year"])
        finally:
            restored.close()

    def test_settings_import_upserts_seeded_values(self):
        services.update_setting(self.store, "business_name", "Fix-It Garage")
        services.update_setting(self.store, "tax_rate_bps", "1700")
        text = io_csv.export_csv(self.store, "settings")
        restored = fresh_store()
        try:
            imported = io_csv.import_csv(restored, "settings", text)
            self.assertGreaterEqual(imported, 8)
            settings = services.get_settings(restored)
            self.assertEqual(settings["business_name"], "Fix-It Garage")
            self.assertEqual(str(settings["tax_rate_bps"]), "1700")
            # Importing again still works (upsert, not conflict).
            io_csv.import_csv(restored, "settings", text)
        finally:
            restored.close()


class CsvImportValidationTests(unittest.TestCase):
    def setUp(self):
        self.store = fresh_store()

    def tearDown(self):
        self.store.close()

    def test_import_unknown_table_and_bad_mapping(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "nope", "id\n1\n")
        with self.assertRaises(ValidationError):
            io_csv.import_all(self.store, {"nope": "id\n1\n"})
        with self.assertRaises(ValidationError):
            io_csv.import_all(self.store, "not a dict")

    def test_import_unknown_column_is_atomic(self):
        text = ("full_name,kind,email,phone,address,tax_id,notes,active,"
                "bogus\nDana,private,,,,,,1,x\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "customers", text)
        self.assertEqual(count_rows(self.store, "customers"), 0)

    def test_import_duplicate_header_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "customers",
                              "full_name,full_name\nDana,Dana\n")

    def test_import_ragged_row_is_atomic(self):
        text = ("full_name,kind,email,phone,address,tax_id,notes\n"
                "Good Person,private,,,,,\n"
                "Short Row,private\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "customers", text)
        self.assertEqual(count_rows(self.store, "customers"), 0)

    def test_import_missing_required_column(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "customers",
                              "kind,email\nprivate,dana@example.com\n")

    def test_import_empty_text_and_header_only(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "customers", "")
        header = io_csv.export_csv(self.store, "customers")
        self.assertEqual(io_csv.import_csv(self.store, "customers",
                                           header), 0)

    def test_import_bom_and_blank_lines_accepted(self):
        text = ("\ufefffull_name,kind,email,phone,address,tax_id,notes\n"
                "\n"
                "Dana Levi,private,dana@example.com,,,,\n"
                "\n")
        self.assertEqual(io_csv.import_csv(self.store, "customers", text), 1)
        row = self.store.one("SELECT full_name FROM customers")
        self.assertEqual(row["full_name"], "Dana Levi")

    def test_import_partial_columns(self):
        text = ("full_name,kind,email,phone,address,tax_id,notes\n"
                "Dana Levi,business,dana@example.com,,,,\n")
        self.assertEqual(io_csv.import_csv(self.store, "customers", text), 1)
        row = self.store.one("SELECT kind, active FROM customers")
        self.assertEqual(row["kind"], "business")
        self.assertEqual(row["active"], 1)  # database default

    def test_import_duplicate_plate_in_file_conflicts(self):
        customer, _ = add_customer_vehicle(self.store)
        text = ("customer_id,plate,make,model,vin,fuel,odometer_km,notes\n"
                f"{customer['id']},55-555-55,,,,,0,\n"
                f"{customer['id']},55-555-55,,,,,0,\n")
        with self.assertRaises(ConflictError):
            io_csv.import_csv(self.store, "vehicles", text)
        self.assertEqual(count_rows(self.store, "vehicles"), 1)

    def test_import_duplicate_sku_against_existing_conflicts(self):
        services.create_part(self.store, "BRK-001", "Brake pads")
        text = ("sku,name,category,unit_cost_cents,unit_price_cents,"
                "stock_qty,reorder_level,supplier\n"
                "NEW-001,Filter,,100,200,5,5,\n"
                "BRK-001,Other pads,,100,200,5,5,\n")
        with self.assertRaises(ConflictError):
            io_csv.import_csv(self.store, "parts", text)
        # Atomic: the good first row was rolled back too.
        self.assertEqual(count_rows(self.store, "parts"), 1)

    def test_import_duplicate_id_in_file_conflicts(self):
        text = ("id,full_name,kind,email,phone,address,tax_id,notes\n"
                "7,First,private,,,,,\n"
                "7,Second,private,,,,,\n")
        with self.assertRaises(ConflictError):
            io_csv.import_csv(self.store, "customers", text)
        self.assertEqual(count_rows(self.store, "customers"), 0)

    def test_import_invalid_enum_rejected(self):
        text = ("full_name,kind,email,phone,address,tax_id,notes\n"
                "Dana,alien,,,,,\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "customers", text)

    def test_import_invalid_integer_rejected(self):
        for bad in ("five", "5.5", "1e3"):
            text = ("sku,name,category,unit_cost_cents,unit_price_cents,"
                    "stock_qty,reorder_level,supplier\n"
                    f"SKU-1,Filter,,100,200,{bad},5,\n")
            with self.assertRaises(ValidationError, msg=bad):
                io_csv.import_csv(self.store, "parts", text)
        self.assertEqual(count_rows(self.store, "parts"), 0)

    def test_import_negative_money_and_ranges_rejected(self):
        cases = [
            # negative unit price
            ("parts",
             "sku,name,category,unit_cost_cents,unit_price_cents,"
             "stock_qty,reorder_level,supplier\n"
             "SKU-1,Filter,,100,-200,5,5,\n"),
            # zero qty_milli on an estimate line
            ("estimate_lines",
             "estimate_id,kind,description,qty_milli,unit_price_cents\n"
             "1,labor,Work,0,1000\n"),
            # discount_bps above 10000
            ("estimates",
             "work_order_id,status,discount_bps,notes\n"
             "1,draft,10001,\n"),
            # vehicle year out of range
            ("vehicles",
             "customer_id,plate,make,model,year,vin,fuel,odometer_km,"
             "notes\n1,55-555-55,,,1800,,,0,\n"),
            # negative odometer
            ("vehicles",
             "customer_id,plate,make,model,vin,fuel,odometer_km,notes\n"
             "1,55-555-55,,,,,-10,\n"),
            # payment amount must be positive
            ("payments",
             "charge_id,payment_date,amount_cents,method,reference\n"
             "1,2026-01-01,0,cash,\n"),
        ]
        for table, text in cases:
            with self.assertRaises(ValidationError, msg=table):
                io_csv.import_csv(self.store, table, text)

    def test_import_invalid_date_and_datetime_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(
                self.store, "charges",
                "customer_id,kind,description,subtotal_cents,"
                "discount_cents,tax_cents,total_cents,tax_rate_bps,"
                "due_date,status,period\n"
                "1,other,Debt,100,0,0,100,0,2026-13-40,unpaid,\n")
        _, vehicle = add_customer_vehicle(self.store)
        with self.assertRaises(ValidationError):
            io_csv.import_csv(
                self.store, "appointments",
                "vehicle_id,starts_at,ends_at,service_kind,description,"
                "status,notes\n"
                f"{vehicle['id']},next Tuesday,2026-02-01 10:00,oil,,"
                "booked,\n")

    def test_import_missing_foreign_key_is_atomic(self):
        text = ("customer_id,plate,make,model,vin,fuel,odometer_km,notes\n"
                "9999,55-555-55,,,,,0,\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.store, "vehicles", text)
        self.assertEqual(count_rows(self.store, "vehicles"), 0)

    def test_import_all_atomic_across_tables(self):
        mapping = {
            "customers": (
                "id,full_name,kind,email,phone,address,tax_id,notes\n"
                "1,Dana Levi,private,,,,,\n"),
            "vehicles": (
                "customer_id,plate,make,model,vin,fuel,odometer_km,notes\n"
                "9999,55-555-55,,,,,0,\n"),  # no such customer
        }
        with self.assertRaises(ValidationError):
            io_csv.import_all(self.store, mapping)
        self.assertEqual(count_rows(self.store, "customers"), 0)
        self.assertEqual(count_rows(self.store, "vehicles"), 0)

    def test_import_invalid_email_and_phone_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(
                self.store, "customers",
                "full_name,kind,email,phone,address,tax_id,notes\n"
                "Dana,private,not-an-email,,,,\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(
                self.store, "customers",
                "full_name,kind,email,phone,address,tax_id,notes\n"
                "Dana,private,,call-me-maybe,,,\n")

    def test_import_empty_required_values_rejected(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(
                self.store, "customers",
                "full_name,kind,email,phone,address,tax_id,notes\n"
                ",private,,,,,\n")
        with self.assertRaises(ValidationError):
            io_csv.import_csv(
                self.store, "parts",
                "sku,name,category,unit_cost_cents,unit_price_cents,"
                "stock_qty,reorder_level,supplier\n"
                "SKU-1,Filter,,,200,5,5,\n")

    def test_import_bool_must_be_zero_or_one(self):
        with self.assertRaises(ValidationError):
            io_csv.import_csv(
                self.store, "customers",
                "full_name,kind,email,phone,address,tax_id,notes,active\n"
                "Dana,private,,,,,,2\n")

    def test_import_appointment_end_before_start_rejected(self):
        _, vehicle = add_customer_vehicle(self.store)
        with self.assertRaises(ValidationError):
            io_csv.import_csv(
                self.store, "appointments",
                "vehicle_id,starts_at,ends_at,service_kind,description,"
                "status,notes\n"
                f"{vehicle['id']},2026-02-01 10:00,2026-02-01 09:00,oil,,"
                "booked,\n")

    def test_import_plate_normalized(self):
        customer, _ = add_customer_vehicle(self.store)
        text = ("customer_id,plate,make,model,vin,fuel,odometer_km,notes\n"
                f"{customer['id']},ab 123 cd,,,,,0,\n")
        self.assertEqual(io_csv.import_csv(self.store, "vehicles", text), 1)
        row = self.store.one(
            "SELECT plate FROM vehicles ORDER BY id DESC LIMIT 1")
        self.assertEqual(row["plate"], "AB123CD")

    def test_import_settings_invalid_values_rejected(self):
        for text in ("key,value\ntax_rate_bps,99999\n",
                     "key,value\ncurrency,TOOLONG\n",
                     "key,value\nbusiness_name,\n",
                     "key,value\nwarranty_days,-3\n"):
            with self.assertRaises(ValidationError, msg=text):
                io_csv.import_csv(self.store, "settings", text)

    def test_import_charge_duplicate_non_void_work_order(self):
        ids = build_scenario(self.store)
        customer_id = ids["customer"]["id"]
        wo_id = ids["work_order"]["id"]
        header = ("customer_id,work_order_id,kind,description,"
                  "subtotal_cents,discount_cents,tax_cents,total_cents,"
                  "tax_rate_bps,due_date,status,period\n")
        # A second non-void charge for the same work order conflicts.
        with self.assertRaises(ConflictError):
            io_csv.import_csv(
                self.store, "charges",
                header + f"{customer_id},{wo_id},work_order,Again,100,0,0,"
                         "100,0,2026-02-01,unpaid,\n")
        # A void charge for the same work order is allowed.
        imported = io_csv.import_csv(
            self.store, "charges",
            header + f"{customer_id},{wo_id},work_order,Voided,100,0,0,"
                     "100,0,2026-02-01,void,\n")
        self.assertEqual(imported, 1)

    def test_import_strips_formula_prefix_from_number(self):
        part = services.create_part(self.store, "SKU-9", "Filter",
                                    stock_qty=10)
        text = ("part_id,delta_qty,reason,moved_on,notes\n"
                f"{part['id']},'-3,correction,2026-01-05,\n")
        self.assertEqual(
            io_csv.import_csv(self.store, "stock_movements", text), 1)
        row = self.store.one(
            "SELECT delta_qty FROM stock_movements ORDER BY id DESC "
            "LIMIT 1")
        self.assertEqual(row["delta_qty"], -3)

    def test_import_all_partial_mapping_counts(self):
        mapping = {
            "customers": (
                "id,full_name,kind,email,phone,address,tax_id,notes\n"
                "1,Dana Levi,private,,,,,\n"),
            "vehicles": (
                "customer_id,plate,make,model,vin,fuel,odometer_km,notes\n"
                "1,55-555-55,,,,,0,\n"),
        }
        counts = io_csv.import_all(self.store, mapping)
        self.assertEqual(counts, {"customers": 1, "vehicles": 1})
        self.assertEqual(count_rows(self.store, "vehicles"), 1)


if __name__ == "__main__":
    unittest.main()
