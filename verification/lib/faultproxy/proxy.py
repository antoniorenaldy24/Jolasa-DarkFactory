import hashlib
import http.client
import json
import os
import re
import select
import signal
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = os.environ.get("UPSTREAM_URL", "http://cand:8080")
MODE = os.environ.get("PROXY_MODE", "pass").strip()
INTERFACE = os.environ.get("PROXY_INTERFACE", "http").strip()
HEALTH_PATH = os.environ.get("HEALTH_PATH", "/health").strip()
SEED = os.environ.get("MUTANT_SEED", "seed").strip()
STATS_PATH = os.environ.get("STATS_PATH", "/df-stats/proxy.json").strip()
PORT = int(os.environ.get("PORT", "8080"))

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "content-length",
}
STATIC_CT_FRAGMENTS = ("text/css", "javascript", "image/", "font/", "audio/", "video/")

LOCK = threading.Lock()
FLUSH_LOCK = threading.Lock()
STATS = {"requests_seen": 0, "mutant_applied": 0, "by_test": {}}
_DIRTY = False
STATS_FLUSH_INTERVAL_S = float(os.environ.get("STATS_FLUSH_INTERVAL_S", "0.25"))


def flush_stats() -> None:
    global _DIRTY
    with FLUSH_LOCK:
        with LOCK:
            snap = {
                "requests_seen": STATS["requests_seen"],
                "mutant_applied": STATS["mutant_applied"],
                "by_test": dict(STATS["by_test"]),
            }
            _DIRTY = False
        os.makedirs(os.path.dirname(STATS_PATH), exist_ok=True)
        tmp = f"{STATS_PATH}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(snap, f)
        os.replace(tmp, STATS_PATH)


def _bg_flusher() -> None:
    while True:
        time.sleep(STATS_FLUSH_INTERVAL_S)
        if _DIRTY:
            try:
                flush_stats()
            except OSError:
                pass


def record_req(test_id: str, applied: bool) -> None:
    global _DIRTY
    with LOCK:
        STATS["requests_seen"] += 1
        if applied:
            STATS["mutant_applied"] += 1
        key = test_id or "_unknown"
        STATS["by_test"][key] = STATS["by_test"].get(key, 0) + 1
        _DIRTY = True


def seed_index(tag: str, n: int) -> int:
    if n <= 0:
        return 0
    h = hashlib.sha256(f"{SEED}:{tag}".encode("utf-8")).digest()
    return int.from_bytes(h[:4], "big") % n


def perturb_scalar(obj):
    if isinstance(obj, bool):
        return (not obj), True
    if isinstance(obj, int):
        return (obj + 1), True
    if isinstance(obj, float):
        return (obj + 1.5), True
    if isinstance(obj, str) and obj:
        chars = list(obj)
        for i, c in enumerate(chars):
            if c.isdigit():
                chars[i] = "0" if c == "9" else chr(ord(c) + 1)
                return "".join(chars), True
        for i, c in enumerate(chars):
            if c.isalpha():
                chars[i] = "a" if c == "z" else ("A" if c == "Z" else chr(ord(c) + 1))
                return "".join(chars), True
        return obj + "x", True
    if isinstance(obj, dict) and obj:
        keys = sorted(obj.keys())
        start = seed_index("m2dict", len(keys))
        for offset in range(len(keys)):
            k = keys[(start + offset) % len(keys)]
            nv, ok = perturb_scalar(obj[k])
            if ok:
                out = dict(obj)
                out[k] = nv
                return out, True
        return obj, False
    if isinstance(obj, list) and obj:
        idx = seed_index("m2list", len(obj))
        nv, ok = perturb_scalar(obj[idx])
        if ok:
            out = list(obj)
            out[idx] = nv
            return out, True
        return obj, False
    return obj, False


_HTML_BODY_RX = re.compile(r"(<body\b[^>]*>)(.*?)(</body>)", re.IGNORECASE | re.DOTALL)
_HTML_SKIP_RX = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_HTML_TEXT_NODE_RX = re.compile(r"(>)([^<]+)(<)")


