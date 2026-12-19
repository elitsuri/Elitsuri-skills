# DiceVision Live — Technical Specification

## 1. System overview

Two browser clients and one local server:

- **Phone client** (`GET /phone`): getUserMedia (rear camera preferred),
  canvas downscale to 160x120, grayscale conversion, `POST /frame?w=160&h=120`
  with a raw byte body at ~20 fps. Shows connection status and frame count.
- **Dashboard** (`GET /`): polls `GET /state` (JSON) and `GET /frame.raw`
  (latest grayscale frame) every ~120 ms; draws feed + bounding box +
  centroid overlay, prediction distribution bars, confidence, roll log,
  and accuracy vs the 1/6 chance baseline. Buttons: run simulation, reset.
- **Server** (Python stdlib `ThreadingHTTPServer`): frame ingest, engine,
  simulation feeder thread, optional TLS with a locally generated
  self-signed certificate (`--tls`, openssl). Default port 8765,
  binds 0.0.0.0 for LAN reachability.

## 2. HTTP API

| Method | Path | Description |
|---|---|---|
| GET | `/` | Dashboard page |
| GET | `/phone` | Phone camera page |
| GET | `/state` | Engine state JSON (tracking, prediction, rolls, accuracy) |
| GET | `/frame.raw` | Latest grayscale frame bytes |
| GET | `/health` | `{"ok": true}` |
| POST | `/frame?w=&h=` | Ingest one raw grayscale frame; returns prediction |
| POST | `/simulate` | Start a simulated roll (optional JSON `{"seed": n}`) |
| POST | `/reset` | Reset tracker and frame state (roll log is kept in engine; reset clears tracking) |

Frame payloads are capped; dimensions must be 8-320 x 8-240; malformed
input returns 400 and never wedges ingest (frame-size changes reset
tracking). Every endpoint requires the per-run token printed at startup
(`?token=...` or `X-DiceVision-Token` header); Host must be a private
LAN address or localhost and cross-site POSTs are rejected.

## 3. Vision pipeline

- **Motion region**: absolute frame differencing, threshold 28 gray
  levels, minimum 12 changed pixels. Output: bounding box, centroid,
  changed-pixel count.
- **Resting localization**: bright-blob threshold (light die on darker
  surface) when no motion is detected.
- **Velocity**: centroid displacement / dt, exponentially smoothed
  (alpha 0.45) because diff-blob centroids are noisy.
- **Face reading**: pip counting inside the die box (inset 1/12),
  midpoint threshold, minority class = pips (handles dark die with light
  pips by inversion), 4-connected components, border-touching and
  off-median blobs rejected. Only attempted below 140 px/s to limit
  motion-blur miscounts.
- **Settle detection**: speed below 6 px/s for at least 5 consecutive
  frames; the roll is then logged with final face vs the last
  pre-settle prediction.

## 4. Physics and prediction

- Spin estimate: `max(v / r, face-change lower bound)`, smoothed;
  face-change events imply at least a quarter turn since the previous
  readable face. Documented as an approximation.
- Angular deceleration alpha: fitted from spin samples in the last
  ~45 frames, clamped to [1.5, 40] rad/s^2, prior 6 rad/s^2.
- Remaining rotation: `theta = omega^2 / (2*alpha)`; remaining
  quarter-turns `k = theta / (pi/2)`.
- Distribution: Gaussian over k with
  `sigma = 0.35 + 0.95*sqrt(k)` (0.05 when settled), folded onto the
  tumble cycle (1, 2, 6, 5) starting from the current face; mixed with
  a uniform prior with weight `1 - face_trust/(1 + 0.85k)`, where
  face_trust decays with face age and speed (blur).
- Output: full distribution over faces 1-6, best face, confidence,
  remaining quarter-turns, and a human-readable basis string.

Calibration target: stated confidence should track measured accuracy
across the roll. See REPORT.md for measured numbers.

## 5. Simulation

`simulate_roll(seed)` renders 160x120 grayscale frames at 20 fps: die
translates with friction (55-95 px/s^2), bounces off walls (restitution
0.72), tumbles with rolling-coupled spin plus decaying shaker spin
(4.5-8.5 rad/s^2), motion blur proportional to speed/spin, per-pixel
noise +-7. Ground-truth final face is returned for scoring. Deterministic
per seed.

## 6. Privacy and security

- Local network only; no external requests, accounts, or telemetry.
- Frames live in memory; only the latest frame is retained; roll log
  holds faces/confidence only.
- LAN binding is intentional (phone access) and documented; payload cap
  and size validation on ingest; TLS available for camera secure-context
  requirements.

## 7. Non-goals

- Multiple dice, opaque-shaker interior tracking, cloud processing,
  native mobile apps, gambling advice. This is a measurement and
  visualization product; it does not claim to beat chance early in a roll.
