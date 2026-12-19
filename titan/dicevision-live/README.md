# DiceVision Live

A phone-over-WiFi dice outcome predictor. Your phone camera films the die
(or the shaker box), streams small grayscale frames to a local server on
your computer, and the dashboard tracks the die's motion, reads its face,
estimates spin and friction, and shows a live probability distribution
over the final face that sharpens as the die slows down.

Inspired by viral demos of multimodal AI "predicting" a dice roll from
video. The honest version: prediction is probabilistic physics estimation.
Mid-shake it is close to chance; as motion decays it becomes accurate.
The dashboard shows confidence and measured accuracy against the 1/6
chance baseline, so you can see exactly how good it is.

## Quick start

No dependencies. Python 3.10+ standard library only.

```bash
cd dicevision-live
python3 -m dicevision --tls        # HTTPS, required for phone camera
```

The server prints two URLs, for example:

```
Dashboard : https://192.168.1.20:8765/?token=<per-run-token>
Phone     : https://192.168.1.20:8765/phone?token=<per-run-token>
```

The token is generated fresh each run and required on every endpoint, so
the live camera feed and controls are not open to everyone on the WiFi
(or to websites you visit while it runs). Use the exact printed URLs.

1. Open the **Dashboard** URL on your computer.
2. Open the **Phone** URL on your phone (same WiFi network).
3. Accept the self-signed certificate warning once (the certificate is
   generated locally on your computer; nothing leaves your network).
4. Tap **Start camera and stream**, allow camera access, and point the
   phone at the die. Roll it. Watch the prediction converge.

### Why HTTPS?

Browsers only allow camera access (`getUserMedia`) in a secure context:
HTTPS or localhost. A plain `http://192.168.x.x` address will be blocked
by Chrome/Android. `--tls` serves HTTPS with a locally generated
self-signed certificate (via `openssl` if available). Without `--tls`
the dashboard and simulation still work over HTTP; only the phone camera
needs HTTPS.

## Simulation mode (no phone needed)

Click **Run simulation roll** on the dashboard, or headless:

```bash
python3 -m dicevision --simulate 3
# seed=3 frames=54 final_face=2 face_read=2 prediction=2 confidence=0.975
```

The simulator renders synthetic tumbling-die frames with known ground
truth (all six final faces), so prediction accuracy is measured, not
asserted. Measured on 24 seeded rolls (see `docs/REPORT.md`): 38%
accuracy one second before the roll ends, 54% for the logged prediction
made 0.5s before settling — versus 16.7% chance. Confidence is capped
at 65% until the die is verified settled.

## How it works

```
Phone browser (getUserMedia)
  -> downscale to 160x120 grayscale on canvas, POST /frame ~20 fps
Local server (Python stdlib, LAN only)
  -> frame differencing: die region, centroid, velocity
  -> pip counting: readable upward face when slow enough
  -> spin estimate: rolling coupling (v/r) fused with face-change events
  -> friction fit from spin decay -> remaining quarter-turns
  -> Gaussian over remaining turns folded onto the tumble cycle
     -> probability distribution over faces + confidence
Dashboard
  -> live feed with tracking overlay, prediction, roll log, accuracy
```

## Privacy

- Everything runs on your local network. No cloud, no accounts, no
  analytics. Frames are processed in memory; only the latest frame is
  kept, and nothing is written to disk.
- The server binds to your LAN so the phone can reach it. Anyone on the
  same WiFi who knows the address could open the dashboard; run it on a
  network you trust and stop it when done (Ctrl+C).

## Limitations (honest list)

- Works best with a light-colored die with dark pips on a darker, plain
  surface, decent light, and the die reasonably large in frame.
- Spin is estimated, not measured directly; a die spinning in place
  inside an opaque shaker cannot be tracked until it is visible. What
  the demo videos show is estimation as motion becomes visible and
  decays — this product does the same and labels its confidence.
- One die. Multiple dice, heavy occlusion, or a cluttered background
  will degrade tracking and pip counting.
- Prediction is probabilistic. It will sometimes be wrong, especially
  early in the roll. The accuracy panel keeps score honestly.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

22 tests: frame differencing, pip counting for all faces (including
rotated), prediction distribution/calibration behavior, simulation
end-to-end (final face read, roll logging, late-prediction accuracy vs
chance), and HTTP server endpoints.

## Layout

```
dicevision/
  frames.py    grayscale frames, motion/bright region extraction
  pips.py      connected-component pip counting
  tracking.py  velocity, spin estimate, motion energy, settle detection
  predict.py   friction-fit probabilistic final-face prediction
  simulate.py  synthetic roll generator with ground truth
  engine.py    frames -> tracking + prediction + roll log + accuracy
  server.py    LAN HTTP/HTTPS server, frame ingest, simulation endpoint
  web.py       phone camera page + dashboard page (embedded)
tests/         unittest suite
docs/          MEETING.md, SPEC.md, REPORT.md
```
