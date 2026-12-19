"""CLI: python3 -m pulsevision [--port 8766] [--tls] [--simulate BPM]"""
import argparse

from .engine import Engine
from .server import serve
from .simulate import simulate_frames, simulate_signal


def main() -> None:
    parser = argparse.ArgumentParser(prog="pulsevision",
                                     description="PulseVision Live server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--tls", action="store_true",
                        help="serve HTTPS with a local self-signed "
                             "certificate (required for phone camera)")
    parser.add_argument("--simulate", type=float, metavar="BPM",
                        help="run a synthetic signal at this BPM headlessly "
                             "and print the estimate")
    parser.add_argument("--simulate-frames", type=float, metavar="BPM",
                        help="run synthetic face frames at this BPM "
                             "headlessly and print the estimate")
    args = parser.parse_args()
    if args.simulate is not None:
        sim = simulate_signal(bpm=args.simulate)
        engine = Engine()
        state = {}
        base = 1_000_000.0
        for t, g, m in zip(sim["times"], sim["green"], sim["motion"]):
            state = engine.ingest_sample(g, m, timestamp=base + t)
        est = state["estimate"]
        print(f"true_bpm={args.simulate} estimated_bpm={est.get('bpm')} "
              f"confidence={est.get('confidence')} snr={est.get('snr')}")
        return
    if args.simulate_frames is not None:
        frames = simulate_frames(bpm=args.simulate_frames)
        engine = Engine()
        state = {}
        base = 1_000_000.0
        for frame in frames:
            state = engine.ingest_frame(
                frame["width"], frame["height"], frame["rgb"],
                timestamp=base + frame["timestamp"], source="simulation")
        est = state["estimate"]
        print(f"true_bpm={args.simulate_frames} "
              f"estimated_bpm={est.get('bpm')} "
              f"confidence={est.get('confidence')} "
              f"region={state['roi'].get('region')}")
        return
    serve(host=args.host, port=args.port, tls=args.tls)


if __name__ == "__main__":
    main()
