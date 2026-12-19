# PulseVision Live - Build Report

Built 2026-12-19 as a TITAN product, inspired by a face-pulse (rPPG)
demo reel: phone camera streams frames to a local Python-stdlib server,
which detects the forehead/cheek region, extracts the mean green
channel, filters motion, and estimates BPM over a 10-15 second window
(Goertzel spectral scan + autocorrelation cross-check), with a live
signal graph, confidence meter, history and log in a Hebrew RTL
dashboard. Simulation mode generates synthetic signals and face frames
at known BPM for verification without a camera.

## Verification
- 19/19 unit tests pass (`python3 -m unittest discover -s tests`).
- `--simulate 72` -> estimated 72.2 BPM, confidence 0.941.
- `--simulate 55` -> estimated 55.1 BPM, confidence 0.969.
- `--simulate-frames 90` -> estimated 90.0 BPM, forehead ROI,
  confidence 0.933.
- Estimator recovers 55/63/80/90/110/130 BPM within +-4 BPM, survives
  motion spikes and heavy noise, and reports low confidence on pure
  noise (spectral power-concentration gate added after a failing test).

## Honesty
Estimate only, not a medical device. Accuracy depends on lighting,
motion, skin tone and camera behaviour; the confidence meter and
disclaimer are shown in the UI at all times. Frames are processed in
memory locally and never stored or transmitted off the LAN.

## Packaging
Zip in ~/workspace/software-upload/pulsevision-live.zip with
install.bat / run.bat / build-exe.bat and English README, listed at
$19 in listings.md. No prebuilt EXE (Linux build machine); build-exe.bat
produces one on Windows with Python.
