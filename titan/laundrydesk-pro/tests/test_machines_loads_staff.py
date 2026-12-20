"""Machines, load planning/separation, inventory, staff payroll."""
from helpers import ConflictError, LaundryTestCase, ValidationError


class MachineTests(LaundryTestCase):
    def test_add_machine_defaults(self):
        machine = self.svc.add_machine("Washer 9", "washer", 10000)
        self.assertEqual(machine["status"], "active")
        self.assertEqual(machine["cycles"], 0)
        self.assertEqual(machine["last_maintenance_on"], "2026-02-02")

    def test_duplicate_machine_name_rejected(self):
        with self.assertRaises(ConflictError):
            self.svc.add_machine("washer 1", "washer", 10000)

    def test_bad_kind_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_machine("Magic", "teleporter", 10000)

    def test_zero_capacity_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_machine("Tiny", "washer", 0)

    def test_maintenance_overdue_blocks(self):
        machine = self.svc.add_machine(
            "Old Washer", "washer", 10000,
            maintenance_interval_days=30,
            last_maintenance_on="2025-12-01")
        self.assertIn("maintenance overdue",
                      self.svc.machine_block_reason(machine))

    def test_record_maintenance_unblocks(self):
        machine = self.svc.add_machine(
            "Old Washer", "washer", 10000,
            maintenance_interval_days=30,
            last_maintenance_on="2025-12-01")
        updated = self.svc.record_maintenance(machine["id"])
        self.assertEqual(self.svc.machine_block_reason(updated), "")
        self.assertEqual(updated["last_maintenance_on"], "2026-02-02")

    def test_future_maintenance_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.record_maintenance(self.washer["id"],
                                        on="2027-01-01")

    def test_out_of_service_blocks_and_returns(self):
        self.svc.set_machine_out_of_service(self.washer["id"])
        machine = self.svc.get_machine(self.washer["id"])
        self.assertIn("out-of-service",
                      self.svc.machine_block_reason(machine))
        self.svc.set_machine_out_of_service(self.washer["id"],
                                            out=False)
        self.assertEqual(
            self.svc.machine_block_reason(
                self.svc.get_machine(self.washer["id"])), "")

    def test_list_machines_shows_next_maintenance(self):
        rows = self.svc.list_machines(kind="washer")
        self.assertEqual(rows[0]["next_maintenance_on"], "2026-05-03")


