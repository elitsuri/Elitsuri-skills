"""Synthetic pulse signals and face frames with known ground truth.

Simulation mode lets anyone verify the estimator without a camera: the
generator produces a green-channel trace (and optionally full RGB face
frames) at an exact BPM, with realistic noise, slow lighting drift and
optional motion spikes. If the estimator cannot recover the known BPM
here, it must not be trusted on a real face either.
"""
from __future__ import annotations

import math
import random


def pulse_waveform(phase: float) -> float:
    """One heartbeat shape: sharp systolic rise + smaller dicrotic bump."""
    return (math.sin(2 * math.pi * phase)
            + 0.35 * math.sin(4 * math.pi * phase + 0.6)
            + 0.12 * math.sin(6 * math.pi * phase + 1.1))


def simulate_signal(bpm: float = 72.0, seconds: float = 20.0,
                    fps: float = 15.0, seed: int = 42,
                    noise: float = 0.35, drift: float = 1.5,
                    motion_spikes: int = 0) -> dict:
    """Timestamped mean-green samples at a known BPM."""
    rng = random.Random(seed)
    base_green = 148.0
    amplitude = 1.1  # green counts; real rPPG is often even smaller
    times, green, motion = [], [], []
    n = int(seconds * fps)
    spike_at = set(rng.sample(range(n), min(motion_spikes, n))) \
        if motion_spikes else set()
    t = 0.0
    for i in range(n):
        # Slightly irregular frame timing, like a real phone camera.
        t += (1.0 / fps) * rng.uniform(0.85, 1.15)
        phase = (t * bpm / 60.0) % 1.0
        value = (base_green
                 + amplitude * pulse_waveform(phase)
                 + drift * math.sin(2 * math.pi * t / 23.0)
                 + rng.gauss(0, noise))
        m = rng.uniform(0.2, 1.2)
        if i in spike_at:
            value += rng.uniform(6, 14) * rng.choice([-1, 1])
            m = rng.uniform(9, 18)
        times.append(round(t, 4))
        green.append(round(value, 3))
        motion.append(round(m, 2))
    return {"bpm": bpm, "times": times, "green": green, "motion": motion}


def simulate_frames(bpm: float = 72.0, seconds: float = 20.0,
                    fps: float = 12.0, width: int = 96, height: int = 72,
                    seed: int = 42) -> list[dict]:
    """RGB frames of a synthetic face whose skin green pulses at `bpm`."""
    rng = random.Random(seed)
    frames = []
    cx, cy = width / 2, height / 2
    rx, ry = width * 0.30, height * 0.40
    n = int(seconds * fps)
    t = 0.0
    for _ in range(n):
        t += (1.0 / fps) * rng.uniform(0.9, 1.1)
        phase = (t * bpm / 60.0) % 1.0
        pulse = pulse_waveform(phase)
        drift = 1.2 * math.sin(2 * math.pi * t / 23.0)
        rgb = bytearray(width * height * 3)
        for y in range(height):
            for x in range(width):
                i = (y * width + x) * 3
                inside = ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 <= 1.0
                if inside:
                    shade = 1.0 - 0.15 * abs(x - cx) / rx
                    r = 205 * shade
                    g = (152 + 1.6 * pulse + drift) * shade
                    b = 122 * shade
                else:
                    r, g, b = 38, 44, 58  # dark blue-grey background
                noise = rng.gauss(0, 1.6)
                rgb[i] = max(0, min(255, int(r + noise)))
                rgb[i + 1] = max(0, min(255, int(g + noise)))
                rgb[i + 2] = max(0, min(255, int(b + noise)))
        frames.append({"width": width, "height": height,
                       "rgb": bytes(rgb), "timestamp": round(t, 4)})
    return frames
