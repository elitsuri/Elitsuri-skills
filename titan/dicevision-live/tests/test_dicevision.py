"""Unit + simulation end-to-end tests for DiceVision Live."""
import json
import threading
import unittest
import urllib.request

from dicevision.engine import Engine
from dicevision.frames import Frame, bright_region, motion_region
from dicevision.pips import count_pips
from dicevision.predict import predict
from dicevision.server import DiceVisionServer
from dicevision.simulate import render_frame, simulate_roll
from dicevision.tracking import DieTracker


class TestFrames(unittest.TestCase):
    def test_frame_size_validation(self):
        with self.assertRaises(ValueError):
            Frame(4, 4, b"\x00" * 3)

    def test_motion_region_finds_moving_die(self):
        a = render_frame(40, 60, 13, 0.2, 5, 0.0)
        b = render_frame(52, 60, 13, 0.4, 5, 0.05)
        region = motion_region(a, b)
        self.assertIsNotNone(region)
        self.assertGreater(region.changed_pixels, 50)
        self.assertTrue(35 < region.centroid_x < 60)

    def test_motion_region_none_when_still(self):
        a = render_frame(80, 60, 13, 0.2, 5, 0.0)
        self.assertIsNone(motion_region(a, a))

    def test_bright_region_finds_resting_die(self):
        frame = render_frame(80, 60, 13, 0.0, 3, 0.0)
        region = bright_region(frame)
        self.assertIsNotNone(region)
        self.assertAlmostEqual(region.centroid_x, 80, delta=3)
        self.assertAlmostEqual(region.centroid_y, 60, delta=3)


class TestPips(unittest.TestCase):
    def test_counts_all_faces(self):
        for face in range(1, 7):
            frame = render_frame(80, 60, 14, 0.0, face, 0.0)
            region = bright_region(frame)
            self.assertEqual(count_pips(frame, region), face, f"face {face}")

    def test_counts_rotated_die(self):
        for face in (2, 5, 6):
            frame = render_frame(80, 60, 14, 0.6, face, 0.0)
            region = bright_region(frame)
            self.assertEqual(count_pips(frame, region), face, f"face {face}")

    def test_blank_frame_unreadable(self):
        frame = Frame.blank(160, 120, 42)
        self.assertIsNone(bright_region(frame))


class TestPrediction(unittest.TestCase):
    def test_uniform_prior_without_frames(self):
        p = predict([])
        self.assertAlmostEqual(sum(p.distribution.values()), 1.0)
        self.assertAlmostEqual(p.confidence, 1 / 6, places=3)

    def test_distribution_always_sums_to_one(self):
        roll = simulate_roll(11)
        tracker = DieTracker()
        for frame in roll.frames:
            tracker.update(frame)
            p = predict(tracker.history)
            self.assertAlmostEqual(sum(p.distribution.values()), 1.0, places=6)
            self.assertIn(p.best_face, range(1, 7))

    def test_confidence_sharpens_as_die_settles(self):
        roll = simulate_roll(4)
        engine = Engine()
        early, late = [], []
        for i, frame in enumerate(roll.frames):
            state = engine.ingest(frame, source="simulation")
            conf = state["prediction"]["confidence"]
            if i < len(roll.frames) // 3:
                early.append(conf)
            if i > len(roll.frames) * 2 // 3:
                late.append(conf)
        self.assertGreater(max(late), max(early))
        self.assertGreater(late[-1], 0.8)


class TestSimulationEndToEnd(unittest.TestCase):
    def test_final_face_read_correctly(self):
        for seed in range(6):
            roll = simulate_roll(seed)
            engine = Engine()
            state = {}
            for frame in roll.frames:
                state = engine.ingest(frame, source="simulation")
            self.assertEqual(state["face_read"], roll.final_face,
                             f"seed {seed}")
            self.assertEqual(state["prediction"]["best_face"], roll.final_face)

    def test_roll_is_logged_with_accuracy(self):
        roll = simulate_roll(2)
        engine = Engine()
        for frame in roll.frames:
            engine.ingest(frame, source="simulation")
        self.assertEqual(len(engine.rolls), 1)
        self.assertEqual(engine.rolls[0].final_face, roll.final_face)
        self.assertIsNotNone(engine.rolls[0].correct)

    def test_late_prediction_beats_chance(self):
        # Prediction at 75% of the roll must beat the 1/6 chance baseline
        # by a wide margin across seeds; mid-roll accuracy is reported in
        # docs/REPORT.md, not asserted as certainty.
        correct = 0
        seeds = range(12)
        for seed in seeds:
            roll = simulate_roll(seed)
            engine = Engine()
            snap = None
            for i, frame in enumerate(roll.frames):
                state = engine.ingest(frame, source="simulation")
                if i == int(len(roll.frames) * 0.75):
                    snap = state["prediction"]
            correct += snap["best_face"] == roll.final_face
        self.assertGreaterEqual(correct, 6)  # >=50% vs 16.7% chance

    def test_simulation_covers_all_faces(self):
        finals = {simulate_roll(seed).final_face for seed in range(30)}
        self.assertEqual(finals, {1, 2, 3, 4, 5, 6})

    def test_single_frame_confidence_capped(self):
        engine = Engine()
        state = engine.ingest(render_frame(80, 60, 13, 0.0, 5, 0.0))
        self.assertLessEqual(state["prediction"]["confidence"], 0.65)

    def test_spin_in_place_not_settled(self):
        engine = Engine()
        state = {}
        for i in range(30):
            face = [1, 2, 6, 5][i % 4]
            state = engine.ingest(
                render_frame(80, 60, 13, i * 0.4, face, i * 0.05))
        self.assertFalse(state["settled"])
        self.assertLessEqual(state["prediction"]["confidence"], 0.65)

    def test_deterministic_per_seed(self):
        a, b = simulate_roll(7), simulate_roll(7)
        self.assertEqual(a.final_face, b.final_face)
        self.assertEqual(len(a.frames), len(b.frames))


class TestServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = DiceVisionServer(("127.0.0.1", 0))
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def _get(self, path, token=True):
        sep = "&" if "?" in path else "?"
        suffix = f"{sep}token={self.server.token}" if token else ""
        with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}{path}{suffix}", timeout=5) as r:
            return r.status, r.read()

    def test_dashboard_and_phone_pages(self):
        status, body = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"DiceVision Live", body)
        status, body = self._get("/phone")
        self.assertEqual(status, 200)
        self.assertIn(b"getUserMedia", body)

    def test_frame_ingest_and_state(self):
        frame = render_frame(80, 60, 13, 0.1, 4, 0.0)
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/frame?w=160&h=120&token={self.server.token}",
            data=frame.pixels, method="POST",
            headers={"Content-Type": "application/octet-stream"})
        with urllib.request.urlopen(req, timeout=5) as r:
            payload = json.loads(r.read())
        self.assertTrue(payload["ok"])
        status, body = self._get("/state")
        state = json.loads(body)
        self.assertEqual(state["source"], "phone")
        self.assertGreaterEqual(state["frames_received"], 1)
        status, raw = self._get("/frame.raw")
        self.assertEqual(len(raw), 160 * 120)

    def test_bad_frame_rejected(self):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/frame?w=160&h=120&token={self.server.token}",
            data=b"\x00" * 10, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)

    def test_unauthorized_without_token(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get("/state", token=False)
        self.assertEqual(ctx.exception.code, 401)

    def test_health(self):
        status, body = self._get("/health")
        self.assertTrue(json.loads(body)["ok"])


if __name__ == "__main__":
    unittest.main()
