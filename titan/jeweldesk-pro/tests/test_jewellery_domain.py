"""Jewellery-specific domain tests: metals, purities, ring sizes,
stones, QC epoch freshness, deposit invariants after bench work,
all-or-nothing material consumption, and restore tampering on the
new jewellery fields."""
import copy
import threading
import unittest

from helpers import (advance_to_bench, advance_to_ready,
                     log_good_qc, make_job, make_service,
                     seed_catalog, seed_customer, seed_inventory,
                     seed_piece)
from jeweldesk import Reports
from jeweldesk import domain as d
from jeweldesk.errors import ConflictError, ValidationError
from jeweldesk.io_csv import (backup, export_csv, import_csv,
                              restore, validate_backup)


class MetalMathTests(unittest.TestCase):
    def test_purity_permille_table(self):
        self.assertEqual(d.purity_permille("gold", "9k"), 375)
        self.assertEqual(d.purity_permille("gold", "14k"), 585)
        self.assertEqual(d.purity_permille("gold", "18k"), 750)
        self.assertEqual(d.purity_permille("gold", "22k"), 916)
        self.assertEqual(d.purity_permille("gold", "24k"), 999)
        self.assertEqual(d.purity_permille("silver", "925"), 925)
        self.assertEqual(d.purity_permille("platinum", "950"), 950)

    def test_purity_must_match_metal(self):
        with self.assertRaises(ValidationError):
            d.purity_permille("silver", "18k")
        with self.assertRaises(ValidationError):
            d.purity_permille("gold", "925")
        with self.assertRaises(ValidationError):
            d.validate_purity("gold", "")
        self.assertEqual(d.validate_purity("gold", " 18K "), "18k")

    def test_pure_metal_mg_exact(self):
        self.assertEqual(d.pure_metal_mg(4200, "gold", "18k"), 3150)
        self.assertEqual(d.pure_metal_mg(1000, "gold", "14k"), 585)
        self.assertEqual(d.pure_metal_mg(0, "gold", "18k"), 0)

    def test_metal_value_worked_example(self):
        # 4,200 mg of 18k at 6,000 cents/g pure = 18,900 cents.
        self.assertEqual(
            d.metal_value_cents(4200, "gold", "18k", 6000), 18900)
        self.assertEqual(
            d.alloy_price_cents_per_gram("gold", "18k", 6000), 4500)

    def test_metal_value_rounds_half_up(self):
        # 1 mg of 24k at 500 cents/g: pure 1 mg, value 0.5 -> 1.
        self.assertEqual(
            d.metal_value_cents(1, "gold", "24k", 500), 1)

    def test_metal_math_rejects_floats_and_bools(self):
        for bad in (1.5, True, "4200", None):
            with self.assertRaises(ValidationError):
                d.metal_value_cents(bad, "gold", "18k", 6000)
        with self.assertRaises(ValidationError):
            d.metal_value_cents(4200, "gold", "18k", 60.0)

    def test_stone_price_exact(self):
        self.assertEqual(d.stone_price_cents(50, 1, 400000), 200000)
        self.assertEqual(d.stone_price_cents(5, 8, 100000), 40000)
        with self.assertRaises(ValidationError):
            d.stone_price_cents(50, 0, 400000)


class RingSizeTests(unittest.TestCase):
    def test_us7_is_uk_n_eu54(self):
        size = d.ring_size(14)
        self.assertEqual(size["us"], "7")
        self.assertEqual(size["uk"], "N")
        self.assertEqual(size["eu"], 54)
        self.assertEqual(size["circumference_tenths_mm"], 544)
        self.assertEqual(size["diameter_tenths_mm"], 173)

    def test_half_sizes(self):
        self.assertEqual(d.ring_size(15)["us"], "7.5")
        self.assertEqual(d.ring_size(6)["uk"], "F")
        self.assertEqual(d.ring_size(26)["uk"], "Z")

    def test_from_uk_eu_circumference(self):
        self.assertEqual(d.ring_size_from_uk("n")["us_x2"], 14)
        self.assertEqual(d.ring_size_from_eu(54)["us_x2"], 14)
        self.assertEqual(d.ring_size_from_eu(57)["us_x2"], 16)
        self.assertEqual(
            d.ring_size_from_circumference(544)["us_x2"], 14)
        self.assertEqual(
            d.ring_size_from_circumference(570)["us"], "8")

    def test_bad_ring_sizes_rejected(self):
        for bad in (0, 5, 27, 14.0, True):
            with self.assertRaises(ValidationError):
                d.ring_size(bad)
        with self.assertRaises(ValidationError):
            d.ring_size_from_uk("AA")


class PieceAndStoneTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"])

    def test_piece_defaults_and_fields(self):
        self.assertEqual(self.piece["metal_type"], "gold")
        self.assertEqual(self.piece["purity"], "18k")
        self.assertEqual(self.piece["weight_mg"], 4200)
        self.assertTrue(self.piece["tag_code"].startswith("JWL-"))

    def test_default_purity_per_metal(self):
        silver = seed_piece(self.svc, self.customer["id"],
                            piece_type="bracelet",
                            metal_type="silver", purity=None)
        self.assertEqual(silver["purity"], "925")

    def test_wrong_purity_rejected(self):
        with self.assertRaises(ValidationError):
            seed_piece(self.svc, self.customer["id"],
                       metal_type="silver", purity="18k")

    def test_ring_size_only_on_rings(self):
        with self.assertRaises(ValidationError):
            seed_piece(self.svc, self.customer["id"],
                       piece_type="necklace", ring_size_us_x2=14)
        ring = seed_piece(self.svc, self.customer["id"],
                          ring_size_us_x2=15)
        self.assertEqual(ring["ring_size_us_x2"], 15)

    def test_weight_bounds(self):
        with self.assertRaises(ValidationError):
            seed_piece(self.svc, self.customer["id"], weight_mg=-1)
        with self.assertRaises(ValidationError):
            seed_piece(self.svc, self.customer["id"],
                       weight_mg=10 ** 8)
        with self.assertRaises(ValidationError):
            seed_piece(self.svc, self.customer["id"],
                       weight_mg=4.2)

    def test_stones_lifecycle_and_count(self):
        stone = self.svc.add_stone(
            self.piece["id"], "diamond", carat_hundredths=50,
            count=1, setting="prong", colour="G", clarity="VS1")
        self.svc.add_stone(self.piece["id"], "diamond",
                           carat_hundredths=5, count=8,
                           setting="pave")
        self.assertEqual(
            self.svc.piece_stone_count(self.piece["id"]), 9)
        history = self.svc.piece_history(self.piece["id"])
        self.assertEqual(len(history["stones"]), 2)
        self.svc.remove_stone(stone["id"])
        self.assertEqual(
            self.svc.piece_stone_count(self.piece["id"]), 8)

    def test_stone_validation(self):
        with self.assertRaises(ValidationError):
            self.svc.add_stone(self.piece["id"], "kryptonite")
        with self.assertRaises(ValidationError):
            self.svc.add_stone(self.piece["id"], "diamond",
                               count=0)
        with self.assertRaises(ValidationError):
            self.svc.add_stone(self.piece["id"], "diamond",
                               carat_hundredths=-5)

    def test_stone_removal_blocked_with_open_job(self):
        stone = self.svc.add_stone(self.piece["id"], "ruby",
                                   carat_hundredths=80)
        make_job(self.svc, self.customer["id"], self.piece["id"])
        with self.assertRaises(ConflictError):
            self.svc.remove_stone(stone["id"])

    def test_intake_freezes_weight_and_stones(self):
        self.svc.add_stone(self.piece["id"], "diamond",
                           carat_hundredths=50, count=2)
        job = make_job(self.svc, self.customer["id"],
                       self.piece["id"])
        self.assertEqual(job["intake_weight_mg"], 4200)
        self.assertEqual(job["intake_stone_count"], 2)
        # Weight is frozen while the job is open (review m3).
        with self.assertRaises(ConflictError):
            self.svc.update_piece(self.piece["id"], weight_mg=4000)
        detail = self.svc.job_detail(job["id"])
        self.assertEqual(detail["intake_weight_mg"], 4200)
        self.assertEqual(detail["qc"]["intake_stone_count"], 2)

    def test_metal_quote_and_piece_value(self):
        quote = self.svc.piece_metal_value(self.piece["id"], 6000)
        self.assertEqual(quote["value_cents"], 18900)
        self.assertEqual(quote["pure_mg"], 3150)
        self.assertEqual(quote["currency"], "USD")

    def test_ring_convert_exactly_one_input(self):
        self.assertEqual(
            self.svc.ring_size_convert(uk="N")["us"], "7")
        with self.assertRaises(ValidationError):
            self.svc.ring_size_convert(us_x2=14, uk="N")
        with self.assertRaises(ValidationError):
            self.svc.ring_size_convert()


class QCInvariantTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"])
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"])
        advance_to_bench(self.svc, self.job["id"])
        self.svc.advance_job(self.job["id"], "quality_check")

    def test_stale_pass_after_rework_same_day(self):
        log_good_qc(self.svc, self.job["id"])
        self.assertTrue(
            self.svc.qc_status(self.job["id"])["passed"])
        # Rework and straight back to QC on the same day: the
        # pre-rework pass must not count.
        self.svc.advance_job(self.job["id"], "bench_work")
        self.svc.advance_job(self.job["id"], "quality_check")
        status = self.svc.qc_status(self.job["id"])
        self.assertFalse(status["passed"])
        self.assertEqual(status["rework_count"], 1)
        with self.assertRaises(ConflictError):
            self.svc.advance_job(self.job["id"], "ready")
        log_good_qc(self.svc, self.job["id"])
        self.assertEqual(
            self.svc.advance_job(self.job["id"], "ready")["status"],
            "ready")

    def test_qc_each_criterion_can_fail(self):
        for args, kwargs in (
                ((900, 95, 0), {}),          # weight variance
                ((10, 40, 0), {}),           # finish
                ((10, 95, 1), {}),           # stone count
                ((10, 95, 0), {"sizing_ok": False})):
            row = self.svc.log_qc(self.job["id"], *args, **kwargs)
            self.assertEqual(row["passed"], 0)
            self.assertFalse(
                self.svc.qc_status(self.job["id"])["passed"])

    def test_qc_pass_frozen_on_row(self):
        row = log_good_qc(self.svc, self.job["id"])
        self.assertIsNone(row)
        latest = self.svc.list_qc_logs(self.job["id"])[-1]
        self.assertEqual(latest["passed"], 1)
        self.assertEqual(latest["sizing_ok"], 1)


class DepositInvariantTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"])
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"])

    def test_deposit_refund_after_bench_blocked(self):
        self.svc.advance_job(self.job["id"], "assessment")
        self.svc.approve_estimate(self.job["id"])
        deposit = self.svc.collect_deposit(self.job["id"])
        self.svc.advance_job(self.job["id"], "bench_work")
        with self.assertRaises(ConflictError):
            self.svc.refund_payment(deposit["id"], 1000)
        # Money above the deposit due can still be refunded.
        extra = self.svc.add_payment(10000, job_id=self.job["id"])
        refund = self.svc.refund_payment(extra["id"], 10000)
        self.assertEqual(refund["amount_cents"], 10000)

    def test_material_after_approval_raises_deposit_gate(self):
        wire = seed_inventory(self.svc)[0]
        advance_to_bench(self.svc, self.job["id"])
        # Fitting materials bills 6,400 more; deposit due rises
        # from 42,500 to 45,700 and QC is gated until topped up.
        self.svc.add_material_to_job(self.job["id"], wire["id"], 2)
        detail = self.svc.job_detail(self.job["id"])
        self.assertEqual(detail["deposit_due_cents"], 45700)
        with self.assertRaises(ConflictError):
            self.svc.advance_job(self.job["id"], "quality_check")
        self.svc.add_payment(3200, job_id=self.job["id"])
        self.assertEqual(
            self.svc.advance_job(
                self.job["id"], "quality_check")["status"],
            "quality_check")


class ConsumeMaterialsTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"])
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"])
        advance_to_bench(self.svc, self.job["id"])
        self.wire = self.svc.add_inventory_item(
            "AU18-MG", "18k wire per mg", "metal_wire", "mg",
            quantity=5000, reorder_level=1000, cost_cents=4,
            retail_price_cents=7, metal_type="gold", purity="18k")
        self.stones = self.svc.add_inventory_item(
            "DIA-050", "Diamond 0.50ct", "stone", "piece",
            quantity=3, cost_cents=90000,
            retail_price_cents=150000, stone_type="diamond",
            carat_hundredths=50)

    def test_all_or_nothing(self):
        with self.assertRaises(ConflictError):
            self.svc.consume_materials(self.job["id"], [
                {"item_id": self.wire["id"], "quantity": 800},
                {"item_id": self.stones["id"], "quantity": 99}])
        self.assertEqual(
            self.svc.get_inventory_item(self.wire["id"])
            ["quantity"], 5000)
        self.assertEqual(
            self.svc.get_inventory_item(self.stones["id"])
            ["quantity"], 3)

    def test_consume_exactly_once_with_key(self):
        lines = [{"item_id": self.wire["id"], "quantity": 800},
                 {"item_id": self.stones["id"], "quantity": 1}]
        self.svc.consume_materials(self.job["id"], lines,
                                   idempotency_key="bench-1")
        self.svc.consume_materials(self.job["id"], lines,
                                   idempotency_key="bench-1")
        self.assertEqual(
            self.svc.get_inventory_item(self.wire["id"])
            ["quantity"], 4200)
        self.assertEqual(
            self.svc.get_inventory_item(self.stones["id"])
            ["quantity"], 2)
        with self.assertRaises(Exception):
            self.svc.consume_materials(
                self.job["id"],
                [{"item_id": self.wire["id"], "quantity": 1}],
                idempotency_key="bench-1")

    def test_duplicate_lines_rejected(self):
        with self.assertRaises(ValidationError):
            self.svc.consume_materials(self.job["id"], [
                {"item_id": self.wire["id"], "quantity": 1},
                {"item_id": self.wire["id"], "quantity": 2}])

    def test_concurrent_consumption_once(self):
        results = []

        def worker():
            try:
                self.svc.consume_materials(
                    self.job["id"],
                    [{"item_id": self.stones["id"], "quantity": 3}],
                    idempotency_key="race-1")
                results.append("ok")
            except Exception as exc:  # noqa: BLE001
                results.append(type(exc).__name__)

        threads = [threading.Thread(target=worker)
                   for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(
            self.svc.get_inventory_item(self.stones["id"])
            ["quantity"], 0)

    def test_metal_usage_report(self):
        self.svc.consume_materials(self.job["id"], [
            {"item_id": self.wire["id"], "quantity": 800}])
        self.svc.adjust_stock(self.wire["id"], -100, "waste",
                              job_id=self.job["id"])
        report = Reports(self.svc).metal_usage_report()
        entry = report["by_metal_purity"][0]
        self.assertEqual(entry["metal_type"], "gold")
        self.assertEqual(entry["net_consumed"], 900)
        self.assertEqual(entry["pure_mg"], 675)
        self.assertEqual(entry["cost_cents"], 3600)


class RestoreTamperTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"])
        self.svc.add_stone(self.piece["id"], "diamond",
                           carat_hundredths=50)
        self.job = make_job(self.svc, self.customer["id"],
                            self.piece["id"])
        advance_to_ready(self.svc, self.job["id"])

    def tampered(self, mutate):
        data = copy.deepcopy(backup(self.svc))
        mutate(data["tables"])
        with self.assertRaises(ValidationError):
            validate_backup(data)

    def test_legit_backup_restores(self):
        other = make_service()
        restore(other, backup(self.svc))
        self.assertEqual(other.get_job(1)["status"], "ready")
        self.assertEqual(len(other.list_stones(1)), 1)

    def test_purity_tamper_rejected(self):
        self.tampered(lambda t: t["pieces"][0].update(
            purity="925"))

    def test_weight_tamper_rejected(self):
        self.tampered(lambda t: t["pieces"][0].update(
            weight_mg=-5))

    def test_stone_dangling_piece_rejected(self):
        self.tampered(lambda t: t["stones"][0].update(
            piece_id=999))

    def test_stone_count_tamper_rejected(self):
        self.tampered(lambda t: t["stones"][0].update(count=0))

    def test_qc_epoch_tamper_rejected(self):
        # Ready job whose only QC pass sits in another epoch.
        self.tampered(lambda t: t["qc_logs"][0].update(epoch=7))

    def test_qc_passed_flag_tamper_rejected(self):
        self.tampered(lambda t: t["qc_logs"][0].update(
            weight_variance_mg=99999))

    def test_unknown_stone_field_rejected(self):
        self.tampered(lambda t: t["stones"][0].update(
            secret="x"))

    def test_bool_as_int_rejected(self):
        self.tampered(lambda t: t["pieces"][0].update(
            weight_mg=True))


class CsvStonesTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_service()
        seed_catalog(self.svc)
        self.customer = seed_customer(self.svc)
        self.piece = seed_piece(self.svc, self.customer["id"])

    def test_stones_export_import(self):
        self.svc.add_stone(self.piece["id"], "sapphire",
                           carat_hundredths=120, setting="bezel")
        text = export_csv(self.svc, "stones")
        self.assertIn("sapphire", text)
        other = make_service()
        seed_catalog(other)
        cust = seed_customer(other)
        piece = seed_piece(other, cust["id"])
        result = import_csv(
            other, "stones",
            "piece_id,stone_type,carat_hundredths,count,setting\n"
            f"{piece['id']},ruby,80,1,prong\n")
        self.assertEqual(result["imported"], 1)
        self.assertEqual(other.piece_stone_count(piece["id"]), 1)

    def test_stones_import_all_or_nothing(self):
        with self.assertRaises(ValidationError):
            import_csv(
                self.svc, "stones",
                "piece_id,stone_type,count\n"
                f"{self.piece['id']},ruby,1\n"
                f"{self.piece['id']},kryptonite,1\n")
        self.assertEqual(self.svc.list_stones(self.piece["id"]),
                         [])


if __name__ == "__main__":
    unittest.main()