def _mutate_html_body(text: str, mode: str) -> tuple[str, bool]:
    m = _HTML_BODY_RX.search(text)
    if not m:
        return text, False
    open_tag, inner, close_tag = m.group(1), m.group(2), m.group(3)
    if mode == "M3":
        if not inner.strip():
            return text, False
        return text[: m.start()] + open_tag + close_tag + text[m.end() :], True
    if mode == "M2":
        # Mutate visible text inside <body> while skipping <script>/<style> blocks and <head>/<meta> tags.
        placeholders: list[str] = []

        def _stash(sm: re.Match) -> str:
            idx = len(placeholders)
            placeholders.append(sm.group(0))
            return f"__DF_SKIP_{idx}__"

        safe_inner = _HTML_SKIP_RX.sub(_stash, inner)
        mutated = False

        def _mut_node(nm: re.Match) -> str:
            nonlocal mutated
            seg = nm.group(2)
            if not seg.strip() or "__DF_SKIP_" in seg:
                return nm.group(0)
            nv, ok = perturb_scalar(seg)
            if ok and nv != seg:
                mutated = True
                return nm.group(1) + nv + nm.group(3)
            return nm.group(0)

        new_inner = _HTML_TEXT_NODE_RX.sub(_mut_node, ">" + safe_inner + "<")[1:-1]
        for idx, orig in enumerate(placeholders):
            new_inner = new_inner.replace(f"__DF_SKIP_{idx}__", orig)
        if mutated:
            return text[: m.start()] + open_tag + new_inner + close_tag + text[m.end() :], True
    return text, False


