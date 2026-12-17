"""Standard-library HTTP server entry point."""
from __future__ import annotations

import json
import os
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from api import API
from errors import ApiError
from state import State
from storage import Store, default_path


class Server(ThreadingHTTPServer):
    allow_reuse_address = True
    request_queue_size = 128
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Exposure/1.0"

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def do_PUT(self):
        self._handle()

    def do_DELETE(self):
        self._handle()

    def _handle(self):
        try:
            self.connection.settimeout(10 if self.path.startswith("/_test/") else 1)
            length = self.headers.get("Content-Length", "0")
            try:
                size = int(length)
            except ValueError as exc:
                raise ApiError(422, "validation_failed", "invalid content length") from exc
            if size < 0 or size > 16 * 1024 * 1024:
                raise ApiError(422, "validation_failed", "invalid content length")
            raw = self.rfile.read(size) if size else b""
            status, payload = self.server.api.dispatch(self.command, self.path, self.headers, raw)
        except ApiError as error:
            status, payload = error.status, error.body()
        except (TimeoutError, OSError):
            return
        except Exception:
            status, payload = 500, {"error": {"code": "internal_error",
                                               "message": "internal service error"}}
        try:
            encoded = b"" if payload is None else json.dumps(
                payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Length", str(len(encoded)))
            if payload is not None:
                self.send_header("Content-Type", "application/json")
            self.end_headers()
            if encoded:
                self.wfile.write(encoded)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *_args):
        return


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    state = State(Store(default_path()))
    server = Server(("0.0.0.0", port), Handler)
    server.api = API(state)

    def stop(*_args):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server.serve_forever(poll_interval=0.1)
    finally:
        server.server_close()
        state.close()


if __name__ == "__main__":
    main()
