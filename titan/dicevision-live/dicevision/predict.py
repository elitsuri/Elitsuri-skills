"""Probabilistic final-face prediction from tracked motion.

Model (documented honestly — this is estimation, not prophecy):

A tumbling die cycles its upward face every quarter turn. If we know the
current face, the current spin omega, and how fast spin decays (angular
deceleration alpha, fitted from recent spin history), the remaining
rotation is theta = omega^2 / (2*alpha). The predicted final face is the
current face advanced by round(theta / 90deg) steps along the tumble cycle.

Uncertainty in theta grows with spin and with fit error, so the output is a
probability distribution over faces: a Gaussian over remaining quarter-turns
folded onto the 4-face cycle, mixed with a uniform prior whose weight grows
when the face is stale or unknown. Confidence therefore starts near chance
while the die flies and sharpens as motion decays — exactly like the demo
that inspired this product, and exactly as physics allows. Anyone claiming
certainty mid-shake is selling something.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .tracking import TUMBLE_CYCLE, TrackState

FACES = (1, 2, 3, 4, 5, 6)


@dataclass(frozen=True)
class Prediction:
    distribution: dict[int, float]   # face -> probability, sums to 1
    best_face: int
    confidence: float                # probability of best_face
    remaining_turns: float           # estimated quarter-turns left
    basis: str                       # human-readable explanation


def _fit_deceleration(history: list[TrackState]) -> float:
    """Estimate angular deceleration (rad/s^2) from recent spin samples."""
    samples = [(s.timestamp, s.spin_rad_s) for s in history[-45:]
               if s.spin_rad_s > 0.3]
    if len(samples) < 4:
        return 6.0  # typical tabletop friction prior
    t0, w0 = samples[0]
    t1, w1 = samples[-1]
    if t1 - t0 < 0.15:
        return 6.0
    alpha = (w0 - w1) / (t1 - t0)
    return min(40.0, max(1.5, alpha))


def predict(history: list[TrackState]) -> Prediction:
    if not history:
        return Prediction({f: 1 / 6 for f in FACES}, 1, 1 / 6, 0.0,
                          "no frames yet — uniform prior")
    state = history[-1]
    omega = state.spin_rad_s
    alpha = _fit_deceleration(history)
    remaining_rad = (omega * omega) / (2.0 * alpha) if omega > 0 else 0.0
    remaining_turns = remaining_rad / (math.pi / 2.0)

    face = state.face
    # How much to trust the current face reading.
    face_trust = 0.0
    if face is not None:
        face_trust = math.exp(-state.face_age_s / 0.8)
        if state.speed > 160:
            face_trust *= 0.4  # motion blur makes pip counts unreliable

    dist = {f: 1.0 / 6.0 for f in FACES}
    settled_confident = False
    settled_confident = (state.still_frames >= 5
                         and state.face_agree_frames >= 3
                         and state.region_sane and face is not None)
    if face is not None and face_trust > 0.05:
        # Tumble cycles per axis; the two faces off the current axis can
        # still come up via a side tip, with probability growing in the
        # remaining rotation. A real die lands on every face.
        cycles = {1: (1, 2, 6, 5), 6: (6, 5, 1, 2), 2: (2, 6, 5, 1),
                  5: (5, 1, 2, 6), 3: (3, 2, 4, 5), 4: (4, 5, 3, 2)}
        cycle = cycles[face]
        side_faces = [f for f in FACES if f not in cycle]
        sigma = 0.35 + 0.95 * math.sqrt(max(0.0, remaining_turns))
        if settled_confident:
            sigma = 0.05
        cycle_dist = {f: 0.0 for f in FACES}
        for k in range(-24, 49):
            weight = math.exp(-0.5 * ((k - remaining_turns) / sigma) ** 2)
            cycle_dist[cycle[k % 4]] += weight
        total_w = sum(cycle_dist.values()) or 1.0
        for f in FACES:
            cycle_dist[f] /= total_w
        p_side = 0.02 if settled_confident else min(
            0.34, 0.06 + 0.28 * (1.0 - math.exp(-max(0.0, remaining_turns))))
        for f in FACES:
            cycle_dist[f] *= (1.0 - p_side)
        for f in side_faces:
            cycle_dist[f] += p_side / len(side_faces)
        if settled_confident:
            mix = 0.97
        elif len(history) < 5 or state.still_frames < 5:
            # Never near-certain before a verified settle: a single frame
            # or a momentary spin dip must not read as knowledge.
            mix = min(0.75, face_trust / (1.0 + 0.85 * max(0.0, remaining_turns)))
        else:
            mix = min(0.9, face_trust / (1.0 + 0.85 * max(0.0, remaining_turns)))
        dist = {f: mix * cycle_dist[f] + (1 - mix) / 6.0 for f in FACES}

    total = sum(dist.values())
    dist = {f: p / total for f, p in dist.items()}
    if not settled_confident and max(dist.values()) > 0.65:
        # Hard cap: before a verified settle, 65% is the most this model
        # is allowed to claim, whatever the point estimate says.
        excess = max(dist.values()) - 0.65
        scale = excess / max(1e-9, max(dist.values()) - 1.0 / 6.0)
        dist = {f: p + (1.0 / 6.0 - p) * scale for f, p in dist.items()}
    best = max(dist, key=dist.get)
    if settled_confident:
        basis = f"die settled; face read directly as {face}"
    elif face is None:
        basis = "no readable face yet; distribution is near chance"
    else:
        basis = (f"face {face}, spin {omega:.1f} rad/s, friction fit "
                 f"{alpha:.1f} rad/s^2 -> {remaining_turns:.2f} quarter-turns left")
    return Prediction(dist, best, dist[best], remaining_turns, basis)