def mutate_http(mode: str, status: int, content_type: str, body: bytes) -> tuple[int, bytes, bool]:
    if mode == "M1":
        return (500 if 200 <= status < 300 else 200), body, True

    ct = (content_type or "").lower()
    is_json = "json" in ct
    is_html = "text/html" in ct
    if mode == "M2":
        if is_json:
            try:
                parsed = json.loads(body.decode("utf-8"))
                mutated, ok = perturb_scalar(parsed)
                if ok:
                    return status, json.dumps(mutated).encode("utf-8"), True
            except Exception:
                pass
        if is_html:
            try:
                text = body.decode("utf-8")
                mutated_html, ok = _mutate_html_body(text, "M2")
                if ok:
                    return status, mutated_html.encode("utf-8"), True
            except Exception:
                pass
        try:
            text = body.decode("utf-8")
            mutated, ok = perturb_scalar(text)
            if ok:
                return status, mutated.encode("utf-8"), True
        except Exception:
            pass
        return status, body, False

    if mode == "M3":
        if is_json:
            try:
                parsed = json.loads(body.decode("utf-8"))
                if isinstance(parsed, dict) and parsed:
                    keys = sorted(parsed.keys())
                    drop = keys[seed_index("m3dict", len(keys))]
                    out = {k: v for k, v in parsed.items() if k != drop}
                    return status, json.dumps(out).encode("utf-8"), True
                if isinstance(parsed, list) and parsed:
                    return status, json.dumps(parsed[:-1]).encode("utf-8"), True
            except Exception:
                pass
        if is_html:
            try:
                text = body.decode("utf-8")
                mutated_html, ok = _mutate_html_body(text, "M3")
                if ok:
                    return status, mutated_html.encode("utf-8"), True
            except Exception:
                pass
        if len(body) >= 2:
            lines = body.splitlines(keepends=True)
            if len(lines) >= 2:
                return status, b"".join(lines[:-1]), True
            return status, body[: max(1, len(body) // 2)], True
        return status, body, False

    return status, body, False


def is_static_asset(content_type: str) -> bool:
    ct = (content_type or "").lower()
    return any(frag in ct for frag in STATIC_CT_FRAGMENTS)


class FaultProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def _tunnel_websocket(self, parsed_up: urllib.parse.ParseResult, test_id: str) -> None:
        up_sock = socket.create_connection((parsed_up.hostname, parsed_up.port or 80), timeout=15)
        try:
            req_lines = [f"{self.command} {self.path} HTTP/1.1"]
            for k, v in self.headers.items():
                if k.lower() == "host":
                    continue
                req_lines.append(f"{k}: {v}")
            req_lines.append(f"Host: {parsed_up.netloc}")
            raw_req = ("\r\n".join(req_lines) + "\r\n\r\n").encode("utf-8")
            up_sock.sendall(raw_req)
            record_req(test_id, False)
            client_sock = self.connection
            up_sock.setblocking(False)
            client_sock.setblocking(False)
            while True:
                rlist, _, _ = select.select([client_sock, up_sock], [], [], 30.0)
                if not rlist:
                    break
                for src in rlist:
                    dst = up_sock if src is client_sock else client_sock
                    try:
                        chunk = src.recv(8192)
                    except OSError:
                        return
                    if not chunk:
                        return
                    try:
                        dst.sendall(chunk)
                    except OSError:
                        return
        finally:
            try:
                up_sock.close()
            except OSError:
                pass

    def _handle(self) -> None:
        if urllib.parse.urlsplit(self.path).path == "/__df_flush":
            flush_stats()
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            return
        parsed_up = urllib.parse.urlparse(UPSTREAM)
        test_id = self.headers.get("X-DF-Test-Id", "")
        if (self.headers.get("Upgrade") or "").strip().lower() == "websocket":
            if MODE == "M1":
                record_req(test_id, True)
                self.send_response(500)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                return
            self._tunnel_websocket(parsed_up, test_id)
            return

        req_len = int(self.headers.get("Content-Length", "0") or "0")
        req_body = self.rfile.read(req_len) if req_len > 0 else None

        fwd_headers = {}
        for k, v in self.headers.items():
            if k.lower() in HOP_BY_HOP or k.lower() == "host":
                continue
            fwd_headers[k] = v
        fwd_headers["Host"] = parsed_up.netloc
        if req_body is not None:
            fwd_headers["Content-Length"] = str(len(req_body))

        conn = http.client.HTTPConnection(parsed_up.hostname, parsed_up.port or 80, timeout=30)
        try:
            conn.request(self.command, self.path, body=req_body, headers=fwd_headers)
            resp = conn.getresponse()
            status = resp.status
            reason = resp.reason
            resp_headers = list(resp.getheaders())
            ct = next((v for k, v in resp_headers if k.lower() == "content-type"), "")
            if "text/event-stream" in (ct or "").lower():
                applied_sse = MODE == "M1"
                record_req(test_id, applied_sse)
                self.send_response(500 if applied_sse else status, reason)
                for k, v in resp_headers:
                    if k.lower() in HOP_BY_HOP:
                        continue
                    self.send_header(k, v)
                self.send_header("Connection", "close")
                self.end_headers()
                if not applied_sse and self.command != "HEAD":
                    while True:
                        chunk = resp.read(1024)
                        if not chunk:
                            break
                        try:
                            self.wfile.write(chunk)
                            self.wfile.flush()
                        except OSError:
                            break
                return
            resp_body = resp.read()
        except Exception as exc:
            err = f"upstream error: {exc}".encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Length", str(len(err)))
            self.end_headers()
            self.wfile.write(err)
            return
        finally:
            conn.close()

        req_path = urllib.parse.urlsplit(self.path).path
        ct = next((v for k, v in resp_headers if k.lower() == "content-type"), "")

        is_probe = req_path == "/__df_ping" or (
            not test_id and HEALTH_PATH.startswith("/") and req_path == HEALTH_PATH
        )
        applied = False
        if INTERFACE == "cli":
            if req_path == "/__df_exec":
                cli_applied = next((v for k, v in resp_headers if k.lower() == "x-df-mutant-applied"), "0") == "1"
                record_req(test_id, cli_applied)
        else:
            if not is_probe and not is_static_asset(ct):
                if MODE in ("M1", "M2", "M3"):
                    status, resp_body, applied = mutate_http(MODE, status, ct, resp_body)
                record_req(test_id, applied)

        self.send_response(status, reason)
        for k, v in resp_headers:
            if k.lower() in HOP_BY_HOP:
                continue
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(resp_body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(resp_body)

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle
    do_PATCH = _handle
    do_DELETE = _handle
    do_HEAD = _handle
    do_OPTIONS = _handle


if __name__ == "__main__":
    flush_stats()

    def _on_term(_signum, _frame):
        try:
            flush_stats()
        finally:
            os._exit(0)

    signal.signal(signal.SIGTERM, _on_term)
    threading.Thread(target=_bg_flusher, daemon=True).start()
    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.request_queue_size = 128
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), FaultProxyHandler)
    srv.serve_forever()
