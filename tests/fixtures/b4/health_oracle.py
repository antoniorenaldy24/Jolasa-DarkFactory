#!/usr/bin/env python3
"""Doc 27 K16.1 oracle: the readiness decision of the HEALTH probe (generic, Python 3.10).

strict=False is the behaviour before B4 (any 2xx/3xx status). strict=True mirrors the
readiness rule every known official harness applies: status exactly 200, the body parses as
JSON (`json.loads` on the raw bytes, which also accepts a UTF-8/16/32 BOM, exactly as
`httpx.Response.json()` does) into an object whose "status" member equals the string "ok".

The repo copy of the decision is `bin/lib/health_probe.py: ready(status, body, strict)`.
It must return the same bool as `ready()` here on every row of VECTORS.

usage: python3 -B -I health_oracle.py --selftest
"""
from __future__ import annotations

import json
import sys


def ready(status: int, body: bytes, strict: bool) -> bool:
    if not strict:
        return 200 <= status < 400
    if status != 200:
        return False
    try:
        doc = json.loads(body)
    except ValueError:  # includes UnicodeDecodeError and JSONDecodeError
        return False
    return isinstance(doc, dict) and doc.get("status") == "ok"


# (id, status, body bytes, strict, expected)
VECTORS = [
    ("H01", 200, b"", True, False),
    ("H02", 200, b"ok", True, False),
    ("H03", 200, b'{"ok": true}', True, False),
    ("H04", 200, b'{"status": "ok"}', True, True),
    ("H05", 200, b'{"status":"ok","uptime_s":3}', True, True),
    ("H06", 200, b'{"status": "OK"}', True, False),
    ("H07", 200, b'{"status": true}', True, False),
    ("H08", 200, b'["status", "ok"]', True, False),
    ("H09", 200, b"null", True, False),
    ("H10", 200, b'\xef\xbb\xbf{"status": "ok"}', True, True),
    ("H11", 200, b'{"status": "ok"}\n', True, True),
    ("H12", 200, b'\xff\xfe{"status"', True, False),
    ("H13", 200, b'{"status": "ok"', True, False),
    ("H14", 204, b"", True, False),
    ("H15", 301, b'{"status": "ok"}', True, False),
    ("H16", 503, b'{"status": "ok"}', True, False),
    ("H17", 200, b'{"data": {"status": "ok"}}', True, False),
    ("H18", 200, b"ok", False, True),
    ("H19", 200, b"", False, True),
    ("H20", 204, b"", False, True),
    ("H21", 301, b"", False, True),
    ("H22", 399, b"", False, True),
    ("H23", 400, b'{"status": "ok"}', False, False),
    ("H24", 503, b"", False, False),
]


def _selftest() -> int:
    bad = [v[0] for v in VECTORS if ready(v[1], v[2], v[3]) is not v[4]]
    ids = [v[0] for v in VECTORS]
    if len(set(ids)) != len(ids):
        bad.append("duplicate ids")
    print(f"health_oracle: {len(VECTORS)} vectors, {len(bad)} mismatches {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(_selftest())
    print(__doc__)
    sys.exit(2)
