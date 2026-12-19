"""CLI: python3 -m dicevision [--port 8765] [--tls] [--simulate SEED]"""
import argparse

from .engine import Engine
from .server import serve
from .simulate import simulate_roll


def main() -> None:
    parser = argparse.ArgumentParser(prog="dicevision",
                                     description="DiceVision Live server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--tls", action="store_true",
                        help="serve HTTPS with a local self-signed certificate "
                             "(required for phone camera on most browsers)")
    parser.add_argument("--simulate", type=int, metavar="SEED",
                        help="run one simulated roll headlessly and print result")
    args = parser.parse_args()
    if args.simulate is not None:
        roll = simulate_roll(args.simulate)
        engine = Engine()
        state = {}
        for frame in roll.frames:
            state = engine.ingest(frame, source="simulation")
        print(f"seed={args.simulate} frames={len(roll.frames)} "
              f"final_face={roll.final_face} face_read={state['face_read']} "
              f"prediction={state['prediction']['best_face']} "
              f"confidence={state['prediction']['confidence']}")
        return
    serve(host=args.host, port=args.port, tls=args.tls)


if __name__ == "__main__":
    main()