class LoadTests(LaundryTestCase):
    def wash_order(self, color_group="whites", fabric="cotton",
                   quantity=2, weight=0, service="wash"):
        order = self.make_order(garments=[{
            "garment_type": "shirt", "service_type": service,
            "quantity": quantity, "weight_grams": weight,
            "color_group": color_group, "fabric": fabric}])
        self.advance_to(order["id"], "sorting")
        return self.svc.get_order(order["id"])

    def test_create_and_run_load(self):
        order = self.wash_order()
        gid = order["garments"][0]["id"]
        load = self.svc.create_load(self.washer["id"], [gid])
        self.assertEqual(load["status"], "planned")
        self.assertEqual(load["total_weight_grams"], 400)  # 2 x 200g
        self.svc.start_load(load["id"])
        done = self.svc.complete_load(load["id"])
        self.assertEqual(done["status"], "completed")
        machine = self.svc.get_machine(self.washer["id"])
        self.assertEqual(machine["cycles"], 1)
        self.assertEqual(machine["total_load_grams"], 400)
        self.assertIsNone(self.svc.get_garment(gid)["load_id"])

    def test_capacity_exceeded_rejected(self):
        order = self.wash_order(weight=19000)
        with self.assertRaises(ConflictError):
            self.svc.create_load(self.washer["id"],
                                 [order["garments"][0]["id"]])

    def test_whites_and_darks_cannot_mix(self):
        whites = self.wash_order(color_group="whites")
        darks = self.wash_order(color_group="darks")
        with self.assertRaises(ConflictError):
            self.svc.create_load(self.washer["id"], [
                whites["garments"][0]["id"],
                darks["garments"][0]["id"]])

    def test_whites_and_lights_can_mix(self):
        whites = self.wash_order(color_group="whites")
        lights = self.wash_order(color_group="lights")
        load = self.svc.create_load(self.washer["id"], [
            whites["garments"][0]["id"], lights["garments"][0]["id"]])
        self.assertEqual(len(load["garment_ids"]), 2)

    def test_delicate_fabric_runs_separately(self):
        silk = self.make_order(garments=[{
            "garment_type": "dress", "service_type": "dry-clean",
            "fabric": "silk", "delicate_ack": True,
            "color_group": "colors"}])
        self.advance_to(silk["id"], "sorting")
        cotton = self.make_order(garments=[{
            "garment_type": "shirt", "service_type": "dry-clean",
            "fabric": "cotton", "color_group": "colors"}])
        self.advance_to(cotton["id"], "sorting")
        with self.assertRaises(ConflictError):
            self.svc.create_load(self.drycleaner["id"], [
                silk["garments"][0]["id"],
                cotton["garments"][0]["id"]])

    def test_mixed_bag_cannot_join_sorted_load(self):
        mixed = self.wash_order(color_group="mixed")
        whites = self.wash_order(color_group="whites")
        with self.assertRaises(ConflictError):
            self.svc.create_load(self.washer["id"], [
                mixed["garments"][0]["id"],
                whites["garments"][0]["id"]])

    def test_dry_clean_garment_not_in_washer(self):
        order = self.make_order()  # dry-clean shirts
        self.advance_to(order["id"], "sorting")
        with self.assertRaises(ConflictError):
            self.svc.create_load(self.washer["id"],
                                 [order["garments"][0]["id"]])

    def test_bench_work_not_in_machine(self):
        order = self.make_order(garments=[{
            "garment_type": "trousers", "service_type": "alterations",
            "fabric": "cotton"}])
        self.advance_to(order["id"], "sorting")
        with self.assertRaises(ConflictError):
            self.svc.create_load(self.washer["id"],
                                 [order["garments"][0]["id"]])

    def test_load_blocked_machine_rejected(self):
        self.svc.set_machine_out_of_service(self.washer["id"])
        order = self.wash_order()
        with self.assertRaises(ConflictError):
            self.svc.create_load(self.washer["id"],
                                 [order["garments"][0]["id"]])

    def test_load_maintenance_overdue_rejected(self):
        old = self.svc.add_machine("Old", "washer", 10000,
                                   maintenance_interval_days=10,
                                   last_maintenance_on="2026-01-01")
        order = self.wash_order()
        with self.assertRaises(ConflictError):
            self.svc.create_load(old["id"],
                                 [order["garments"][0]["id"]])

    def test_garment_in_two_loads_rejected(self):
        order = self.wash_order()
        gid = order["garments"][0]["id"]
        self.svc.create_load(self.washer["id"], [gid])
        with self.assertRaises(ConflictError):
            self.svc.create_load(self.washer["id"], [gid])

    def test_load_requires_sorting_stage(self):
        order = self.make_order(garments=[{
            "garment_type": "shirt", "service_type": "wash"}])
        with self.assertRaises(ConflictError):
            self.svc.create_load(self.washer["id"],
                                 [order["garments"][0]["id"]])

    def test_one_running_load_per_machine(self):
        first = self.wash_order()
        second = self.wash_order()
        load1 = self.svc.create_load(
            self.washer["id"], [first["garments"][0]["id"]])
        load2 = self.svc.create_load(
            self.washer["id"], [second["garments"][0]["id"]])
        self.svc.start_load(load1["id"])
        with self.assertRaises(ConflictError):
            self.svc.start_load(load2["id"])

    def test_complete_planned_load_blocked(self):
        order = self.wash_order()
        load = self.svc.create_load(self.washer["id"],
                                    [order["garments"][0]["id"]])
        with self.assertRaises(ConflictError):
            self.svc.complete_load(load["id"])

    def test_cancel_planned_load_frees_garment(self):
        order = self.wash_order()
        gid = order["garments"][0]["id"]
        load = self.svc.create_load(self.washer["id"], [gid])
        self.svc.cancel_load(load["id"])
        self.assertIsNone(self.svc.get_garment(gid)["load_id"])
        again = self.svc.create_load(self.washer["id"], [gid])
        self.assertEqual(again["status"], "planned")

    def test_cancel_running_load_blocked(self):
        order = self.wash_order()
        load = self.svc.create_load(self.washer["id"],
                                    [order["garments"][0]["id"]])
        self.svc.start_load(load["id"])
        with self.assertRaises(ConflictError):
            self.svc.cancel_load(load["id"])

    def test_plan_loads_groups_by_colour(self):
        self.wash_order(color_group="whites")
        self.wash_order(color_group="darks")
        self.wash_order(color_group="darks")
        plan = self.svc.plan_loads(self.washer["id"])
        self.assertEqual(len(plan), 2)
        darks = [p for p in plan if p["color_group"] == "darks"][0]
        self.assertEqual(len(darks["garment_ids"]), 2)

    def test_plan_loads_respects_capacity(self):
        small = self.svc.add_machine("Small", "washer", 500)
        self.wash_order(quantity=2)  # 400g
        self.wash_order(quantity=2)  # 400g
        plan = self.svc.plan_loads(small["id"])
        self.assertEqual(len(plan), 2)
        for batch in plan:
            self.assertLessEqual(batch["total_weight_grams"], 500)

    def test_plan_loads_flags_oversized(self):
        self.wash_order(weight=20000)
        plan = self.svc.plan_loads(self.washer["id"])
        self.assertTrue(plan[0]["oversized"])

    def test_press_load(self):
        order = self.make_order(garments=[{
            "garment_type": "shirt", "service_type": "pressing",
            "quantity": 3}])
        self.advance_to(order["id"], "pressing")
        load = self.svc.create_load(self.press["id"],
                                    [order["garments"][0]["id"]])
        self.assertEqual(load["total_weight_grams"], 600)


