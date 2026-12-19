"""Local HTTP server: phone/webcam frame ingest + dashboard + simulation.

Standard library only. Binds to the LAN so a phone on the same WiFi can
open /phone. Frames are processed in memory and never stored or sent
anywhere. A per-run token is required on every endpoint, and Host/Origin
checks guard against DNS-rebinding and cross-site posts.

Camera note: browsers only allow getUserMedia in a secure context
(HTTPS or localhost). Use --tls for the phone camera over WiFi.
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
from .simulate import simulate_signal
from .web import DASHBOARD_PAGE, PHONE_PAGE

MAX_FRAME_BYTES = 320 * 240 * 3
MAX_BODY_BYTES = 64 * 1024


def lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


class PulseVisionServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, engine: Engine | None = None,
                 token: str | None = None):
        self.engine = engine or Engine()
        self.token = token or secrets.token_urlsafe(18)
        self._sim_generation = 0
        super().__init__(address, _Handler)

    def run_simulation(self, bpm: float = 72.0) -> dict:
        bpm = max(40.0, min(180.0, float(bpm)))
        sim = simulate_signal(bpm=bpm, seconds=20.0)
        self._sim_generation += 1
        generation = self._sim_generation
        self.engine.reset()

        def feed():
            start = time.time()
            for t, g, m in zip(sim["times"], sim["green"], sim["motion"]):
                if generation != self._sim_generation:
                    return
                wait = start + t - time.time()
                if wait > 0:
                    time.sleep(wait)
                self.engine.ingest_sample(g, m, source="simulation")

        threading.Thread(target=feed, daemon=True).start()
        return {"ok": True, "bpm": bpm, "seconds": 20,
                "note": "synthetic signal with known ground truth"}


class _Handler(BaseHTTPRequestHandler):
    server: PulseVisionServer
    protocol_version = "HTTP/1.1"

    def _authorized(self) -> bool:
        query = parse_qs(urlparse(self.path).query)
        supplied = (query.get("token", [""])[0]
                    or self.headers.get("X-PulseVision-Token", ""))
        if not secrets.compare_digest(supplied, self.server.token):
            return False
        host = (self.headers.get("Host") or "").split(":")[0].strip("[]")
        if host not in ("localhost", ""):
            try:
                if not ipaddress.ip_address(host).is_private:
                    return False
            except ValueError:
                return False
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host"):
            return False
        return True

    def log_message(self, fmt, *args):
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

    def _read_body(self, limit: int) -> bytes | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length < 0 or length > limit:
            return None
        return self.rfile.read(length) if length else b""

    def do_GET(self):
        if not self._authorized():
            return self._json({"error": "unauthorized"}, 401)
        path = urlparse(self.path).path
        if path in ("/", "/dashboard"):
            return self._send(200, DASHBOARD_PAGE.encode(),
                              "text/html; charset=utf-8")
        if path == "/phone":
            return self._send(200, PHONE_PAGE.encode(),
                              "text/html; charset=utf-8")
        if path == "/api/state":
            return self._json(self.server.engine.state())
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        if not self._authorized():
            return self._json({"error": "unauthorized"}, 401)
        parsed = urlparse(self.path)
        path, query = parsed.path, parse_qs(parsed.query)
        if path == "/api/frame":
            body = self._read_body(MAX_FRAME_BYTES)
            if body is None:
                return self._json({"error": "frame too large"}, 413)
            try:
                width = int(query.get("w", ["0"])[0])
                height = int(query.get("h", ["0"])[0])
            except ValueError:
                return self._json({"error": "bad dimensions"}, 400)
            if width <= 0 or height <= 0 or len(body) != width * height * 3:
                return self._json({"error": "frame size mismatch"}, 400)
            state = self.server.engine.ingest_frame(width, height, body)
            return self._json({"ok": True, "roi": state["roi"],
                               "estimate": state["estimate"]})
        if path == "/api/simulate":
            body = self._read_body(MAX_BODY_BYTES)
            if body is None:
                return self._json({"error": "body too large"}, 413)
            try:
                payload = json.loads(body or b"{}")
                bpm = float(payload.get("bpm", 72))
            except (ValueError, TypeError):
                return self._json({"error": "bad json"}, 400)
            return self._json(self.server.run_simulation(bpm))
        if path == "/api/reset":
            self._read_body(MAX_BODY_BYTES)
            return self._json(self.server.engine.reset())
        return self._json({"error": "not found"}, 404)


def _make_tls_context() -> ssl.SSLContext | None:
    cert = Path.home() / ".pulsevision-cert.pem"
    key = Path.home() / ".pulsevision-key.pem"
    if not cert.exists() or not key.exists():
        ip = lan_ip()
        try:
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048",
                 "-keyout", str(key), "-out", str(cert), "-days", "365",
                 "-nodes", "-subj", "/CN=pulsevision-local",
                 "-addext", f"subjectAltName=IP:{ip},IP:127.0.0.1,"
                            "DNS:localhost"],
                check=True, capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return None
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert), str(key))
    return context


def serve(host: str = "0.0.0.0", port: int = 8766,
          tls: bool = False) -> None:
    server = PulseVisionServer((host, port))
    scheme = "http"
    if tls:
        context = _make_tls_context()
        if context is None:
            print("TLS requested but openssl certificate generation failed; "
                  "serving plain HTTP (phone camera will be blocked).")
        else:
            server.socket = context.wrap_socket(server.socket,
                                                server_side=True)
            scheme = "https"
    ip = lan_ip()
    print("PulseVision Live - heart-rate estimate from camera (rPPG)")
    print("Estimate only, not a medical device.")
    print(f"Dashboard : {scheme}://{ip}:{port}/?token={server.token}")
    print(f"Phone     : {scheme}://{ip}:{port}/phone?token={server.token}")
    if not tls:
        print("Tip: run with --tls so the phone camera is allowed.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
