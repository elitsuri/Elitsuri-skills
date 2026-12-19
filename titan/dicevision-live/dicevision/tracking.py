"""Die tracking: position, velocity, spin estimate, motion energy, state.

The tracker consumes grayscale frames and maintains a smoothed estimate of
the die's centroid velocity. Spin (angular velocity) cannot be measured
directly from a centroid, so it is estimated two ways and fused:

1. Rolling coupling: a rolling die's spin is roughly v / r (velocity over
   die radius). This is the dominant term while the die translates.
2. Face-change events: when the readable face changes between frames, the
   die has tumbled at least ~90 degrees in that interval, giving a lower
   bound on spin. This term matters when the die spins in place (shaker box).

Both are approximations and are documented as such; the predictor treats
spin as a noisy quantity and reports calibrated confidence, never certainty.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .frames import Frame, MotionRegion, bright_region, motion_region
from .pips import count_pips

# Face cycle for a die tumbling forward around one horizontal axis.
# Opposite faces sum to 7: 1 opposite 6, 2 opposite 5, 3 opposite 4.
TUMBLE_CYCLE = (1, 2, 6, 5)


@dataclass
class TrackState:
    timestamp: float
    moving: bool
    region: MotionRegion | None
    centroid: tuple[float, float] | None
    velocity: tuple[float, float]          # px / second
    speed: float                            # px / second
    spin_rad_s: float                       # estimated angular velocity
    energy: float                           # normalized 0..~1 motion energy
    face: int | None                        # last readable upward face
    face_age_s: float                       # seconds since face was read
    still_frames: int
    face_agree_frames: int = 0              # consecutive agreeing face reads
    region_sane: bool = False               # bbox plausible as a die


@dataclass
class DieTracker:
    die_radius_px: float = 14.0
    still_speed_px_s: float = 6.0
    _prev_frame: Frame | None = None
    _prev_centroid: tuple[float, float] | None = None
    _velocity: tuple[float, float] = (0.0, 0.0)
    _spin: float = 0.0
    _face: int | None = None
    _face_time: float = 0.0
    _still_frames: int = 0
    _peak_speed: float = 1.0
    _face_reads: list[int] = field(default_factory=list)
    _face_agree: int = 0
    _last_face_change: float = -10.0
    history: list[TrackState] = field(default_factory=list)

    def reset(self) -> None:
        self.__init__(die_radius_px=self.die_radius_px,
                      still_speed_px_s=self.still_speed_px_s)

    def update(self, frame: Frame) -> TrackState:
        t = frame.timestamp
        region = None
        centroid = None
        moving = False
        if self._prev_frame is not None:
            region = motion_region(self._prev_frame, frame)
        dt = 0.0
        if self._prev_frame is not None:
            dt = max(1e-3, t - self._prev_frame.timestamp)

        if region is not None:
            centroid = (region.centroid_x, region.centroid_y)
            moving = True
            if self._prev_centroid is not None and dt > 0:
                vx = (centroid[0] - self._prev_centroid[0]) / dt
                vy = (centroid[1] - self._prev_centroid[1]) / dt
                # Exponential smoothing: centroid of a diff blob is noisy.
                a = 0.45
                self._velocity = (
                    a * vx + (1 - a) * self._velocity[0],
                    a * vy + (1 - a) * self._velocity[1],
                )
            self._prev_centroid = centroid
        else:
            # No motion: decay velocity, try to locate the resting die.
            self._velocity = (self._velocity[0] * 0.6, self._velocity[1] * 0.6)
            region = bright_region(frame)
            if region is not None:
                centroid = (region.centroid_x, region.centroid_y)
                self._prev_centroid = centroid

        speed = math.hypot(*self._velocity)
        self._peak_speed = max(self._peak_speed, speed, 1.0)
        region_sane = bool(region is not None
                           and region.width * region.height
                           <= 0.6 * frame.width * frame.height)
        if region_sane and region is not None:
            self.die_radius_px = max(6.0, (region.width + region.height) / 4.0)
        if (speed < self.still_speed_px_s
                and t - self._last_face_change > 0.4):
            self._still_frames += 1
        else:
            self._still_frames = 0

        # --- face reading (only trustworthy when slow / not blurred) ---
        face_read = None
        if region is not None and region_sane and speed < 140.0:
            face_read = count_pips(frame, region)
        spin_from_face = 0.0
        if face_read is not None:
            # Median vote over recent reads: one misread must not flip the
            # face or manufacture a spin spike.
            self._face_reads = (self._face_reads + [face_read])[-3:]
            voted = sorted(self._face_reads)[len(self._face_reads) // 2]
            if self._face is not None and voted != self._face:
                self._last_face_change = t
                self._still_frames = 0
                if t - self._face_time >= 0.1:
                    spin_from_face = min(20.0, (math.pi / 2.0)
                                         / (t - self._face_time))
                self._face_agree = 1
            elif voted == self._face:
                self._face_agree += 1
            else:
                self._face_agree = 1
            self._face = voted
            self._face_time = t

        # --- spin estimate: rolling coupling fused with face events ---
        spin_roll = speed / max(4.0, self.die_radius_px)
        spin_target = max(spin_roll, min(spin_from_face, 40.0))
        if speed < self.still_speed_px_s and spin_from_face == 0.0:
            spin_target = 0.0
        self._spin = 0.5 * spin_target + 0.5 * self._spin
        if self._still_frames >= 3:
            self._spin *= 0.5

        energy = min(1.0, (speed / self._peak_speed) ** 2
                     + min(1.0, self._spin / 25.0) * 0.5)
        state = TrackState(
            timestamp=t, moving=moving and speed >= self.still_speed_px_s,
            region=region, centroid=centroid, velocity=self._velocity,
            speed=speed, spin_rad_s=self._spin, energy=energy,
            face=self._face, face_age_s=(t - self._face_time) if self._face else 999.0,
            still_frames=self._still_frames,
            face_agree_frames=self._face_agree,
            region_sane=region_sane,
        )
        self.history.append(state)
        if len(self.history) > 900:
            self.history = self.history[-900:]
        self._prev_frame = frame
        return state

    @property
    def settled(self) -> bool:
        return bool(self.history) and self.history[-1].still_frames >= 5