class InventoryTests(LaundryTestCase):
    def add_item(self, **kwargs):
        values = dict(sku="DET-01", name="Detergent",
                      category="detergent", unit="ml", quantity=10000,
                      reorder_point=2000)
        values.update(kwargs)
        return self.svc.add_inventory_item(**values)

    def test_add_and_low_stock_flag(self):
        item = self.add_item()
        rows = self.svc.list_inventory()
        self.assertFalse(rows[0]["low_stock"])
        self.svc.adjust_stock(item["id"], -8500, "loads")
        rows = self.svc.list_inventory(low_stock_only=True)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["low_stock"])

    def test_duplicate_sku_rejected(self):
        self.add_item()
        with self.assertRaises(ConflictError):
            self.add_item()

    def test_stock_never_negative(self):
        item = self.add_item()
        with self.assertRaises(ConflictError):
            self.svc.adjust_stock(item["id"], -10001)
        self.assertEqual(self.svc.get_inventory_item(item["id"])
                         ["quantity"], 10000)

    def test_receive_stock(self):
        item = self.add_item()
        updated = self.svc.adjust_stock(item["id"], 5000, "delivery")
        self.assertEqual(updated["quantity"], 15000)

    def test_zero_adjustment_rejected(self):
        item = self.add_item()
        with self.assertRaises(ValidationError):
            self.svc.adjust_stock(item["id"], 0)

    def test_bad_category_rejected(self):
        with self.assertRaises(ValidationError):
            self.add_item(category="snacks")


