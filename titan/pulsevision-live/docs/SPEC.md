# PulseVision Live - Specification

## Goal
Estimate heart rate (BPM) from a camera face video using remote
photoplethysmography (rPPG), inspired by viral face-pulse demos, with
honest confidence reporting. Estimate only, not a medical device.

## Architecture
- Python 3.10+ standard library only, zero dependencies.
- Local server (LAN) with per-run token auth, Host/Origin guards.
- Phone/webcam page: getUserMedia, downscale to 96x72, POST raw RGB
  frames at ~12 fps. HTTPS (--tls, self-signed) required for camera.
- Dashboard: Hebrew RTL, live filtered-signal graph, BPM, confidence
  meter, measurement history, log, simulation controls.

## Pipeline
1. Skin-tone heuristic -> face bounding box -> forehead ROI
   (cheeks fallback) -> mean green per frame.
2. Motion metric (mean abs green diff); corrupted samples interpolated.
3. Resample to uniform 20 Hz; detrend (1.6 s moving average) + smooth.
4. Goertzel power scan 42-180 BPM with Hann window + parabolic peak
   interpolation; autocorrelation cross-check (harmonic-aware).
5. Confidence: SNR, spectral power concentration, method agreement,
   window coverage, motion fraction. Pure noise must score low.

## Simulation
Synthetic green trace and synthetic face frames at exact known BPM,
with pulse waveform (systolic + dicrotic), noise, lighting drift,
irregular frame timing and optional motion spikes.

## Acceptance
- Recovers 55-130 BPM within +-4 BPM on synthetic ground truth.
- 72 BPM simulation returns ~72 BPM with confidence > 0.5.
- Pure noise returns confidence < 0.55.
- All tests pass; docs English; UI Hebrew RTL.
