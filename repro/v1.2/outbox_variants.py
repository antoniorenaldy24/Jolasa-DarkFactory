"""Neon V1.2-CRIT-01: the contract's single-slot outbox (§11.7) vs a persistent confirmed set,
and the proposed extra tag guard on replays."""
import os, sys
from collections import Counter
sys.path.insert(0, os.path.join(sys.argv[1], "sim"))
import protocol_sim_v12 as P

class SingleSlot(P.Sim):
    """outbox/<seat>.json literal: only the seat's most recent confirmed commit is remembered."""
    def __init__(s, *a, **k):
        super().__init__(*a, **k); s.slot = {}
    def post(s, frm, om, to=None, confirm=True):
        before = set(s.confirmed)
        super().post(frm, om, to, confirm)
        new = s.confirmed - before
        if new:
            sha = new.pop()
            old = s.slot.get(frm)
            if old and old != sha:
                s.confirmed.discard(old)
            s.slot[frm] = sha

class TagGuard(P.Sim):
    """persistent set + 'never replay for a non-original inbound tag' (proposed defence-in-depth)."""
    def begin(s, seat, m):
        s._tag = m.get("tag")
        return super().begin(seat, m)
    def replay_or_absorb(s, c):
        if s._tag not in (None, "B") and not str(s._tag).startswith("D"):
            s.ev["absorbed"] += 1
            return ("NO_REPLY",)
        return super().replay_or_absorb(c)

def batch(cls, N, **kw):
    out, dups, mx, rep = Counter(), 0, 0, 0
    for seed in range(N):
        s = cls(seed, **kw); out[s.run()] += 1
        tc = s.terminal_counts(); m = max(tc.values()) if tc else 0
        mx = max(mx, m); dups += m > 1; rep += s.ev["replay"]
    return dict(out), dups, mx, rep

N = int(sys.argv[2]) if len(sys.argv) > 2 else 1000
for name, kw in [("dup@15%", dict(p_fault=.15, faults=["dup"])), ("crash_post@15%", dict(p_fault=.15, faults=["crash_post"])), ("all@25%", dict(p_fault=.25))]:
    for cls in (P.Sim, SingleSlot, TagGuard):
        o, d, mx, rep = batch(cls, N, **kw)
        print(f"{name:15s} {cls.__name__:10s} {o} | dup-terminal runs {d} (max {mx}) | replays {rep}")
