# DiceVision Live — Kickoff Meeting

Date: 2026-12-19. Company: TITAN Software Labs.
Request (from Eli, via a Facebook demo video): build software like the
demo — a multimodal AI predicting the outcome of a dice roll inside a
shaker box from video — that connects to a phone over WiFi, uses the
phone camera to film, and does the prediction.

Attendees and roles:
- Product Lead — scope, honesty bar, acceptance criteria
- Chief Architect — system design, protocol, privacy boundaries
- Computer Vision Engineer — tracking and pip reading
- Physics/ML Engineer — spin, friction, probabilistic prediction
- Frontend Engineer — phone camera page and dashboard
- QA Engineer — simulation harness and test plan
- Security Reviewer — LAN exposure, TLS, data handling
- Independent Reviewer — final GO/NO-GO (separate pass after build)

## Decisions

1. **Honest prediction, not magic.** The demo implies certainty. Physics
   says: while the die is being shaken or flying, the outcome is close to
   chance; predictability emerges as motion decays and the face becomes
   readable. The product will show a probability distribution and
   confidence that visibly sharpens, plus measured accuracy against the
   1/6 chance baseline. No certainty claims anywhere in UI or docs.

2. **Phone as camera, computer as brain.** The phone browser captures
   video with getUserMedia, downscales to 160x120 grayscale on a canvas,
   and POSTs raw frames (~20 fps) to a local server. Small frames keep
   the whole CV pipeline in pure Python — zero dependencies, runs
   anywhere Python 3.10+ runs.

3. **HTTPS is mandatory for the phone camera.** Browsers block
   getUserMedia on plain-HTTP LAN addresses. The server supports `--tls`
   with a locally generated self-signed certificate; the README explains
   the one-time warning acceptance instead of hiding it.

4. **Simulation first.** A synthetic roll generator with known ground
   truth (translation, bounce, friction, tumble cycle, motion blur,
   sensor noise) makes the full pipeline testable without a phone and
   turns accuracy into a measured number.

5. **CV pipeline.** Frame differencing for the moving die region and
   centroid velocity; bright-blob localization when settled;
   connected-component pip counting (minority-class threshold, border
   rejection, median-size filtering) for the upward face.

6. **Prediction model.** Spin estimated from rolling coupling (v/r)
   fused with face-change events; angular deceleration fitted from spin
   history; remaining rotation theta = omega^2/(2*alpha); Gaussian over
   remaining quarter-turns folded onto the 4-face tumble cycle, mixed
   with a uniform prior weighted by face-reading staleness and blur.
   Calibration is tuned against simulation and reported in REPORT.md.

7. **Privacy.** Local network only. Frames processed in memory, latest
   frame only, nothing persisted, no external calls. LAN exposure is
   documented plainly.

8. **Quality gate.** Full unittest suite (unit + simulation end-to-end +
   HTTP), independent review pass with fixes, then push to Eli's GitHub
   under titan/dicevision-live/ under his permanent push approval.
   All documentation in English (standing rule).
