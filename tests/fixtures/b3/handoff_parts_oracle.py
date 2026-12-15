#!/usr/bin/env python3
"""T11'a oracle (doc 22 §3.3): numbered multi-part handoff, reference implementation + self-test.

Binding properties (the implementation in bin/lib/dfturn/handoff.py must satisfy all of them;
T11a-02..05 run these same vectors against it):
  P1  len(full) <= MAX_PART_CHARS                   -> [full]            (unchanged single message)
  P2  len(full) >  MAX_PART_CHARS                   -> 2 <= M <= MAX_PARTS parts
  P3  every part:  HEADER line + "\n" + payload, len(part) <= MAX_PART_CHARS
  P4  "".join(payloads) == full                      (byte-identical, 0 characters lost)
  P5  a boundary is placed just BEFORE a "\n" whose predecessor is not whitespace, so no
      payload but the last ends with whitespace (room transports may trim it); fallback: the
      last "\n" in the window; hard cut only for a window without any "\n"
  P6  header = [HANDOFF_PART i/M KEY=<turn_key> COMMIT=<sha7> SHA=<sha256(full)[:16]> LEN=<len(payload)>]
  P7  reassemble() accepts parts in any order, ignores exact duplicates, and refuses
      (raises) on mixed KEY/COMMIT/SHA/M, a LEN mismatch, a missing index, or a SHA mismatch
  P8  a text that needs more than MAX_PARTS parts is first cut at a line boundary and
      TRUNC_NOTICE appended (deterministic, explicit; see plan()), then split
  P9  (Addendum 22-A, doc 23/24) parse_part() first strips a leading mention block from
      line 1 with LEADING_MENTIONS_RX (count=1) -- the room transport delivers content as
      "@owner/seat ..." or "@[[<uuid>]] ..." -- then matches HEADER_RX; any other leading
      text is still refused. Exact duplicates are compared on the parsed payload, so a
      re-delivery with a different mention prefix is not a conflict.
"""
import hashlib
import random
import re
import sys

MAX_PART_CHARS = 20000
MAX_PARTS = 12
HEADER_RESERVE = 200                      # header line + "\n"; real headers are < 140 chars
WINDOW = MAX_PART_CHARS - HEADER_RESERVE
TRUNC_NOTICE = "\n...[handoff truncated at {n} chars; full artifacts in repo]"
HEADER_RX = re.compile(
    r"^\[HANDOFF_PART (\d{1,2})/(\d{1,2}) KEY=(\S{1,120}) COMMIT=([0-9a-f]{7}) SHA=([0-9a-f]{16}) LEN=(\d{1,6})\]$")
LEADING_MENTIONS_RX = re.compile(r"^(?:@\S+\s+)*")      # Addendum 22-A (P9)


class PartError(ValueError):
    pass


def _cap_to(full, limit):
    if len(full) <= limit:
        return full
    notice = TRUNC_NOTICE.format(n=limit)
    cut = full[: limit - len(notice)]
    if "\n" in cut:
        cut = cut.rsplit("\n", 1)[0]
    return cut + notice


def _chunks(text):
    payloads, a = [], 0
    while a < len(text):
        b = min(a + WINDOW, len(text))
        if b < len(text):
            cut = _boundary(text, a, b)
            if cut > a:
                b = cut
        payloads.append(text[a:b])
        a = b
    return payloads


def plan(full):
    """(text actually sent, payloads). P8: shrink the cap until the text fits MAX_PARTS parts."""
    text = _cap_to(full, MAX_PARTS * WINDOW)
    payloads = _chunks(text)
    while len(payloads) > MAX_PARTS:
        text = _cap_to(full, sum(len(p) for p in payloads[:MAX_PARTS]) - 1)
        payloads = _chunks(text)
    return text, payloads


def _boundary(full, a, b):
    """Last index j in (a, b] with full[j] == "\n" and full[j-1] not whitespace (P5); else the last
    "\n" in the window; else -1 (hard cut at b)."""
    j = full.rfind("\n", a + 1, b + 1)
    first = j
    while j > a:
        if not full[j - 1].isspace():
            return j
        j = full.rfind("\n", a + 1, j)
    return first


def split_handoff_parts(full, *, turn_key, commit_sha):
    if len(full) <= MAX_PART_CHARS:
        return [full]
    text, payloads = plan(full)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    m = len(payloads)
    return [f"[HANDOFF_PART {i}/{m} KEY={turn_key} COMMIT={commit_sha[:7]} SHA={digest} LEN={len(p)}]\n{p}"
            for i, p in enumerate(payloads, 1)]


