"""Geometry and pricing math: exact integer mm/mm2 and cents."""
import unittest

from helpers import FrameTestCase
from framedesk import domain as d
from framedesk.errors import ValidationError


class GeometryTests(FrameTestCase):
    def geo(self, **kw):
        base = dict(mat_border_mm=60, moulding_width_mm=30)
        base.update(kw)
        return d.frame_geometry(400, 300, **base)

    def test_window_shrinks_by_overlap(self):
        geo = self.geo()
        self.assertEqual((geo["window_width_mm"],
                          geo["window_height_mm"]), (390, 290))

    def test_mat_outer_adds_border_both_sides(self):
        geo = self.geo()
        self.assertEqual((geo["mat_outer_width_mm"],
                          geo["mat_outer_height_mm"]), (520, 420))

    def test_rabbet_equals_mat_outer(self):
        geo = self.geo()
        self.assertEqual(geo["rabbet_width_mm"],
                         geo["mat_outer_width_mm"])

    def test_glass_is_rabbet_minus_clearance(self):
        geo = self.geo()
        self.assertEqual((geo["glass_width_mm"],
                          geo["glass_height_mm"]), (518, 418))

    def test_backing_matches_glass(self):
        geo = self.geo()
        self.assertEqual(geo["backing_width_mm"],
                         geo["glass_width_mm"])
        self.assertEqual(geo["backing_area_mm2"],
                         geo["glass_area_mm2"])

    def test_outer_adds_moulding_both_sides(self):
        geo = self.geo()
        self.assertEqual((geo["outer_width_mm"],
                          geo["outer_height_mm"]), (580, 480))

    def test_moulding_pieces_are_outer_sides(self):
        self.assertEqual(self.geo()["moulding_pieces_mm"],
                         [580, 580, 480, 480])

    def test_perimeter(self):
        self.assertEqual(self.geo()["moulding_perimeter_mm"], 2120)

    def test_cut_length_adds_kerf_per_cut(self):
        self.assertEqual(self.geo()["moulding_cut_length_mm"],
                         2120 + 12)

    def test_required_adds_waste_ceiling(self):
        # ceil(2132 * 1.10) = ceil(2345.2) = 2346
        self.assertEqual(self.geo()["moulding_required_mm"], 2346)

    def test_waste_mm_is_required_minus_perimeter(self):
        geo = self.geo()
        self.assertEqual(geo["moulding_waste_mm"], 2346 - 2120)

    def test_no_mat_window_is_full_artwork(self):
        geo = self.geo(mat_border_mm=0)
        self.assertEqual((geo["window_width_mm"],
                          geo["window_height_mm"]), (400, 300))
        self.assertEqual(geo["mat_overlap_mm"], 0)

    def test_no_mat_outer_is_artwork_plus_moulding(self):
        geo = self.geo(mat_border_mm=0)
        self.assertEqual((geo["outer_width_mm"],
                          geo["outer_height_mm"]), (460, 360))

    def test_areas(self):
        geo = self.geo()
        self.assertEqual(geo["artwork_area_mm2"], 120000)
        self.assertEqual(geo["mat_board_area_mm2"], 520 * 420)
        self.assertEqual(geo["glass_area_mm2"], 518 * 418)
        self.assertEqual(geo["outer_area_mm2"], 580 * 480)

    def test_mat_visible_area(self):
        geo = self.geo()
        self.assertEqual(geo["mat_visible_area_mm2"],
                         520 * 420 - 390 * 290)

    def test_diagonal_is_integer_sqrt(self):
        geo = self.geo()
        self.assertEqual(geo["diagonal_mm"], 752)  # sqrt(580^2+480^2)

    def test_aspect_ratio_bps(self):
        self.assertEqual(self.geo()["aspect_ratio_bps"], 13333)

    def test_zero_waste_and_kerf(self):
        geo = self.geo(kerf_mm=0, waste_bps=0)
        self.assertEqual(geo["moulding_required_mm"], 2120)

    def test_custom_overlap(self):
        geo = self.geo(mat_overlap_mm=10)
        self.assertEqual(geo["window_width_mm"], 380)

    def test_custom_clearance(self):
        geo = self.geo(glass_clearance_mm=4)
        self.assertEqual(geo["glass_width_mm"], 516)

    def test_square_artwork(self):
        geo = d.frame_geometry(500, 500, 50, 25)
        self.assertEqual(geo["outer_width_mm"],
                         geo["outer_height_mm"])
        self.assertEqual(geo["aspect_ratio_bps"], 10000)

    def test_portrait_artwork(self):
        geo = d.frame_geometry(300, 400, 60, 30)
        self.assertEqual((geo["outer_width_mm"],
                          geo["outer_height_mm"]), (480, 580))

    def test_overlap_swallowing_artwork_rejected(self):
        with self.assertRaises(ValidationError):
            d.frame_geometry(20, 300, 60, 30, mat_overlap_mm=10)

    def test_clearance_larger_than_package_rejected(self):
        with self.assertRaises(ValidationError):
            d.frame_geometry(30, 30, 0, 30, glass_clearance_mm=50)

    def test_artwork_too_small_rejected(self):
        self.assertFails(d.frame_geometry, 5, 300)

    def test_artwork_too_large_rejected(self):
        self.assertFails(d.frame_geometry, 6000, 300)

    def test_mat_border_too_large_rejected(self):
        self.assertFails(d.frame_geometry, 400, 300, 700, 30)

    def test_moulding_too_wide_rejected(self):
        self.assertFails(d.frame_geometry, 400, 300, 60, 500)

    def test_outer_limit_rejected(self):
        # 5000 + 2*600 + 2*400 = 7000 ok; height pushes over via mat
        with self.assertRaises(ValidationError):
            d.frame_geometry(5000, 5000, 600, 400)

    def test_float_dimension_rejected(self):
        self.assertFails(d.frame_geometry, 400.5, 300)

    def test_bool_dimension_rejected(self):
        self.assertFails(d.frame_geometry, True, 300)

    def test_nan_dimension_rejected(self):
        self.assertFails(d.frame_geometry, float("nan"), 300)

    def test_negative_border_rejected(self):
        self.assertFails(d.frame_geometry, 400, 300, -1, 30)

    def test_waste_over_100_percent_rejected(self):
        self.assertFails(d.frame_geometry, 400, 300, 60, 30,
                         waste_bps=10001)


