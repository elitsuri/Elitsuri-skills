# PulseVision Live

Estimate your heart rate from your face with a camera. Your phone (or
webcam) films your face, streams small frames to a local server on your
computer, and the dashboard extracts the tiny green-channel oscillation
caused by blood flow (remote photoplethysmography, rPPG), filters motion,
and estimates BPM with a spectral scan cross-checked by autocorrelation.

**Honesty first: this is an estimate, not a medical device.** Lighting,
motion, skin tone, camera quality and frame rate all affect accuracy.
Sit still, face good light, and wait about 15 seconds for a stable
reading. The dashboard shows a confidence meter so you can see how much
to trust each number.

## Quick start

No dependencies. Python 3.10+ standard library only.

```bash
cd pulsevision-live
python3 -m pulsevision --tls        # HTTPS, required for phone camera
```

The server prints two URLs:

```
Dashboard : https://192.168.1.20:8766/?token=<per-run-token>
Phone     : https://192.168.1.20:8766/phone?token=<per-run-token>
```

1. Open the **Dashboard** URL on your computer (Hebrew RTL interface).
2. Open the **Phone** URL on your phone (same WiFi network).
3. Accept the self-signed certificate warning once.
4. Tap **Start camera**, allow camera access, keep your face centred
   and still in good light. Watch the live signal graph, BPM and
   confidence settle over ~15 seconds.

Frames are processed in memory on your computer and never stored or
sent anywhere. The per-run token keeps the feed off the rest of the LAN.

## Simulation mode (no camera needed)

Click a BPM button on the dashboard, or headless:

```bash
python3 -m pulsevision --simulate 72
# true_bpm=72.0 estimated_bpm=72.2 confidence=0.941 snr=553.2

python3 -m pulsevision --simulate-frames 90
# true_bpm=90.0 estimated_bpm=90.0 confidence=0.933 region=forehead
```

The simulator generates a synthetic pulse signal (and synthetic face
frames) at an exact known BPM with noise, lighting drift and optional
motion spikes, so the estimator can be verified against ground truth.

## How it works

1. **Face/ROI** — a skin-tone heuristic finds the face bounding box;
   the forehead band (cheeks as fallback) is the measurement region.
2. **Signal** — mean green value of the region per frame (~12 fps).
3. **Motion filter** — frames with large inter-frame change are
   replaced by interpolation; too much motion lowers confidence.
4. **Estimation** — resample to 20 Hz, detrend + smooth, Goertzel
   spectral scan over 42-180 BPM, autocorrelation cross-check.
5. **Confidence** — spectral SNR, power concentration, method
   agreement, coverage and motion fraction combined into 0-100%.

## Tests

```bash
python3 -m unittest discover -s tests
```

19 tests: BPM recovery at 55-130 BPM against synthetic ground truth,
motion-spike filtering, noise rejection (low confidence on pure noise),
ROI detection, end-to-end simulated frames, and server auth/ingest.

## Limitations

- Estimate only; never use for medical decisions.
- Needs steady, even lighting; flickering light can fake a pulse.
- Movement, talking and smiling corrupt the signal.
- Accuracy varies with skin tone and camera auto-exposure behaviour.
