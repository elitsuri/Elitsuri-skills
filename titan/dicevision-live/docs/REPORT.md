# DiceVision Live — Release Report

Date: 2026-12-19. Company: TITAN Software Labs.
Product: phone-over-WiFi die tracking with probabilistic outcome prediction.

## What was built

- Local server (Python standard library only, zero dependencies) serving
  a phone camera page (`/phone`, getUserMedia, 160x120 grayscale frame
  streaming at ~20 fps) and a desktop dashboard (`/`) with live feed,
  tracking overlay, motion/physics readouts, live prediction distribution
  with confidence, roll log, and accuracy vs chance.
- Computer-vision pipeline: frame-differencing motion tracking, centroid
  velocity, bright-blob resting localization, connected-component pip
  counting for the upward face.
- Physics prediction: spin estimation (rolling coupling fused with
  face-change events), friction fit from spin decay, remaining-rotation
  model, Gaussian distribution over remaining quarter-turns folded onto
  the tumble cycle, uniform-prior mixing by face staleness/blur.
- Simulation mode with synthetic rolls and known ground truth, in the
  dashboard and headless (`python3 -m dicevision --simulate SEED`).
- Optional HTTPS (`--tls`, locally generated self-signed certificate),
  required because browsers block phone camera access on plain-HTTP LAN
  addresses. Documented in the README with exact phone steps.

## Measured prediction performance (simulation, 24 seeded rolls, all six final faces)

| Horizon | Accuracy | Mean stated confidence |
|---|---|---|
| 1.0s before roll end | 38% (9/24) | 25% |
| Logged prediction, 0.5s before settle detection | 54% (13/24) | capped at 65% |
| Settled, face read directly | face read correct in tests | up to 97% |
| Chance baseline | 16.7% | — |

Interpretation, stated plainly: early in the roll the model is better
than chance but far from certain, and its confidence is conservative.
As motion decays and the face is readable, it converges. This matches
the physics and is the honest version of the demo that inspired the
product. Real-camera performance will be lower than simulation under
poor light, clutter, or a small die in frame; the dashboard's accuracy
panel measures it live at the same 0.5s horizon.

Two calibration failures were caught and fixed during development and
independent review: (1) an early model claimed 97% mid-roll confidence
at near-chance accuracy — uncertainty was widened and pre-settle
confidence hard-capped at 65%; (2) the first model/simulator pair only
covered faces {1,2,5,6}, making validation circular — the simulator now
tumbles on random axes (all six finals) and the predictor carries
explicit side-tip probability for off-axis faces. The independent
review also drove: per-run token authentication with Host/Origin checks,
settle gating on face-read agreement and region sanity (spin-in-place
and bright-table probes), ingest validation and frame-size-change
recovery, SAN certificate for the LAN IP, and HTTP/1.1 keep-alive.

## Tests

22 unittest tests, all passing (`python3 -m unittest discover -s tests`):
frame differencing and resting localization; pip counting for all six
faces including rotated dice; prediction distribution validity and
confidence sharpening; simulation end-to-end (final face read correctly,
roll logging, late-prediction accuracy vs chance, seed determinism);
HTTP endpoints (dashboard, phone page, frame ingest, malformed frame
rejection, health). Server smoke test: health, simulation feed, and
state JSON verified live, including settle detection and final face read.

## Privacy

Local network only. No cloud, accounts, telemetry, or external calls.
Frames processed in memory; only the latest frame retained; roll log
stores faces and confidence only. LAN binding is intentional for phone
access and documented; frame payloads are size-capped and validated.

## Known limitations

- Best with a light die, dark pips, plain darker surface, good light,
  die large in frame. One die only.
- Spin is estimated, not directly measured; an opaque shaker's interior
  cannot be tracked until the die is visible.
- Phone camera requires HTTPS (secure context) — use `--tls` and accept
  the self-signed certificate warning once on the phone.
- Prediction is probabilistic and will sometimes be wrong, especially
  early. The product shows its confidence and keeps score.