class SheetsTests(FrameTestCase):
    def test_piece_fits_one_sheet(self):
        plan = d.sheets_needed(520, 420, 815, 1200)
        self.assertEqual(plan["sheets"], 1)
        self.assertFalse(plan["rotated"])

    def test_waste_area(self):
        plan = d.sheets_needed(520, 420, 815, 1200)
        self.assertEqual(plan["waste_area_mm2"],
                         815 * 1200 - 520 * 420)

    def test_utilization_bps(self):
        plan = d.sheets_needed(500, 500, 1000, 1000)
        self.assertEqual(plan["utilization_bps"], 2500)

    def test_rotated_fit(self):
        plan = d.sheets_needed(1100, 700, 815, 1200)
        self.assertTrue(plan["rotated"])
        self.assertEqual(plan["sheets"], 1)

    def test_piece_larger_than_sheet_rejected(self):
        self.assertFails(d.sheets_needed, 1300, 900, 815, 1200)

    def test_exact_sheet_size_no_waste(self):
        plan = d.sheets_needed(815, 1200, 815, 1200)
        self.assertEqual(plan["waste_area_mm2"], 0)
        self.assertEqual(plan["utilization_bps"], 10000)

    def test_zero_sheet_rejected(self):
        self.assertFails(d.sheets_needed, 100, 100, 0, 100)


