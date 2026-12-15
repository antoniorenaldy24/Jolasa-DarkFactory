#!/usr/bin/env python3
"""Readiness probe for airgap Phase A and bench containers (stdlib only, Python 3.10+)."""
from __future__ import annotations

import http.client
import json
import os
import socket
import sys
import time

MAX_BODY_BYTES = 65536
STRICT_FAIL_REASON = 'http 200 without {"status": "ok"}'


def ready(status: int, body: bytes, strict: bool) -> bool:
    if not strict:
        return 200 <= status < 400
    if status != 200:
        return False
    try:
        doc = json.loads(body)
    except ValueError:
        return False
    return isinstance(doc, dict) and doc.get("status") == "ok"


def main() -> int:
    host = (os.environ.get("PROBE_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.environ.get("PROBE_PORT") or "8080")
    health = os.environ["PROBE_HEALTH"].strip()
    timeout_s = float(os.environ.get("PROBE_TIMEOUT", "25"))
    strict = os.environ.get("PROBE_STRICT") == "1"
    deadline = time.time() + timeout_s
    last_err = "timeout"

    while time.time() < deadline:
        try:
            if health == "tcp":
                s = socket.create_connection((host, port), timeout=1.0)
                s.close()
                print(f"PHASE_A_OK: tcp {host}:{port}")
                return 0
            path = health if health.startswith("/") else "/" + health
            conn = http.client.HTTPConnection(host, port, timeout=2.0)
            try:
                conn.request("GET", path)
                resp = conn.getresponse()
                body = resp.read(MAX_BODY_BYTES)
                status = resp.status
            finally:
                conn.close()
            if ready(status, body, strict):
                print(f"PHASE_A_OK: http {path} -> {status}")
                return 0
            if strict and status == 200:
                last_err = STRICT_FAIL_REASON
            else:
                last_err = f"http status {status}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.25)

    print(f"PHASE_A_FAIL: {last_err}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