class StaffTests(LaundryTestCase):
    def test_add_staff_bad_role(self):
        with self.assertRaises(ValidationError):
            self.svc.add_staff("X", role="boss")

    def test_shift_pay_hourly(self):
        shift = self.svc.add_shift(
            self.counter_staff["id"], "2026-02-02T09:00:00+00:00",
            "2026-02-02T17:00:00+00:00")
        self.assertEqual(shift["minutes"], 480)
        self.assertEqual(shift["pay_cents"], 1800 * 8)

    def test_shift_overlap_rejected(self):
        self.svc.add_shift(self.counter_staff["id"],
                           "2026-02-02T09:00:00+00:00",
                           "2026-02-02T17:00:00+00:00")
        with self.assertRaises(ConflictError):
            self.svc.add_shift(self.counter_staff["id"],
                               "2026-02-02T16:00:00+00:00",
                               "2026-02-02T20:00:00+00:00")

    def test_shift_backwards_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_shift(self.counter_staff["id"],
                               "2026-02-02T17:00:00+00:00",
                               "2026-02-02T09:00:00+00:00")

    def test_shift_over_24h_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.add_shift(self.counter_staff["id"],
                               "2026-02-02T09:00:00+00:00",
                               "2026-02-04T09:00:00+00:00")

    def test_piece_work_pay(self):
        order = self.make_order(garments=[{
            "garment_type": "shirt", "service_type": "pressing",
            "quantity": 10}])
        self.advance_to(order["id"], "pressing")
        work = self.svc.record_piece_work(
            self.presser["id"], [order["garments"][0]["id"]])
        self.assertEqual(work["pieces"], 10)
        self.assertEqual(work["pay_cents"], 450)

    def test_piece_work_double_log_rejected(self):
        order = self.make_order(garments=[{
            "garment_type": "shirt", "service_type": "pressing",
            "quantity": 3}])
        self.advance_to(order["id"], "pressing")
        gid = order["garments"][0]["id"]
        self.svc.record_piece_work(self.presser["id"], [gid])
        with self.assertRaises(ConflictError):
            self.svc.record_piece_work(self.presser["id"], [gid])

    def test_piece_work_different_kind_ok(self):
        order = self.make_order(garments=[{
            "garment_type": "shirt", "service_type": "pressing",
            "quantity": 3}])
        self.advance_to(order["id"], "pressing")
        gid = order["garments"][0]["id"]
        self.svc.record_piece_work(self.presser["id"], [gid],
                                   kind="pressing")
        work = self.svc.record_piece_work(self.presser["id"], [gid],
                                          kind="folding")
        self.assertEqual(work["pieces"], 3)

    def test_piece_work_needs_piece_rate(self):
        order = self.make_order()
        with self.assertRaises(ConflictError):
            self.svc.record_piece_work(
                self.counter_staff["id"],
                [order["garments"][0]["id"]])

    def test_payroll_combines_hourly_piece_commission(self):
        self.svc.add_shift(self.counter_staff["id"],
                           "2026-02-02T09:00:00+00:00",
                           "2026-02-02T13:00:00+00:00")
        order = self.make_order()
        self.svc.add_payment(1300, order_id=order["id"], method="card",
                             staff_id=self.counter_staff["id"])
        rows = self.svc.payroll(staff_id=self.counter_staff["id"])
        row = rows[0]
        self.assertEqual(row["hourly_pay_cents"], 7200)
        self.assertEqual(row["collected_cents"], 1300)
        self.assertEqual(row["commission_cents"], 13)  # 1% of 1300
        self.assertEqual(row["total_pay_cents"], 7213)

    def test_payroll_window_filter(self):
        self.svc.add_shift(self.counter_staff["id"],
                           "2026-02-02T09:00:00+00:00",
                           "2026-02-02T13:00:00+00:00")
        rows = self.svc.payroll(staff_id=self.counter_staff["id"],
                                since="2026-03-01")
        self.assertEqual(rows[0]["hourly_pay_cents"], 0)

    def test_inactive_staff_no_shift(self):
        self.svc.update_staff(self.counter_staff["id"], active=False)
        with self.assertRaises(ConflictError):
            self.svc.add_shift(self.counter_staff["id"],
                               "2026-02-02T09:00:00+00:00",
                               "2026-02-02T13:00:00+00:00")
