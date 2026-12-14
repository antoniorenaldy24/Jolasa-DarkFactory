"""Generic fast reference service for doc 19 T7 [D] tests. Stdlib only.
usage: python3 ref_server.py <port>
GET /health, GET /records, GET /records/<id>, POST /records (JSON object), POST /_seed?n=N&size=B.
State is an in-memory dict; reads take no lock, writes take a short lock."""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

LOCK = threading.Lock()
RECORDS = {}
NEXT = [1]


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/health":
            return self._send(200, {"status": "ok"})
        if u.path == "/records":
            items = list(RECORDS.values())
            return self._send(200, {"count": len(items), "items": items[:50]})
        if u.path.startswith("/records/"):
            rec = RECORDS.get(u.path.rsplit("/", 1)[1])
            return self._send(200, rec) if rec else self._send(404, {"error": "not found"})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        if u.path == "/_seed":
            q = parse_qs(u.query)
            cnt, size = int(q.get("n", ["0"])[0]), int(q.get("size", ["100"])[0])
            with LOCK:
                for _ in range(cnt):
                    rid = str(NEXT[0]); NEXT[0] += 1
                    RECORDS[rid] = {"id": rid, "payload": "x" * size}
            return self._send(201, {"count": len(RECORDS)})
        if u.path == "/records":
            try:
                obj = json.loads(raw or b"{}")
            except ValueError:
                return self._send(400, {"error": "bad json"})
            with LOCK:
                rid = str(NEXT[0]); NEXT[0] += 1
                RECORDS[rid] = {"id": rid, **(obj if isinstance(obj, dict) else {})}
            return self._send(201, RECORDS[rid])
        return self._send(404, {"error": "not found"})


if __name__ == "__main__":
    # listen backlog: socketserver defaults to 5; 50 simultaneous connects then lose SYNs and the
    # client retransmits after ~1 s (observed: max 1.01-1.05 s at N=50). DF_BACKLOG=5 reproduces it.
    import os
    ThreadingHTTPServer.request_queue_size = int(os.environ.get("DF_BACKLOG", "128"))
    srv = ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1])), H)
    srv.daemon_threads = True
    srv.serve_forever()
