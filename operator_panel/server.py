"""Loopback-only HTTP transport for the private operations view."""

from __future__ import annotations

import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import monotonic

from .state import Inputs, demo_snapshot, get_snapshot

PORT = 18731
STATIC = Path(__file__).with_name("static")
STATIC_ROUTES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/panel.css": ("panel.css", "text/css; charset=utf-8"),
    "/panel.js": ("panel.js", "text/javascript; charset=utf-8"),
    "/operator.svg": ("operator.svg", "image/svg+xml"),
}
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
FORWARDED = ("Forwarded", "X-Forwarded-Host", "X-Forwarded-For", "X-Forwarded-Proto", "X-Real-IP")


class SnapshotCache:
    def __init__(self, source, ttl=10):
        self.source = source
        self.ttl = ttl
        self.lock = Lock()
        self.body = b""
        self.expires = 0

    def get(self):
        with self.lock:
            if monotonic() >= self.expires:
                self.body = json.dumps(self.source(), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
                self.expires = monotonic() + self.ttl
            return self.body


class OperatorServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 12

    def __init__(self, port, source):
        self.cache = SnapshotCache(source)
        self.assets = {route: (kind, (STATIC / file).read_bytes()) for route, (file, kind) in STATIC_ROUTES.items()}
        self.slots = BoundedSemaphore(8)
        super().__init__(("127.0.0.1", port), Handler)

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(3)
        return connection, address

    def process_request(self, connection, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(connection)
            return
        try:
            super().process_request(connection, address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, connection, address):
        try:
            super().process_request_thread(connection, address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "GeoEstate-Operator"
    sys_version = ""
    error_content_type = "application/json; charset=utf-8"

    def log_message(self, *_):
        # Paths and headers received by a local browser are not operation logs.
        pass

    def _respond(self, code, content_type, body, allow=None):
        self.close_connection = True
        self.send_response(code)
        for key, value in (
            ("Content-Type", content_type), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
            ("Content-Security-Policy", CSP), ("X-Frame-Options", "DENY"), ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "no-referrer"), ("Cross-Origin-Resource-Policy", "same-origin"),
            ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"), ("Connection", "close"),
        ):
            self.send_header(key, value)
        if allow:
            self.send_header("Allow", allow)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, code, allow=None):
        self._respond(code, self.error_content_type, b'{"error":"unavailable"}', allow)

    def send_error(self, code, *_args, **_kwargs):
        self._error(code)

    def _allowed(self):
        hosts = self.headers.get_all("Host") or []
        port = self.server.server_address[1]
        if len(hosts) != 1 or hosts[0] not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            return False
        if any(self.headers.get_all(key) for key in FORWARDED):
            return False
        origins = self.headers.get_all("Origin") or []
        if origins not in ([], [f"http://{hosts[0]}"]):
            return False
        return self.headers.get("Sec-Fetch-Site") in {None, "none", "same-origin"}

    def do_GET(self):
        if not self._allowed():
            self._error(403)
            return
        if self.path in self.server.assets:
            kind, body = self.server.assets[self.path]
            self._respond(200, kind, body)
        elif self.path == "/api/status":
            try:
                payload = self.server.cache.get()
            except (OSError, ValueError, OverflowError):
                self._error(503)
            else:
                self._respond(200, "application/json; charset=utf-8", payload)
        else:
            self._error(404)

    def _denied(self):
        self._error(405, "GET")

    do_HEAD = do_POST = do_DELETE = do_PATCH = do_PUT = do_OPTIONS = do_TRACE = do_CONNECT = _denied


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--fixture", action="store_true", help="Synthetic output; no operational files will be read")
    parser.add_argument("--journal", type=Path, default=Path("/opt/geoestate/data/monitoring/runs.jsonl"))
    parser.add_argument("--access-marker", type=Path, default=Path("/opt/geoestate/data/monitoring/yandex-access-confirmed-at"))
    parser.add_argument("--facts", type=Path, default=Path("/var/lib/geoestate-operator"))
    parser.add_argument("--disk", type=Path, default=Path("/"))
    cgroup = os.environ.get("GEOESTATE_OPERATOR_MONITOR_CGROUP")
    parser.add_argument("--monitor-cgroup", type=Path, default=Path(cgroup) if cgroup else None)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("--port must be 1024–65535")
    inputs = Inputs(args.journal, args.access_marker, args.facts, args.disk, monitor_cgroup=args.monitor_cgroup)
    source = demo_snapshot if args.fixture else lambda: get_snapshot(inputs)
    with OperatorServer(args.port, source) as server:
        print(f"GeoEstate Operator · http://127.0.0.1:{args.port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
