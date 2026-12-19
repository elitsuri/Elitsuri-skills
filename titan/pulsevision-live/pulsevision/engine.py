"""Live session engine: ingest frames/samples, estimate, keep history."""
from __future__ import annotations

import threading
import time
from collections import deque

from .roi import analyze_frame, frame_motion
from .signal import estimate_bpm

WINDOW_SECONDS = 15.0
MAX_SAMPLES = 4000
MAX_HISTORY = 200


class Engine:
    def __init__(self):
        self._lock = threading.Lock()
        self._times: deque[float] = deque(maxlen=MAX_SAMPLES)
        self._green: deque[float] = deque(maxlen=MAX_SAMPLES)
        self._motion: deque[float] = deque(maxlen=MAX_SAMPLES)
        self._prev_rgb: bytes | None = None
        self._last_roi: dict = {"ok": False, "reason": "waiting for camera"}
        self._estimate: dict = {"bpm": None, "confidence": 0.0}
        self._history: list[dict] = []
        self._log: list[str] = []
        self._source = "none"
        self._frames_seen = 0
        self._started = time.time()

    # -- ingest ---------------------------------------------------------
    def ingest_frame(self, width: int, height: int, rgb: bytes,
                     timestamp: float | None = None,
                     source: str = "camera") -> dict:
        ts = timestamp if timestamp is not None else time.time()
        motion = frame_motion(self._prev_rgb, rgb)
        self._prev_rgb = rgb
        roi = analyze_frame(width, height, rgb)
        with self._lock:
            self._source = source
            self._frames_seen += 1
            self._last_roi = roi
            if roi.get("ok"):
                self._append(ts, roi["mean_g"], motion)
            return self._state_locked()

    def ingest_sample(self, green: float, motion: float = 0.0,
                      timestamp: float | None = None,
                      source: str = "simulation") -> dict:
        ts = timestamp if timestamp is not None else time.time()
        with self._lock:
            self._source = source
            self._frames_seen += 1
            self._last_roi = {"ok": True, "region": "simulation",
                              "mean_g": green}
            self._append(ts, green, motion)
            return self._state_locked()

    def _append(self, ts: float, green: float, motion: float) -> None:
        if self._times and ts <= self._times[-1]:
            ts = self._times[-1] + 0.001
        self._times.append(ts)
        self._green.append(green)
        self._motion.append(motion)
        # Keep only the analysis window (plus a small margin).
        cutoff = ts - WINDOW_SECONDS - 2.0
        while self._times and self._times[0] < cutoff:
            self._times.popleft()
            self._green.popleft()
            self._motion.popleft()
        self._recompute(ts)

    def _recompute(self, now: float) -> None:
        times = list(self._times)
        if not times or times[-1] - times[0] < 8.0:
            self._estimate = {"bpm": None, "confidence": 0.0,
                              "coverage_seconds":
                                  round(times[-1] - times[0], 1)
                                  if len(times) > 1 else 0.0}
            return
        est = estimate_bpm(times, list(self._green), list(self._motion))
        self._estimate = est
        if est.get("bpm"):
            entry = {"time": round(now, 1), "bpm": est["bpm"],
                     "confidence": est["confidence"],
                     "source": self._source}
            if (not self._history
                    or now - self._history[-1]["time"] >= 2.0):
                self._history.append(entry)
                self._history = self._history[-MAX_HISTORY:]
                self._log.append(
                    f"{time.strftime('%H:%M:%S', time.localtime(now))} "
                    f"BPM {est['bpm']} confidence {est['confidence']} "
                    f"({self._source})")
                self._log = self._log[-100:]

    def reset(self) -> dict:
        with self._lock:
            self._times.clear()
            self._green.clear()
            self._motion.clear()
            self._prev_rgb = None
            self._estimate = {"bpm": None, "confidence": 0.0}
            self._history.clear()
            self._log.append("session reset")
            return self._state_locked()

    # -- state ----------------------------------------------------------
    def state(self) -> dict:
        with self._lock:
            return self._state_locked()

    def _state_locked(self) -> dict:
        est = {k: v for k, v in self._estimate.items() if k != "filtered"}
        return {
            "source": self._source,
            "frames_seen": self._frames_seen,
            "roi": self._last_roi,
            "estimate": est,
            "signal": self._estimate.get("filtered", []),
            "raw_green": [round(v, 2) for v in list(self._green)[-300:]],
            "history": self._history[-30:],
            "log": self._log[-20:],
            "disclaimer": "Estimate only - not a medical device. "
                          "Lighting and motion affect accuracy.",
        }
