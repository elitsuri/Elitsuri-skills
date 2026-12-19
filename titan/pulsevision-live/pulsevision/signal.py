"""rPPG signal processing: estimate heart rate from a green-channel trace.

Remote photoplethysmography (rPPG): each heartbeat pushes blood into the
skin, which absorbs slightly more green light, so the mean green value of
a forehead/cheek region oscillates at the pulse frequency. The change is
tiny (a fraction of one intensity level), so the pipeline is:

1. Resample irregular camera timestamps onto a uniform grid.
2. Replace motion-corrupted samples by interpolation.
3. Detrend (subtract a slow moving average) and lightly smooth.
4. Goertzel power scan over 42-180 BPM + autocorrelation cross-check.
5. Confidence from spectral SNR, method agreement, coverage and motion.

Honesty: this is an estimate, not a medical device. Lighting, motion,
skin tone, camera compression and frame rate all affect accuracy.
"""
from __future__ import annotations

import math
import statistics

MIN_BPM = 42.0
MAX_BPM = 180.0
RESAMPLE_HZ = 20.0


def resample(times: list[float], values: list[float],
             hz: float = RESAMPLE_HZ) -> tuple[list[float], list[float]]:
    """Linear-interpolate irregular samples onto a uniform grid."""
    if len(times) < 2:
        return [], []
    start, end = times[0], times[-1]
    n = int((end - start) * hz) + 1
    if n < 2:
        return [], []
    grid_t, grid_v = [], []
    j = 0
    for i in range(n):
        t = start + i / hz
        while j < len(times) - 2 and times[j + 1] < t:
            j += 1
        t0, t1 = times[j], times[j + 1]
        v0, v1 = values[j], values[j + 1]
        frac = 0.0 if t1 <= t0 else min(1.0, max(0.0, (t - t0) / (t1 - t0)))
        grid_t.append(t)
        grid_v.append(v0 + frac * (v1 - v0))
    return grid_t, grid_v


def _moving_average(values: list[float], window: int) -> list[float]:
    if window <= 1:
        return list(values)
    half = window // 2
    prefix = [0.0]
    for v in values:
        prefix.append(prefix[-1] + v)
    out = []
    for i in range(len(values)):
        lo = max(0, i - half)
        hi = min(len(values), i + half + 1)
        out.append((prefix[hi] - prefix[lo]) / (hi - lo))
    return out


def bandpass(values: list[float], hz: float = RESAMPLE_HZ) -> list[float]:
    """Remove slow drift (lighting changes) and high-frequency noise."""
    slow = _moving_average(values, max(3, int(hz * 1.6) | 1))
    detrended = [v - s for v, s in zip(values, slow)]
    return _moving_average(detrended, max(1, int(hz * 0.12) | 1))


def goertzel_power(values: list[float], hz: float, freq: float) -> float:
    """Spectral power at one frequency (Goertzel algorithm)."""
    n = len(values)
    if n == 0:
        return 0.0
    omega = 2.0 * math.pi * freq / hz
    coeff = 2.0 * math.cos(omega)
    s_prev = s_prev2 = 0.0
    for i, v in enumerate(values):
        # Hann window reduces spectral leakage from the window edges.
        w = 0.5 - 0.5 * math.cos(2.0 * math.pi * i / max(1, n - 1))
        s = v * w + coeff * s_prev - s_prev2
        s_prev2, s_prev = s_prev, s
    return s_prev2 * s_prev2 + s_prev * s_prev - coeff * s_prev * s_prev2


def spectral_peak(values: list[float], hz: float) -> tuple[float, float, float]:
    """Return (bpm, snr, peak_share) for the strongest pulse frequency.

    peak_share is the fraction of in-band power concentrated near the
    peak: a real pulse concentrates power, filtered noise spreads it.
    """
    step_hz = 0.004  # ~0.24 BPM resolution
    freqs, powers = [], []
    f = MIN_BPM / 60.0
    while f <= MAX_BPM / 60.0:
        freqs.append(f)
        powers.append(goertzel_power(values, hz, f))
        f += step_hz
    peak_i = max(range(len(powers)), key=lambda i: powers[i])
    # Parabolic interpolation around the peak for sub-step accuracy.
    bpm = freqs[peak_i] * 60.0
    if 0 < peak_i < len(powers) - 1:
        a, b, c = powers[peak_i - 1], powers[peak_i], powers[peak_i + 1]
        denom = a - 2.0 * b + c
        if denom != 0:
            offset = 0.5 * (a - c) / denom
            if -1.0 <= offset <= 1.0:
                bpm = (freqs[peak_i] + offset * step_hz) * 60.0
    median_power = statistics.median(powers) or 1e-12
    snr = powers[peak_i] / median_power
    total = sum(powers) or 1e-12
    near = sum(p for f, p in zip(freqs, powers)
               if abs(f - freqs[peak_i]) <= 0.06)
    return bpm, snr, near / total


