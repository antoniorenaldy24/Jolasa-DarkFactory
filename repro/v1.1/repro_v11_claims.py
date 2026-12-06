"""Reproduce the two re-audit claims against the V1.1 model:
(1) the V1.1 contract §7.3 hook as written (fallback off, 1x re-inject per inbound, outbox only on commit)
(2) duplicate terminal messages to the human hidden by the set() in verdict()."""
import sys
from collections import Counter
sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
import protocol_sim_v11 as P

class ContractHook(P.Sim):
    def __init__(s, *a, **k):
        super().__init__(*a, **k); s.reinjected = set()
    def _hook_nosend(s, seat, m):
        key = (seat, m.get("orig", m["id"]))
        if key in s.reinjected:
            s.ev["dropped"] += 1; return
        s.reinjected.add(key)
        mm = dict(m); mm["orig"] = m.get("orig", m["id"]); s.q.append(mm)
    def turn(s, m):
        # plain_pre must be intercepted before the base turn handles it
        s._cur = m
        return super().turn(m)
    def send_bad(s, frm, to):
        # only reached from the plain_pre branch of turn(): fallback off, so nothing is posted;
        # the hook finds no outbox and re-injects once, then drops
        s._hook_nosend(s._cur["to"], s._cur)
    def deliver(s, seat, m, out, fault, commit_made):
        if fault in ("plain_post", "plain_pre"):
            if commit_made and out is not None:          # outbox exists -> hook sends it
                return super().deliver(seat, m, out, None, commit_made)
            return s._hook_nosend(seat, m)               # no outbox -> re-inject once, then drop
        if fault == "double":
            fault = None                                  # narration not posted
        return super().deliver(seat, m, out, fault, commit_made)

def term_dups(s):
    c = Counter((st, a) for (st, a, k) in s.human if a in ("STAGE_DONE", "STAGE_BLOCKED"))
    return max(c.values()) if c else 0

def batch(cls, N, **kw):
    out, dup_runs, maxdup = Counter(), 0, 0
    for seed in range(N):
        s = cls(seed, **kw); o = s.run(); out[o] += 1
        d = term_dups(s); maxdup = max(maxdup, d); dup_runs += d > 1
    return dict(out), dup_runs, maxdup

if __name__ == "__main__":
    N = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    print("(2) duplicate terminal messages to the human in the V1.1 model (set() hid them):")
    for name, kw in [("no faults", dict(p_fault=0)), ("dup@15%", dict(p_fault=.15, faults=["dup"])), ("all@25%", dict(p_fault=.25))]:
        o, d, mx = batch(P.Sim, N, **kw)
        print(f"   V1.1 {name:10s} runs with >1 terminal msg per stage: {d}/{N} (max copies {mx})")
    print("(1) V1.1 contract §7.3 hook as written (fallback off, re-inject once, outbox only on commit):")
    for name, kw in [("plain_pre@15%", dict(p_fault=.15, faults=["plain_pre"])), ("all@10%", dict(p_fault=.10)), ("all@25%", dict(p_fault=.25))]:
        o, d, mx = batch(ContractHook, N, **kw)
        print(f"   {name:14s} {o}")
