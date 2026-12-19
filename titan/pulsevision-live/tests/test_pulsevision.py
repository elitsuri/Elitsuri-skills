"""PulseVision Live tests: estimator accuracy on known ground truth."""
import json
import random
import threading
import unittest
import urllib.error
import urllib.request

from pulsevision.engine import Engine
from pulsevision.roi import analyze_frame, frame_motion, is_skin
from pulsevision.server import PulseVisionServer
from pulsevision.signal import estimate_bpm
from pulsevision.simulate import simulate_frames, simulate_signal

BASE = 1_000_000.0


def run_signal(bpm, **kwargs):
    sim = simulate_signal(bpm=bpm, **kwargs)
    return estimate_bpm(sim["times"], sim["green"], sim["motion"])


class TestEstimator(unittest.TestCase):
    def test_recovers_72_bpm(self):
        est = run_signal(72)
        self.assertIsNotNone(est["bpm"])
        self.assertAlmostEqual(est["bpm"], 72, delta=3)
        self.assertGreater(est["confidence"], 0.5)

    def test_recovers_various_rates(self):
        for bpm in (55, 63, 80, 90, 110, 130):
            with self.subTest(bpm=bpm):
                est = run_signal(bpm, seed=bpm)
                self.assertAlmostEqual(est["bpm"], bpm, delta=4)

    def test_motion_spikes_filtered(self):
        est = run_signal(72, motion_spikes=25)
        self.assertAlmostEqual(est["bpm"], 72, delta=4)
        self.assertGreater(est["motion_fraction"], 0)

    def test_heavy_noise_still_close(self):
        est = run_signal(80, noise=0.7)
        self.assertAlmostEqual(est["bpm"], 80, delta=5)

    def test_pure_noise_low_confidence(self):
        rng = random.Random(7)
        times = [i / 15 for i in range(300)]
        green = [148 + rng.gauss(0, 1.0) for _ in times]
        est = estimate_bpm(times, green)
        self.assertLess(est["confidence"], 0.55)

    def test_too_short_returns_none(self):
        sim = simulate_signal(bpm=72, seconds=4)
        est = estimate_bpm(sim["times"], sim["green"], sim["motion"])
        self.assertIsNone(est["bpm"])

    def test_methods_agree(self):
        est = run_signal(72)
        self.assertAlmostEqual(est["spectral_bpm"], est["autocorr_bpm"],
                               delta=8)


class TestRoi(unittest.TestCase):
    def test_skin_heuristic(self):
        self.assertTrue(is_skin(205, 152, 122))
        self.assertTrue(is_skin(120, 82, 60))
        self.assertFalse(is_skin(38, 44, 58))    # dark background
        self.assertFalse(is_skin(40, 180, 60))   # green object
        self.assertFalse(is_skin(230, 230, 230))  # white wall

    def test_face_frame_roi(self):
        frames = simulate_frames(bpm=72, seconds=1)
        frame = frames[0]
        roi = analyze_frame(frame["width"], frame["height"], frame["rgb"])
        self.assertTrue(roi["ok"])
        self.assertEqual(roi["region"], "forehead")
        self.assertGreater(roi["roi_pixels"], 40)
        self.assertGreater(roi["skin_coverage"], 0.1)

    def test_blank_frame_no_face(self):
        rgb = bytes([38, 44, 58]) * (96 * 72)
        roi = analyze_frame(96, 72, rgb)
        self.assertFalse(roi["ok"])

    def test_bad_frame_size(self):
        self.assertFalse(analyze_frame(96, 72, b"\x00" * 10)["ok"])

    def test_motion_metric(self):
        a = bytes([100, 150, 120]) * (96 * 72)
        b = bytes([100, 170, 120]) * (96 * 72)
        self.assertEqual(frame_motion(a, a), 0.0)
        self.assertAlmostEqual(frame_motion(a, b), 20.0)


class TestEngine(unittest.TestCase):
    def test_simulated_frames_end_to_end(self):
        frames = simulate_frames(bpm=72, seconds=20)
        engine = Engine()
        state = {}
        for frame in frames:
            state = engine.ingest_frame(
                frame["width"], frame["height"], frame["rgb"],
                timestamp=BASE + frame["timestamp"], source="simulation")
        est = state["estimate"]
        self.assertIsNotNone(est["bpm"])
        self.assertAlmostEqual(est["bpm"], 72, delta=5)
        self.assertTrue(state["history"])
        self.assertTrue(state["signal"])

    def test_simulated_signal_90(self):
        sim = simulate_signal(bpm=90)
        engine = Engine()
        state = {}
        for t, g, m in zip(sim["times"], sim["green"], sim["motion"]):
            state = engine.ingest_sample(g, m, timestamp=BASE + t)
        self.assertAlmostEqual(state["estimate"]["bpm"], 90, delta=4)

    def test_reset_clears(self):
        engine = Engine()
        engine.ingest_sample(150.0, timestamp=BASE)
        state = engine.reset()
        self.assertIsNone(state["estimate"]["bpm"])
        self.assertEqual(state["history"], [])


class TestServer(unittest.TestCase):
    def setUp(self):
        self.server = PulseVisionServer(("127.0.0.1", 0), token="test-token")
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _get(self, path):
        with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}{path}", timeout=5) as r:
            return r.status, r.read()

    def test_unauthorized_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get("/api/state")
        self.assertEqual(ctx.exception.code, 401)

    def test_dashboard_hebrew_rtl(self):
        status, body = self._get("/?token=test-token")
        self.assertEqual(status, 200)
        text = body.decode()
        self.assertIn('dir="rtl"', text)
        self.assertIn("PulseVision", text)
        self.assertIn("לא מכשיר רפואי", text)

    def test_frame_ingest_and_state(self):
        frame = simulate_frames(bpm=72, seconds=1)[0]
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/frame?w=96&h=72"
            "&token=test-token",
            data=frame["rgb"], method="POST",
            headers={"Content-Type": "application/octet-stream"})
        with urllib.request.urlopen(req, timeout=5) as r:
            payload = json.loads(r.read())
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["roi"]["ok"])
        status, body = self._get("/api/state?token=test-token")
        state = json.loads(body)
        self.assertEqual(state["frames_seen"], 1)

    def test_bad_frame_rejected(self):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/frame?w=96&h=72"
            "&token=test-token",
            data=b"\x00" * 100, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
