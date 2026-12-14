"""Generic anti-pattern service for doc 19 T7 [D] tests: the whole state is ONE JSON blob in ONE
SQLite row, loaded and re-serialised under a global lock on every request (reads included).
Same API as ref_server.py. Stdlib only. usage: python3 blob_server.py <port> <db_path>"""
import json
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

LOCK = threading.Lock()
DB = sys.argv[2] if len(sys.argv) > 2 else "blob.db"


def _load(con):
    row = con.execute("SELECT state_json FROM state WHERE singleton = 1").fetchone()
    return json.loads(row[0]) if row else {"next": 1, "records": {}}


def _save(con, st):
    con.execute("INSERT OR REPLACE INTO state(singleton, state_json) VALUES (1, ?)", (json.dumps(st),))
    con.commit()


def _with_state(mutate):
    with LOCK:
        con = sqlite3.connect(DB)
        try:
            st = _load(con)
            result = mutate(st)
            _save(con, st)
            return result
        finally:
            con.close()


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
            items = _with_state(lambda st: list(st["records"].values()))
            return self._send(200, {"count": len(items), "items": items[:50]})
        if u.path.startswith("/records/"):
            rid = u.path.rsplit("/", 1)[1]
            rec = _with_state(lambda st: st["records"].get(rid))
            return self._send(200, rec) if rec else self._send(404, {"error": "not found"})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        if u.path == "/_seed":
            q = parse_qs(u.query)
            cnt, size = int(q.get("n", ["0"])[0]), int(q.get("size", ["100"])[0])

            def seed(st):
                for _ in range(cnt):
                    rid = str(st["next"]); st["next"] += 1
                    st["records"][rid] = {"id": rid, "payload": "x" * size}
                return len(st["records"])
            return self._send(201, {"count": _with_state(seed)})
        if u.path == "/records":
            try:
                obj = json.loads(raw or b"{}")
            except ValueError:
                return self._send(400, {"error": "bad json"})

            def add(st):
                rid = str(st["next"]); st["next"] += 1
                st["records"][rid] = {"id": rid, **(obj if isinstance(obj, dict) else {})}
                return st["records"][rid]
            return self._send(201, _with_state(add))
        return self._send(404, {"error": "not found"})


if __name__ == "__main__":
    con = sqlite3.connect(DB)
    con.execute("CREATE TABLE IF NOT EXISTS state (singleton INTEGER PRIMARY KEY, state_json TEXT NOT NULL)")
    con.commit()
    con.close()
    # listen backlog: socketserver defaults to 5; 50 simultaneous connects then lose SYNs and the
    # client retransmits after ~1 s (observed: max 1.01-1.05 s at N=50). DF_BACKLOG=5 reproduces it.
    import os
    ThreadingHTTPServer.request_queue_size = int(os.environ.get("DF_BACKLOG", "128"))
    srv = ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1])), H)
    srv.daemon_threads = True
    srv.serve_forever()
