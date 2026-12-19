"""Synthetic dice-roll generator: renders grayscale frames of a tumbling die.

This is the test harness for the whole pipeline and the dashboard's demo
mode. Physics: the die translates with friction, bounces off walls, and
tumbles forward; its upward face advances one step along TUMBLE_CYCLE per
quarter turn. Spin is coupled to translation (rolling) plus an initial
shaker-style spin that decays. The final face is known ground truth, which
lets us measure real prediction accuracy instead of asserting it.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass

from .frames import Frame
from .tracking import TUMBLE_CYCLE

WIDTH, HEIGHT = 160, 120
BACKGROUND = 42
DIE_BODY = 225
PIP = 25

# Pip layouts in die-local coordinates, -1..1 grid.
PIP_LAYOUTS = {
    1: [(0, 0)],
    2: [(-0.55, -0.55), (0.55, 0.55)],
    3: [(-0.55, -0.55), (0, 0), (0.55, 0.55)],
    4: [(-0.55, -0.55), (0.55, -0.55), (-0.55, 0.55), (0.55, 0.55)],
    5: [(-0.55, -0.55), (0.55, -0.55), (0, 0), (-0.55, 0.55), (0.55, 0.55)],
    6: [(-0.55, -0.6), (0.55, -0.6), (-0.55, 0), (0.55, 0),
        (-0.55, 0.6), (0.55, 0.6)],
}


@dataclass
class RollResult:
    frames: list[Frame]
    final_face: int
    initial_face: int
    duration_s: float


def render_frame(cx: float, cy: float, half: float, angle: float,
                 face: int, timestamp: float, noise: random.Random | None = None,
                 blur: float = 0.0) -> Frame:
    """Render one frame: rotated bright square die with dark pips."""
    pixels = bytearray([BACKGROUND]) * (WIDTH * HEIGHT)
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    reach = int(half * 1.5) + 2
    pip_centers = []
    for px, py in PIP_LAYOUTS[face]:
        lx, ly = px * half, py * half
        pip_centers.append((cx + lx * cos_a - ly * sin_a,
                            cy + lx * sin_a + ly * cos_a))
    pip_r = max(1.6, half * 0.20)
    for y in range(max(0, int(cy) - reach), min(HEIGHT, int(cy) + reach + 1)):
        for x in range(max(0, int(cx) - reach), min(WIDTH, int(cx) + reach + 1)):
            dx, dy = x - cx, y - cy
            lx = dx * cos_a + dy * sin_a
            ly = -dx * sin_a + dy * cos_a
            if abs(lx) <= half and abs(ly) <= half:
                value = DIE_BODY
                for pcx, pcy in pip_centers:
                    if (x - pcx) ** 2 + (y - pcy) ** 2 <= pip_r ** 2:
                        value = PIP
                        break
                if blur > 0:  # motion blur washes contrast toward background
                    value = int(value + (BACKGROUND - value) * min(0.75, blur))
                pixels[y * WIDTH + x] = value
    if noise is not None:
        for i in range(len(pixels)):
            n = noise.randint(-7, 7)
            pixels[i] = max(0, min(255, pixels[i] + n))
    return Frame(WIDTH, HEIGHT, bytes(pixels), timestamp)


def simulate_roll(seed: int = 0, fps: float = 20.0,
                  max_seconds: float = 6.0) -> RollResult:
    """Simulate one full roll until the die settles. Deterministic per seed."""
    rng = random.Random(seed)
    half = 13.0
    x, y = rng.uniform(35, 60), rng.uniform(35, 85)
    vx, vy = rng.uniform(90, 170), rng.uniform(-70, 70)
    angle = rng.uniform(0, math.pi / 2)
    # Extra shaker spin on top of rolling coupling, decaying with friction.
    extra_spin = rng.uniform(4.0, 11.0)
    friction = rng.uniform(55.0, 95.0)       # px/s^2 linear deceleration
    spin_friction = rng.uniform(4.5, 8.5)    # rad/s^2
    # Random tumble axis: finals cover all six faces, like a real die.
    axis_cycles = [(1, 2, 6, 5), (3, 2, 4, 5), (1, 3, 6, 4)]
    cycle = axis_cycles[rng.randrange(len(axis_cycles))]
    start_index = rng.randrange(4)
    total_angle = angle
    frames: list[Frame] = []
    dt = 1.0 / fps
    t = 0.0
    settled_for = 0.0
    while t < max_seconds:
        speed = math.hypot(vx, vy)
        spin = speed / half + extra_spin
        face = cycle[(start_index + int(total_angle // (math.pi / 2))) % 4]
        blur = min(0.7, speed / 320.0 + extra_spin / 30.0)
        frames.append(render_frame(x, y, half, angle, face, t,
                                   noise=rng, blur=blur))
        # Integrate.
        total_angle += spin * dt
        angle = (angle + spin * dt) % (2 * math.pi)
        x += vx * dt
        y += vy * dt
        if x < half + 2 or x > WIDTH - half - 2:
            vx = -vx * 0.72
            x = min(max(x, half + 2), WIDTH - half - 2)
        if y < half + 2 or y > HEIGHT - half - 2:
            vy = -vy * 0.72
            y = min(max(y, half + 2), HEIGHT - half - 2)
        if speed > 0:
            decel = min(speed, friction * dt)
            vx -= vx / speed * decel
            vy -= vy / speed * decel
        extra_spin = max(0.0, extra_spin - spin_friction * dt)
        t += dt
        if math.hypot(vx, vy) < 4.0 and extra_spin < 0.4:
            settled_for += dt
            if settled_for >= 0.6:
                # A few clean settled frames so the reader can lock on.
                for _ in range(6):
                    face = cycle[
                        (start_index + int(total_angle // (math.pi / 2))) % 4]
                    frames.append(render_frame(x, y, half, angle, face, t,
                                               noise=rng, blur=0.0))
                    t += dt
                break
        else:
            settled_for = 0.0
    final_face = cycle[(start_index + int(total_angle // (math.pi / 2))) % 4]
    return RollResult(frames=frames, final_face=final_face,
                      initial_face=cycle[start_index], duration_s=t)