def parse_part(text):
    head, sep, payload = text.partition("\n")
    mt = HEADER_RX.match(LEADING_MENTIONS_RX.sub("", head, count=1))
    if not mt or not sep:
        return None
    i, m, key, commit, digest, ln = mt.groups()
    i, m, ln = int(i), int(m), int(ln)
    if not (1 <= i <= m <= MAX_PARTS) or m < 2:
        return None
    return {"i": i, "m": m, "key": key, "commit": commit, "sha": digest, "len": ln, "payload": payload}


def reassemble(parts):
    got = {}
    ident = None
    for t in parts:
        p = parse_part(t)
        if p is None:
            raise PartError("not a handoff part")
        k = (p["key"], p["commit"], p["sha"], p["m"])
        if ident is None:
            ident = k
        elif k != ident:
            raise PartError("mixed handoff identities")
        if len(p["payload"]) != p["len"]:
            raise PartError(f"part {p['i']} length {len(p['payload'])} != LEN {p['len']}")
        if p["i"] in got and got[p["i"]] != p["payload"]:
            raise PartError(f"conflicting duplicate of part {p['i']}")
        got[p["i"]] = p["payload"]
    m = ident[3]
    missing = [i for i in range(1, m + 1) if i not in got]
    if missing:
        raise PartError(f"missing parts {missing}")
    full = "".join(got[i] for i in range(1, m + 1))
    if hashlib.sha256(full.encode("utf-8")).hexdigest()[:16] != ident[2]:
        raise PartError("sha mismatch")
    return full


def _vectors():
    rnd = random.Random(1214)
    line = lambda n: "".join(rnd.choice("abcdefghij KLMNOP-0123456789:|é") for _ in range(n))
    v = {
        "tiny": "STAGE: 1\nhello",
        "exact_max": "x" * MAX_PART_CHARS,
        "max_plus_1": "y" * (MAX_PART_CHARS + 1),
        "45k_lines": "\n".join(line(rnd.randint(1, 160)) for _ in range(560))[:45000],
        "long_line": "z" * 50000 + "\n" + "tail",
        "blank_runs": ("para\n\n\n" * 9000),
        "huge": "\n".join(line(120) for _ in range(2500)),
    }
    return v


def selftest():
    n = 0
    for name, full in _vectors().items():
        parts = split_handoff_parts(full, turn_key="S1/WO-01/A1/REPAIR", commit_sha="0123456789abcdef")
        if len(full) <= MAX_PART_CHARS:
            assert parts == [full], name
            n += 1
            continue
        capped = plan(full)[0]
        assert 2 <= len(parts) <= MAX_PARTS, (name, len(parts))
        assert all(len(p) <= MAX_PART_CHARS for p in parts), name
        payloads = [parse_part(p)["payload"] for p in parts]
        assert "".join(payloads) == capped, name
        assert all(not pl[-1].isspace() for pl in payloads[:-1]), name
        shuffled = parts[:] + [parts[0]]
        random.Random(7).shuffle(shuffled)
        assert reassemble(shuffled) == capped, name
        for bad in (parts[1:], parts[:-1]):
            try:
                reassemble(bad)
                raise AssertionError(f"{name}: missing part accepted")
            except PartError:
                pass
        tampered = parts[:]
        tampered[0] = tampered[0][:-1] + ("A" if tampered[0][-1] != "A" else "B")
        try:
            reassemble(tampered)
            raise AssertionError(f"{name}: tampered part accepted")
        except PartError:
            pass
        n += 1
    # P9 (Addendum 22-A): mention-prefixed deliveries
    full = _vectors()["45k_lines"]
    parts = split_handoff_parts(full, turn_key="S1/WO-01/A1/BUILD", commit_sha="0123456789abcdef")
    uid = "@[[00000000-0000-4000-8000-000000000000]]"
    pre = ["@owner/core-builder " + parts[0], uid + " " + parts[1],
           "@owner/core-builder " + uid + "  " + parts[2]] + [p for p in parts[3:]]
    for k, t in enumerate(pre):
        q = parse_part(t)
        assert q is not None and q["i"] == k + 1 and q == parse_part(parts[k]), k
    dup = pre + ["@core-builder " + parts[1]]
    random.Random(9).shuffle(dup)
    assert reassemble(dup) == full
    for bad in ("not-a-mention " + parts[0], "x @owner/core-builder " + parts[0],
                "@owner/core-builder\n" + parts[0], "@owner/core-builder" + parts[0]):
        assert parse_part(bad) is None, bad[:40]
    n += 1
    print(f"handoff_parts oracle: {n} vectors OK (max {MAX_PART_CHARS} chars/part, <= {MAX_PARTS} parts)")
    return 0


if __name__ == "__main__":
    sys.exit(selftest())
