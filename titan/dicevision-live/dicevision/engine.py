"""DiceVision engine: frames in -> tracking + prediction + roll log out."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from .frames import Frame
from .predict import Prediction, predict
from .tracking import DieTracker


@dataclass
class RollRecord:
    started_at: float
    ended_at: float
    final_face: int | None
    predicted_face: int | None      # last prediction before settling
    confidence: float
    correct: bool | None


@dataclass
class Engine:
    tracker: DieTracker = field(default_factory=DieTracker)
    latest_frame: Frame | None = None
    prediction: Prediction | None = None
    rolls: list[RollRecord] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _roll_start: float | None = None
    _pre_settle_prediction: Prediction | None = None
    _prediction_history: list = field(default_factory=list)
    _logged_settle: bool = False
    frames_received: int = 0
    source: str = "idle"            # idle | phone | simulation

    def reset(self) -> None:
        with self._lock:
            self.tracker.reset()
            self.latest_frame = None
            self.prediction = None
            self._roll_start = None
            self._pre_settle_prediction = None
            self._logged_settle = False
            self.frames_received = 0
            self.source = "idle"

    def ingest(self, frame: Frame, source: str = "phone") -> dict:
        with self._lock:
            if (self.latest_frame is not None
                    and (frame.width, frame.height)
                    != (self.latest_frame.width, self.latest_frame.height)):
                # Frame size changed mid-stream: reset tracking instead of
                # wedging ingest on a size mismatch.
                self.tracker.reset()
                self._roll_start = None
                self._prediction_history = []
            self.source = source
            self.latest_frame = frame
            self.frames_received += 1
            state = self.tracker.update(frame)
            self.prediction = predict(self.tracker.history)

            if state.moving and self._roll_start is None:
                self._roll_start = frame.timestamp
                self._logged_settle = False
                self._pre_settle_prediction = None
            if state.moving:
                self._pre_settle_prediction = self.prediction
                self._prediction_history.append(
                    (frame.timestamp, self.prediction))
                self._prediction_history = self._prediction_history[-400:]
            if (self._roll_start is not None and not self._logged_settle
                    and self.tracker.settled):
                # Score the last prediction made at least 0.5s before
                # settling: a fixed, honest horizon.
                horizon = [p for ts, p in self._prediction_history
                           if ts <= frame.timestamp - 0.5]
                pred = (horizon[-1] if horizon
                        else self._pre_settle_prediction or self.prediction)
                # Final face only counts if freshly read from a sane region;
                # a removed die must not log its stale face.
                final = (state.face if (state.face_age_s < 1.0
                                        and state.region_sane) else None)
                self.rolls.append(RollRecord(
                    started_at=self._roll_start, ended_at=frame.timestamp,
                    final_face=final,
                    predicted_face=pred.best_face if pred else None,
                    confidence=pred.confidence if pred else 0.0,
                    correct=(None if final is None or pred is None
                             else pred.best_face == final),
                ))
                self._logged_settle = True
                self._roll_start = None
            return self._state_dict_locked()

    def state(self) -> dict:
        with self._lock:
            return self._state_dict_locked()

    def _state_dict_locked(self) -> dict:
        history = self.tracker.history
        s = history[-1] if history else None
        p = self.prediction
        scored = [r for r in self.rolls if r.correct is not None]
        return {
            "source": self.source,
            "frames_received": self.frames_received,
            "frame_size": ([self.latest_frame.width, self.latest_frame.height]
                           if self.latest_frame else None),
            "moving": bool(s and s.moving),
            "settled": self.tracker.settled,
            "centroid": list(s.centroid) if s and s.centroid else None,
            "bbox": ([s.region.x_min, s.region.y_min, s.region.x_max, s.region.y_max]
                     if s and s.region else None),
            "velocity_px_s": list(s.velocity) if s else [0.0, 0.0],
            "speed_px_s": round(s.speed, 1) if s else 0.0,
            "spin_rad_s": round(s.spin_rad_s, 2) if s else 0.0,
            "energy": round(s.energy, 3) if s else 0.0,
            "face_read": s.face if s else None,
            "prediction": None if p is None else {
                "best_face": p.best_face,
                "confidence": round(p.confidence, 3),
                "distribution": {str(k): round(v, 3)
                                 for k, v in sorted(p.distribution.items())},
                "remaining_quarter_turns": round(p.remaining_turns, 2),
                "basis": p.basis,
            },
            "rolls": [vars(r) for r in self.rolls[-20:]],
            "accuracy": {
                "rolls_scored": len(scored),
                "correct": sum(1 for r in scored if r.correct),
                "rate": (round(sum(1 for r in scored if r.correct) / len(scored), 3)
                         if scored else None),
                "chance_baseline": round(1 / 6, 3),
            },
            "server_time": time.time(),
        }