def autocorrelation_bpm(values: list[float], hz: float) -> tuple[float, float]:
    """Return (bpm, normalized peak) from autocorrelation in the band."""
    n = len(values)
    mean = sum(values) / n if n else 0.0
    centered = [v - mean for v in values]
    energy = sum(v * v for v in centered)
    if energy <= 0:
        return 0.0, 0.0
    min_lag = max(1, int(hz * 60.0 / MAX_BPM))
    max_lag = min(n - 1, int(hz * 60.0 / MIN_BPM))
    best_lag, best_corr = 0, -1.0
    for lag in range(min_lag, max_lag + 1):
        corr = sum(centered[i] * centered[i + lag]
                   for i in range(n - lag)) / energy
        if corr > best_corr:
            best_lag, best_corr = lag, corr
    if best_lag == 0:
        return 0.0, 0.0
    return 60.0 * hz / best_lag, best_corr


def estimate_bpm(times: list[float], green: list[float],
                 motion: list[float] | None = None,
                 motion_threshold: float = 6.0) -> dict:
    """Estimate BPM from timestamped mean-green samples.

    Returns bpm (None when not enough clean data), confidence 0..1,
    the two method estimates, SNR, motion fraction and coverage.
    """
    result = {"bpm": None, "confidence": 0.0, "spectral_bpm": None,
              "autocorr_bpm": None, "snr": 0.0, "motion_fraction": 0.0,
              "coverage_seconds": 0.0, "samples": len(times)}
    if len(times) < 40 or times[-1] - times[0] < 8.0:
        return result
    result["coverage_seconds"] = round(times[-1] - times[0], 1)

    # Motion filtering: corrupted samples are replaced by interpolation
    # between the nearest clean neighbours.
    cleaned = list(green)
    motion_fraction = 0.0
    if motion:
        bad = [m > motion_threshold for m in motion]
        motion_fraction = sum(bad) / len(bad) if bad else 0.0
        result["motion_fraction"] = round(motion_fraction, 3)
        if motion_fraction > 0.6:
            return result  # too much movement to say anything honest
        clean_idx = [i for i, b in enumerate(bad) if not b]
        if len(clean_idx) >= 2:
            for i, b in enumerate(bad):
                if not b:
                    continue
                prev = max([c for c in clean_idx if c < i], default=None)
                nxt = min([c for c in clean_idx if c > i], default=None)
                if prev is not None and nxt is not None:
                    frac = (times[i] - times[prev]) / max(
                        1e-9, times[nxt] - times[prev])
                    cleaned[i] = green[prev] + frac * (green[nxt] - green[prev])
                elif prev is not None:
                    cleaned[i] = green[prev]
                elif nxt is not None:
                    cleaned[i] = green[nxt]

    _, grid = resample(times, cleaned)
    if len(grid) < int(8 * RESAMPLE_HZ):
        return result
    filtered = bandpass(grid)
    spec_bpm, snr, peak_share = spectral_peak(filtered, RESAMPLE_HZ)
    auto_bpm, auto_corr = autocorrelation_bpm(filtered, RESAMPLE_HZ)
    result["spectral_bpm"] = round(spec_bpm, 1)
    result["autocorr_bpm"] = round(auto_bpm, 1) if auto_bpm else None
    result["snr"] = round(snr, 1)
    result["peak_share"] = round(peak_share, 3)

    agreement = 0.0
    if auto_bpm:
        diff = abs(spec_bpm - auto_bpm)
        # Autocorrelation can lock onto a harmonic; accept 2x / 0.5x too.
        diff = min(diff, abs(spec_bpm - 2 * auto_bpm),
                   abs(2 * spec_bpm - auto_bpm))
        agreement = max(0.0, 1.0 - diff / 12.0)
    snr_score = min(1.0, math.log10(max(1.0, snr)) / 2.0)  # SNR 100 -> 1
    coverage_score = min(1.0, result["coverage_seconds"] / 15.0)
    confidence = (0.45 * snr_score + 0.30 * agreement
                  + 0.15 * max(0.0, auto_corr) + 0.10 * coverage_score)
    # A real pulse concentrates spectral power; spread power = noise,
    # no matter how tall the tallest random peak looks.
    confidence *= min(1.0, peak_share / 0.35)
    confidence *= (1.0 - 0.7 * motion_fraction)
    result["confidence"] = round(max(0.0, min(1.0, confidence)), 3)
    result["bpm"] = round(spec_bpm, 1)
    result["filtered"] = [round(v, 3) for v in filtered]
    return result
