"""Local HTTP server: phone camera ingest + dashboard + simulation.

Standard library only. Binds to the LAN so a phone on the same WiFi can
open /phone. Video never leaves the local network: frames are processed
in memory and only the latest frame is kept.

Camera note: browsers only allow getUserMedia in a secure context
(HTTPS or localhost). On a phone over plain http://<LAN-IP> Chrome will
block the camera. Use --tls to serve HTTPS with a self-signed certificate
(generated locally with openssl if available) and accept the browser
warning once on the phone, or use a browser/flag that allows insecure
origins for the LAN address. This is a browser platform rule, documented
in the README rather than hidden.
"""
from __future__ import annotations

import ipaddress
import json
import secrets
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .engine import Engine
from .frames import Frame
from .simulate import simulate_roll
from .web import DASHBOARD_PAGE, PHONE_PAGE

MAX_FRAME_BYTES = 640 * 480


def lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


class DiceVisionServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, engine: Engine | None = None,
                 token: str | None = None):
        self.engine = engine or Engine()
        self._sim_counter = 0
        self._sim_generation = 0
        # Per-run access token: the live camera feed and control endpoints
        # must not be open to everyone on the LAN (or to websites Eli
        # visits). The token is printed in the URLs at startup.
        self.token = token or secrets.token_urlsafe(18)
        super().__init__(address, _Handler)

    def run_simulation(self, seed: int | None = None) -> dict:
        if seed is None:
            self._sim_counter += 1
            seed = int(time.time()) % 100000 + self._sim_counter
        roll = simulate_roll(seed)

        self._sim_generation += 1
        generation = self._sim_generation

        def feed():
            start = time.time()
            for frame in roll.frames:
                if generation != self._sim_generation:
                    return  # superseded by a newer source
                wait = start + frame.timestamp - time.time()
                if wait > 0:
                    time.sleep(wait)
                self.engine.ingest(
                    Frame(frame.width, frame.height, frame.pixels,
                          time.time()), source="simulation")

        threading.Thread(target=feed, daemon=True).start()
        return {"ok": True, "seed": seed, "frames": len(roll.frames),
                "note": "ground truth withheld from dashboard until settle"}


class _Handler(BaseHTTPRequestHandler):
    server: DiceVisionServer
    protocol_version = "HTTP/1.1"  # keep-alive: 20 fps frame POSTs

    def _authorized(self) -> bool:
        query = parse_qs(urlparse(self.path).query)
        supplied = (query.get("token", [""])[0]
                    or self.headers.get("X-DiceVision-Token", ""))
        if not secrets.compare_digest(supplied, self.server.token):
            return False
        host = (self.headers.get("Host") or "").split(":")[0].strip("[]")
        if host not in ("localhost", ""):
            try:
                if not ipaddress.ip_address(host).is_private:
                    return False  # DNS-rebinding guard
            except ValueError:
                return False
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host"):
            return False  # cross-site POST guard
        return True

    def log_message(self, fmt, *args):  # keep console clean
        pass

    def _send(self, code: int, body: bytes, content_type: str):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self):
        if not self._authorized():
            self._json({"error": "unauthorized: use the token URL printed "
                                 "at server startup"}, 401)
            return
        path = urlparse(self.path).path
        if path in ("/", "/dashboard"):
            self._send(200, DASHBOARD_PAGE.encode(), "text/html; charset=utf-8")
        elif path == "/phone":
            self._send(200, PHONE_PAGE.encode(), "text/html; charset=utf-8")
        elif path == "/state":
            self._json(self.server.engine.state())
        elif path == "/frame.raw":
            frame = self.server.engine.latest_frame
            self._send(200, frame.pixels if frame else b"",
                       "application/octet-stream")
        elif path == "/health":
            self._json({"ok": True, "service": "dicevision-live"})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        if not self._authorized():
            self._json({"error": "unauthorized"}, 401)
            return
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._json({"error": "bad Content-Length"}, 400)
            return
        if length < 0 or length > MAX_FRAME_BYTES:
            self._json({"error": "bad frame size"}, 413)
            return
        body = self.rfile.read(length) if length else b""
        if path == "/frame":
            query = parse_qs(parsed.query)
            try:
                width = int(query.get("w", ["160"])[0])
                height = int(query.get("h", ["120"])[0])
                if not (8 <= width <= 320 and 8 <= height <= 240):
                    raise ValueError("frame dimensions out of range")
                frame = Frame(width, height, body, time.time())
            except (ValueError, IndexError) as exc:
                self._json({"error": str(exc)}, 400)
                return
            # A real phone stream supersedes any running simulation.
            self.server._sim_generation += 1
            try:
                state = self.server.engine.ingest(frame, source="phone")
            except Exception as exc:  # never wedge ingest on one bad frame
                self._json({"error": f"ingest failed: {exc}"}, 400)
                return
            self._json({"ok": True, "prediction": state["prediction"]})
        elif path == "/simulate":
            seed = None
            if body:
                try:
                    seed = json.loads(body).get("seed")
                    if seed is not None and not isinstance(seed, int):
                        raise ValueError("seed must be an integer")
                except (ValueError, AttributeError) as exc:
                    self._json({"error": str(exc)}, 400)
                    return
            self._json(self.server.run_simulation(seed))
        elif path == "/reset":
            self.server._sim_generation += 1
            self.server.engine.reset()
            self._json({"ok": True})
        else:
            self._json({"error": "not found"}, 404)


def _ensure_self_signed(cert_dir: Path) -> tuple[Path, Path] | None:
    cert, key = cert_dir / "cert.pem", cert_dir / "key.pem"
    ip_file = cert_dir / "cert-ip.txt"
    if (cert.exists() and key.exists() and ip_file.exists()
            and ip_file.read_text().strip() == lan_ip()):
        return cert, key
    cert_dir.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
             "-keyout", str(key), "-out", str(cert), "-days", "365",
             "-subj", "/CN=dicevision.local",
             "-addext",
             f"subjectAltName=IP:{lan_ip()},IP:127.0.0.1,DNS:localhost"],
            check=True, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    ip_file.write_text(lan_ip())
    return cert, key


def serve(host: str = "0.0.0.0", port: int = 8765, tls: bool = False,
          cert_dir: str = ".dicevision-certs") -> None:
    server = DiceVisionServer((host, port))
    scheme = "http"
    if tls:
        pair = _ensure_self_signed(Path(cert_dir))
        if pair is None:
            raise SystemExit("openssl not available; cannot create TLS cert")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(pair[0]), str(pair[1]))
        server.socket = context.wrap_socket(server.socket, server_side=True)
        scheme = "https"
    ip = lan_ip()
    print("DiceVision Live running (local network only).")
    print(f"  Dashboard : {scheme}://{ip}:{port}/?token={server.token}")
    print(f"  Phone     : {scheme}://{ip}:{port}/phone?token={server.token}")
    print("              ^ open on phone (same WiFi); token keeps the feed private")
    if not tls:
        print("  Note: phone browsers block camera on plain HTTP LAN addresses;")
        print("        restart with --tls for HTTPS (accept the cert warning once).")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