class PricingTests(FrameTestCase):
    def test_price_per_meter_rounds_up(self):
        # 2346mm at 1800c/m = 4222.8 -> 4223
        self.assertEqual(
            d.price_material(2346, 1800, "per_meter"), 4223)

    def test_price_per_sqm_rounds_up(self):
        # 218400mm2 at 3000c/sqm = 655.2 -> 656
        self.assertEqual(
            d.price_material(218400, 3000, "per_sqm"), 656)

    def test_price_per_sheet(self):
        self.assertEqual(d.price_material(2, 900, "per_sheet"),
                         1800)

    def test_price_per_piece(self):
        self.assertEqual(d.price_material(3, 650, "per_piece"),
                         1950)

    def test_price_zero_quantity(self):
        self.assertEqual(d.price_material(0, 1800, "per_meter"), 0)

    def test_quote_breakdown(self):
        quote = d.quote_frame(
            400, 300, mat_border_mm=60, moulding_width_mm=30,
            moulding_price_per_meter_cents=1800,
            mat_price_per_sqm_cents=3000,
            glass_price_per_sqm_cents=4000,
            backing_price_per_sqm_cents=1000,
            labor_minutes=90, labor_rate_cents_per_hour=3000,
            hardware_cents=650)
        self.assertEqual(quote["moulding_cents"], 4223)
        self.assertEqual(quote["mat_cents"], 656)
        self.assertEqual(quote["glass_cents"], 867)  # 866.096 up
        self.assertEqual(quote["backing_cents"], 217)
        self.assertEqual(quote["labor_cents"], 4500)
        self.assertEqual(quote["materials_cents"],
                         4223 + 656 + 867 + 217 + 650)
        self.assertEqual(quote["total_cents"],
                         quote["materials_cents"] + 4500)

    def test_quote_no_mat_no_mat_charge(self):
        quote = d.quote_frame(400, 300, mat_border_mm=0,
                              mat_price_per_sqm_cents=3000)
        self.assertEqual(quote["mat_cents"], 0)

    def test_quote_no_moulding_no_charge(self):
        quote = d.quote_frame(400, 300, moulding_width_mm=0,
                              moulding_price_per_meter_cents=1800)
        self.assertEqual(quote["moulding_cents"], 0)

    def test_quote_labor_rounds_up(self):
        quote = d.quote_frame(400, 300, labor_minutes=10,
                              labor_rate_cents_per_hour=1000)
        self.assertEqual(quote["labor_cents"], 167)  # 166.67 up

    def test_quote_markup_then_discount(self):
        quote = d.quote_frame(400, 300, hardware_cents=10000,
                              markup_bps=1000, discount_bps=1000)
        self.assertEqual(quote["markup_cents"], 1000)
        self.assertEqual(quote["discount_cents"], 1100)
        self.assertEqual(quote["total_cents"], 9900)

    def test_quote_discount_cap(self):
        self.assertFails(d.quote_frame, 400, 300,
                         discount_bps=5001)

    def test_quote_negative_price_rejected(self):
        self.assertFails(d.quote_frame, 400, 300,
                         hardware_cents=-1)

    def test_quote_float_price_rejected(self):
        self.assertFails(d.quote_frame, 400, 300,
                         hardware_cents=10.5)

    def test_mat_suggestion_standard(self):
        suggestion = d.suggest_mat_border(400, 300)
        self.assertEqual(suggestion["border_mm"], 60)
        self.assertEqual(suggestion["outer_width_mm"], 520)

    def test_mat_suggestion_wide(self):
        self.assertEqual(
            d.suggest_mat_border(400, 300, "wide")["border_mm"],
            100)

    def test_mat_suggestion_narrow_clamped(self):
        self.assertEqual(
            d.suggest_mat_border(400, 300, "narrow")["border_mm"],
            37)

    def test_mat_suggestion_bottom_weighted(self):
        suggestion = d.suggest_mat_border(400, 300,
                                          "bottom_weighted")
        self.assertEqual(suggestion["bottom_mm"], 75)
        self.assertEqual(suggestion["outer_height_mm"], 435)

    def test_mat_suggestion_small_artwork_floor(self):
        self.assertEqual(
            d.suggest_mat_border(100, 100)["border_mm"], 40)

    def test_mat_suggestion_bad_style(self):
        self.assertFails(d.suggest_mat_border, 400, 300, "huge")

    def test_standard_fit_a4(self):
        fit = d.standard_size_fit(200, 290)
        self.assertEqual(fit["name"], "A4")
        self.assertTrue(fit["fits"])

    def test_standard_fit_rotated(self):
        fit = d.standard_size_fit(290, 200)
        self.assertTrue(fit["fits"])
        self.assertTrue(fit["rotated"])

    def test_standard_fit_none(self):
        fit = d.standard_size_fit(2000, 2000)
        self.assertFalse(fit["fits"])

    def test_standard_fit_waste(self):
        fit = d.standard_size_fit(210, 297)
        self.assertEqual(fit["waste_area_mm2"], 0)

    def test_service_geometry_uses_settings(self):
        self.service.update_settings(default_waste_bps=0,
                                     default_kerf_mm=0)
        geo = self.service.geometry(400, 300, mat_border_mm=60,
                                    moulding_width_mm=30)
        self.assertEqual(geo["moulding_required_mm"], 2120)

    def test_service_cut_list(self):
        cut = self.service.cut_list(400, 300, mat_border_mm=60,
                                    moulding_width_mm=30)
        self.assertEqual(cut["glass_mm"], [518, 418])
        self.assertEqual(cut["outer_mm"], [580, 480])

    def test_service_price_quote(self):
        quote = self.service.price_quote(
            400, 300, mat_border_mm=60,
            moulding_price_per_meter_cents=1800)
        self.assertEqual(quote["moulding_cents"], 4223)


if __name__ == "__main__":
    unittest.main()
