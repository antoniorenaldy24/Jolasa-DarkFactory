#!/usr/bin/env python3
"""ref_coupled_sim.py (V1.2.2) — answers re-audit Carbon §3 ("the simulator never ran dfref.outbox").

The protocol model of protocol_sim_v12.py is driven through the REAL reference code: every outcome of a
seat writes its slot with dfref.outbox.set_slot (contract §4.1.4) and every abandoned WORK turn is
decided by dfref.outbox.hook_decision (contract §7.3), on a real $DF_STATE directory per run.

Variants of where the re-inject counter lives:
  ref-keyed   : dfref V1.2.2 — counters/<seat>.json per KEY (this release)
  slot-v1.2.1 : V1.2.1 as shipped — set_slot rewrote reinjects=0 on every wake
  slot-patch  : the auditors' drop-in patch — counter kept in the slot only while the slot KEY is unchanged
Usage: python3 sim/ref_coupled_sim.py [runs]"""
import os, shutil, sys, tempfile
from collections import Counter
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "ref", "lib")]
import protocol_sim_v12 as P
from dfref import outbox

SEATN = {"A": "lead-architect", "B": "core-builder", "V": "gate-verifier"}
SHM = "/dev/shm" if os.path.isdir("/dev/shm") else None


class RefCoupled(P.Sim):
    def __init__(self, seed, variant="ref-keyed", **kw):
        super().__init__(seed, **kw)
        self.variant, self.slot = variant, {}
        self.per_key = Counter()

    def begin(self, seat, m):
        res = super().begin(seat, m)
        if seat in SEATN:
            if res[0] == "WORK":
                key, mode = str(self.key(res[1])), "WORK_PENDING"
            else:
                key, mode = f"msg-{m['orig']}", ("SEND" if res[0] == "SEND" else "NO_REPLY")
            if self.variant == "ref-keyed":
                outbox.set_slot(SEATN[seat], key, mode)
            else:
                prev = self.slot.get(seat, {})
                keep = self.variant == "slot-patch" and prev.get("key") == key
                self.slot[seat] = {"key": key, "reinjects": prev.get("reinjects", 0) if keep else 0}
        return res

    def hook_nothing(self, seat, m, h):
        key = str(self.key(h))
        cap = P.REINJECT_CAP[seat]
        if self.variant == "ref-keyed":
            d = outbox.hook_decision(SEATN[seat], key, False, self._nr, cap)
        else:
            sl = self.slot.setdefault(seat, {"key": key, "reinjects": 0})
            if sl.get("key") != key:
                sl.update(key=key, reinjects=0)
            if self._nr and self.variant == "slot-v1.2.1":
                d = "SETTLE_NO_REPLY"                  # V1.2.1 `or no_reply_called`
            elif sl["reinjects"] < cap:
                sl["reinjects"] += 1
                d = "REINJECT"
            else:
                d = "EMERGENCY"
        if d == "REINJECT":
            self.per_key[(seat, key)] += 1
            self.ev["reinject"] += 1
            mm = dict(m)
            mm["id"] = self.msgs = self.msgs + 1
            self.q.append(mm)
        elif d == "EMERGENCY":
            self.ev["emergency"] += 1
            om = self.emergency(seat, m, h)
            if om:
                self.post(seat, om)
        else:
            self.ev["dropped"] += 1                     # SETTLE_NO_REPLY on a WORK turn: baton silently gone


def batch(N, variant, **kw):
    out, ev, over = Counter(), Counter(), 0
    for seed in range(N):
        d = tempfile.mkdtemp(dir=SHM, prefix="dfsim-")
        os.environ["DF_STATE"] = d
        try:
            s = RefCoupled(seed, variant=variant, **kw)
            out[s.run()] += 1
            ev.update(s.ev)
            over += any(n > P.REINJECT_CAP[k[0]] for k, n in s.per_key.items())
        finally:
            shutil.rmtree(d, ignore_errors=True)
    return dict(out), over, ev


SCEN = [("plain_pre @15%", dict(p_fault=.15, faults=["plain_pre"])),
        ("false_no_reply @15%", dict(p_fault=.15, faults=["false_no_reply"])),
        ("all faults + false_no_reply @25%", dict(p_fault=.25, faults=P.FAULTS + ["false_no_reply"])),
        ("builder stuck on WO-01 + dup @15%", dict(p_fault=.15, faults=["dup"], stuck=("B", "WO-01"), max_turns=1500)),
        ("verifier stuck on WO-01 + all @25%", dict(p_fault=.25, stuck=("V", "WO-01"), max_turns=1500))]

if __name__ == "__main__":
    N = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    print(f"runs per row: {N} | real dfref.outbox on a real $DF_STATE per run")
    for name, kw in SCEN:
        for v in ("slot-v1.2.1", "slot-patch", "ref-keyed"):
            o, over, ev = batch(N, v, **kw)
            print(f"[{name:36s}] {v:11s} {o} | runs with a KEY re-injected beyond its cap: {over} | "
                  f"emergency={ev['emergency']} dropped={ev['dropped']}")
