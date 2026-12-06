#!/usr/bin/env python3
"""protocol_sim_v11.py — model check of the V1.1 protocol as implemented by bin/turn (not by prompt).

Differences from the V1 simulator (fixes for the auditors' HIGH-03 / HIGH-07 findings):
  * faults are injected on EVERY outbound path (work, replay, forward, nudge, PROTOCOL);
  * multi-stage runs (default 4 stages), stage-namespaced plan/review state;
  * re-slice 1 -> 1..3 WOs, ledger-change interventions route through WRITE_TESTS first;
  * plan state is read from committed HEAD only (a mid-turn crash leaves no visible state);
  * safety invariants are CHECKED, not assumed: exactly one terminal KEY per stage, DONE only
    with every WO ACCEPTED, no WO id derived from DONE/BLOCKED (zombies), no livelock.
Usage: python3 protocol_sim_v11.py [runs]
"""
import hashlib
import random
import sys
from collections import Counter

ROUTE = {"WRITE_TESTS": "V", "VERIFY": "V", "BUILD": "B", "REPAIR": "B", "TESTS_READY": "A",
         "ACCEPTED": "A", "ESCALATE": "A", "BLOCKED": "A", "STAGE_DONE": "H", "STAGE_BLOCKED": "H"}
FAULTS = ["dup", "crash_pre", "crash_post", "plain_post", "plain_pre", "misroute", "double"]


class Sim:
    def __init__(self, seed, stages=4, wo_range=(5, 10), p_fault=0.1, faults=FAULTS, p_pass=0.65,
                 p_block=0.05, p_same_tree=0.1, n_sigs=4, p_ledger_fix=0.4, cap_mode="2W",
                 interv_cap="W", max_turns=3000):
        self.r = random.Random(seed)
        self.stages, self.wo_range = stages, wo_range
        self.p_fault, self.faults = p_fault, list(faults)
        self.p_pass, self.p_block, self.p_same_tree, self.n_sigs = p_pass, p_block, p_same_tree, n_sigs
        self.p_ledger_fix, self.cap_mode, self.interv_cap = p_ledger_fix, cap_mode, interv_cap
        self.max_turns = max_turns
        self.commits = []
        self.plan = {}          # stage -> committed plan state
        self.review = {}        # stage -> committed review state
        self.nudged = set()     # local (outside repo) nudge memory per seat
        self.turns = self.msgs = 0
        self.q = [self.msg("A", "H", {"stage": 1, "action": "DISPATCH"})]
        self.human = []         # (stage, action, key)
        self.ev = Counter()

    # ---------- infra ----------
    def msg(self, to, frm, hdr, tag=None, bad=False):
        self.msgs += 1
        return {"to": to, "frm": frm, "hdr": dict(hdr) if hdr else None, "tag": tag, "bad": bad,
                "id": self.msgs}

    @staticmethod
    def key(h):
        return (h["stage"], h["wo"], h["k"], h["action"])

    def answered(self, key):
        return next((c for c in self.commits if c["key"] == key), None)

    def last_commit(self, author):
        return next((c for c in reversed(self.commits) if c["author"] == author), None)

    def head(self):
        return self.commits[-1]["sha"] if self.commits else "c-1"

    def cap(self, n_wo):
        return {"6": 6, "2W": max(6, 2 * n_wo), "1.5W": max(6, -(-3 * n_wo // 2))}[self.cap_mode]

    # ---------- delivery with fault injection on every send ----------
    def deliver(self, seat, m, out, fault, commit_made):
        """out=None means band_no_reply."""
        if fault == "silent":
            return                                    # turn ends with no message at all
        if fault == "crash_post" or (fault == "crash_pre" and not commit_made):
            self.q.append(m)                          # unsettled -> redelivery of inbound
            return
        if out is None:
            if fault in ("plain_post", "plain_pre", "double"):
                self.send_bad(seat, m["frm"])         # narration after a no_reply
            return
        if fault in ("plain_post", "plain_pre"):
            self.send_bad(seat, m["frm"])
            return
        to = out.pop("_to")
        tag = out.pop("_tag", None)
        if fault == "misroute":
            to = self.r.choice([s for s in "ABV" if s not in (seat, to)] or ["A"])
        self.send(seat, to, out, tag)
        if fault == "double":
            self.send_bad(seat, m["frm"])
        if fault == "dup":
            self.q.append(dict(m))

    def send(self, frm, to, hdr, tag=None):
        if to == "H":
            if frm != "A":                            # only the architect may mention the human
                to = "A"
            else:
                self.human.append((hdr["stage"], hdr["action"], self.key(hdr)))
                return
        self.q.append(self.msg(to, frm, hdr, tag))

    def send_bad(self, frm, to):
        if to == "H":
            self.human.append((None, "NARRATION", None))
            return
        self.q.append(self.msg(to, frm, None, bad=True))

    # ---------- bin/turn begin (intake) ----------
    def turn(self, m):
        self.turns += 1
        seat = m["to"]
        fault = self.r.choice(self.faults) if self.r.random() < self.p_fault else None
        if fault == "crash_pre":
            self.q.append(m)
            return
        if fault == "plain_pre":
            self.send_bad(seat, m["frm"])
            return
        if m["frm"] == "H":                           # stage dispatch
            n = m["hdr"]["stage"]
            h = {"stage": n, "wo": "PLAN", "k": 1, "action": "DISPATCH"}
            c = self.answered(self.key(h))
            if c:
                out = self.replay(c, m) if c["in_tag"] == m["tag"] else None
                return self.deliver(seat, m, out, fault, False)
            return self.work(seat, m, h, fault)
        h = m["hdr"]
        recovered = False
        if m["bad"] or h is None or not any(c["sha"] == h.get("sha") for c in self.commits):
            h, action = self.malformed(seat, m)
            if action == "NO_REPLY":
                self.ev["narration_absorbed"] += 1
                return self.deliver(seat, m, None, fault, False)
            if action == "NUDGE":
                self.ev["nudge"] += 1
                return self.deliver(seat, m, h, fault, False)
            if action == "PROTOCOL":
                return self.protocol(seat, m, fault)
            recovered = True                          # RECOVER: baton addressed to this seat
        k = self.key(h)
        c = self.answered(k)
        if c:                                         # P1 / P2
            out = self.replay(c, m) if (c["author"] == seat and c["in_tag"] == m["tag"] and not recovered) else None
            self.ev["replay" if out else "absorbed"] += 1
            return self.deliver(seat, m, out, fault, False)
        st = self.plan.get(h["stage"])
        terminal_note = h["action"] in ("STAGE_DONE", "STAGE_BLOCKED") and st and h["wo"] == st["current"]
        if terminal_note:
            out = dict(h, _to="H" if seat == "A" else "A", _tag=m["tag"])
            return self.deliver(seat, m, out, fault, False)
        if st is None or st["status"] != "OPEN":      # terminal guard
            self.ev["terminal_guard"] += 1
            return self.deliver(seat, m, None, fault, False)
        if h["wo"] != st["current"]:                  # stale (HEAD state)
            self.ev["stale"] += 1
            return self.deliver(seat, m, None, fault, False)
        if ROUTE[h["action"]] != seat:                # forward
            self.ev["forward"] += 1
            out = dict(h, _to=ROUTE[h["action"]], _tag=m["tag"])
            return self.deliver(seat, m, out, fault, False)
        return self.work(seat, m, h, fault)

    def replay(self, c, m):
        return dict(c["out"], sha=c["sha"], _to=ROUTE[c["out"]["action"]], _tag="R" + self.head())

    def malformed(self, seat, m):
        """Header unusable: locate THE baton deterministically from git (latest unanswered handoff
        for `current`). Nudge it to its route once per (seat, KEY); a second loss -> PROTOCOL."""
        stage = max(self.plan) if self.plan else 1
        st = self.plan.get(stage)
        if not st:
            return None, "NO_REPLY"
        baton = None
        for c in reversed(self.commits):
            o = c["out"]
            if o and o["stage"] == stage and o["wo"] == st["current"]:
                if o["action"] in ("STAGE_DONE", "STAGE_BLOCKED") or not self.answered(self.key(o)):
                    baton = c
                break
        if baton is None:
            return None, "NO_REPLY"                   # nothing pending: trailing narration
        to = ROUTE[baton["out"]["action"]]
        if to == "H":
            to = "H" if seat == "A" else "A"
        if to == seat:
            return dict(baton["out"], sha=baton["sha"]), "RECOVER"
        nk = (seat, self.key(baton["out"]))
        if nk not in self.nudged:
            self.nudged.add(nk)
            return dict(baton["out"], sha=baton["sha"], _to=to, _tag="N" + self.head()), "NUDGE"
        return None, ("PROTOCOL" if st["status"] == "OPEN" else "NO_REPLY")

    def protocol(self, seat, m, fault):
        self.ev["protocol"] += 1
        stage = max(self.plan)
        st = self.plan[stage]
        if st["status"] != "OPEN":
            return self.deliver(seat, m, None, fault, False)
        h = {"stage": stage, "wo": "PROTO-%d" % m["id"], "k": 1, "action": "PROTOCOL"}
        c = self.answered(self.key(h))
        if c:
            return self.deliver(seat, m, self.replay(c, m) if c["in_tag"] == m["tag"] else None, fault, False)
        if seat == "A":
            return self.work(seat, m, dict(h, reason="PROTOCOL"), fault)
        act = "BLOCKED" if seat == "B" else "ESCALATE"
        out = {"stage": stage, "wo": st["current"], "k": 1, "action": act, "reason": "PROTOCOL"}
        sha = "c%d" % len(self.commits)                # PROTOCOL escalations are committed too
        self.commits.append({"sha": sha, "author": seat, "key": self.key(h), "out": out, "in_tag": m["tag"], "tree": None})
        return self.deliver(seat, m, dict(out, sha=sha, _to="A"), fault, True)

    # ---------- seat work + bin/turn commit (atomic) ----------
    def work(self, seat, m, h, fault):
        if seat == "A":
            out, newplan = self.arch(h)
            commit = ("plan", h["stage"], newplan)
        elif seat == "B":
            out = self.build(h)
            commit = None
        else:
            out, newrev = self.verify(h)
            commit = ("review", h["stage"], newrev)
        if fault == "silent":
            pass
        sha = "c%d" % len(self.commits)
        self.commits.append({"sha": sha, "author": seat, "key": self.key(h), "out": out,
                             "in_tag": m["tag"], "tree": out.pop("_tree", None)})
        if commit:
            (self.plan if commit[0] == "plan" else self.review)[commit[1]] = commit[2]
        if fault == "silent":
            return
        out = dict(out, sha=sha, _to=ROUTE[out["action"]])
        self.deliver(seat, m, out, fault, True)

    def arch(self, h):
        n, a = h["stage"], h["action"]
        if a == "DISPATCH":
            w = self.r.randint(*self.wo_range)
            st = {"status": "OPEN", "current": "TESTS", "interventions": 0, "order": ["WO-%02d" % i for i in range(1, w + 1)],
                  "wo": {}, "n_wo": w, "tests": 0}
            st["wo"] = {x: "PENDING" for x in st["order"]}
            self.review[n] = {"repairs": 0, "cap": self.cap(w), "rej": set(), "sig": {}, "tests_ver": 0}
            return {"stage": n, "wo": "TESTS", "k": 1, "action": "WRITE_TESTS"}, st
        st = {**self.plan[n], "wo": dict(self.plan[n]["wo"]), "order": list(self.plan[n]["order"])}
        if a == "TESTS_READY":
            return self.next_build(n, st)
        if a == "ACCEPTED":
            st["wo"][h["wo"]] = "ACCEPTED"
            return self.next_build(n, st)
        reason = h.get("reason", "PROTOCOL")
        icap = max(5, st["n_wo"]) if self.interv_cap == "W" else self.interv_cap
        if reason == "INFRA" or st["interventions"] >= icap:
            st["status"], st["current"] = "BLOCKED", "BLOCKED"
            self.ev["blocked_" + ("INFRA" if reason == "INFRA" else "interventions")] += 1
            return {"stage": n, "wo": "BLOCKED", "k": 1, "action": "STAGE_BLOCKED"}, st
        st["interventions"] += 1
        self.ev["intervention_" + reason] += 1
        cur = st["current"]
        i = st["interventions"]
        if cur.startswith("TESTS"):
            st["current"] = "TESTS.r%d" % i
            return {"stage": n, "wo": st["current"], "k": 1, "action": "WRITE_TESTS"}, st
        parts = self.r.randint(1, 3) if reason in ("ATTEMPTS", "SIGNATURE", "TREE", "REPAIR_CAP", "NO_PROGRESS", "REFLECTIONS") else 1
        base = cur.split(".r")[0]
        kids = ["%s.r%d%s" % (base, i, "abc"[j]) for j in range(parts)]
        st["wo"][cur] = "SUPERSEDED"
        pos = st["order"].index(cur)
        st["order"][pos + 1:pos + 1] = kids
        for kd in kids:
            st["wo"][kd] = "PENDING"
        if self.r.random() < self.p_ledger_fix:   # ledger changed -> tests first
            st["current"] = "TESTS.r%d" % i
            return {"stage": n, "wo": st["current"], "k": 1, "action": "WRITE_TESTS"}, st
        return self.next_build(n, st)

    def next_build(self, n, st):
        nxt = next((x for x in st["order"] if st["wo"][x] == "PENDING"), None)
        if nxt is None:
            assert all(v in ("ACCEPTED", "SUPERSEDED") for v in st["wo"].values())
            st["status"], st["current"] = "DONE", "DONE"
            return {"stage": n, "wo": "DONE", "k": 1, "action": "STAGE_DONE"}, st
        st["wo"][nxt] = "IN_PROGRESS"
        st["current"] = nxt
        return {"stage": n, "wo": nxt, "k": 1, "action": "BUILD"}, st

    def build(self, h):
        if self.r.random() < self.p_block:
            return {**{x: h[x] for x in ("stage", "wo", "k")}, "action": "BLOCKED", "reason": "NO_PROGRESS"}
        last = self.last_commit("B")
        same = last and last.get("tree") and self.r.random() < self.p_same_tree
        tree = last["tree"] if same else "t%d" % len(self.commits)
        return {**{x: h[x] for x in ("stage", "wo", "k")}, "action": "VERIFY", "_tree": tree}

    def verify(self, h):
        n = h["stage"]
        rv = {**self.review[n], "rej": set(self.review[n]["rej"]), "sig": dict(self.review[n]["sig"])}
        if h["action"] == "WRITE_TESTS":
            rv["tests_ver"] += 1
            return {"stage": n, "wo": h["wo"], "k": h["k"], "action": "TESTS_READY"}, rv
        wo, k = h["wo"], h["k"]
        tree = next(c for c in self.commits if c["sha"] == h["sha"])["tree"]
        pair = (tree, rv["tests_ver"])
        base = {"stage": n, "wo": wo, "k": k}
        if pair in rv["rej"]:
            return {**base, "action": "ESCALATE", "reason": "TREE"}, rv
        if self.r.random() < self.p_pass:
            return {**base, "action": "ACCEPTED"}, rv
        sig = "s%d" % self.r.randrange(self.n_sigs)
        prev = rv["sig"].get(wo)
        rv["sig"][wo] = sig
        rv["rej"].add(pair)
        if k >= 3:
            return {**base, "action": "ESCALATE", "reason": "ATTEMPTS"}, rv
        if prev == sig:
            return {**base, "action": "ESCALATE", "reason": "SIGNATURE"}, rv
        if rv["repairs"] >= rv["cap"]:
            return {**base, "action": "ESCALATE", "reason": "REPAIR_CAP"}, rv
        rv["repairs"] += 1
        return {"stage": n, "wo": wo, "k": k + 1, "action": "REPAIR"}, rv

    # ---------- run + invariants ----------
    def run(self):
        while self.turns < self.max_turns:
            if not self.q:
                last = max(self.plan) if self.plan else 0
                st = self.plan.get(last)
                if st and st["status"] == "DONE" and last < self.stages:
                    self.q.append(self.msg("A", "H", {"stage": last + 1, "action": "DISPATCH"}))
                    continue
                break
            self.turn(self.q.pop(self.r.randrange(len(self.q))))
        return self.verdict()

    def verdict(self):
        bad = []
        for n in self.plan:
            keys = {k for (s, a, k) in self.human if s == n and a in ("STAGE_DONE", "STAGE_BLOCKED")}
            acts = {k[3] for k in keys}
            if len(acts) > 1:
                bad.append("done_and_blocked")
            if any(w.startswith(("DONE", "BLOCKED", "PROTO")) for w in self.plan[n]["wo"]):
                bad.append("zombie")
            if self.plan[n]["status"] == "DONE" and any(v not in ("ACCEPTED", "SUPERSEDED") for v in self.plan[n]["wo"].values()):
                bad.append("done_unaccepted")
        if bad:
            self.ev.update(bad)
            return "CORRUPT"
        if self.turns >= self.max_turns:
            return "LIVELOCK"
        last = max(self.plan) if self.plan else 0
        st = self.plan.get(last)
        notified = {(s, a) for (s, a, _) in self.human}
        if st and st["status"] == "DONE" and last == self.stages and (last, "STAGE_DONE") in notified:
            return "ALL_DONE"
        if st and st["status"] == "BLOCKED" and (last, "STAGE_BLOCKED") in notified:
            return "BLOCKED"
        if st and st["status"] in ("DONE", "BLOCKED"):
            return "TERMINAL_UNNOTIFIED"
        return "DEADLOCK"


def batch(N, **kw):
    out, ev, turns = Counter(), Counter(), []
    for seed in range(N):
        s = Sim(seed, **kw)
        o = s.run()
        if o == "DEADLOCK" and s.human and s.human[-1][1] == "NARRATION" and (
                not s.commits or s.commits[-1]["key"][1] == "PLAN"):
            o = "DEADLOCK_dispatch_turn"              # R1: dispatch turn's fallback reached the human
        out[o] += 1
        ev.update(s.ev)
        turns.append(s.turns)
    return out, ev, max(turns), sum(turns) / N


if __name__ == "__main__":
    N = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    print(f"runs per scenario: {N} | 4 stages, 5-10 WOs/stage, p_pass=0.65, re-slice 1->1..3")
    sc = [("no faults", dict(p_fault=0.0))]
    for f in FAULTS:
        sc.append((f"only {f} @15%", dict(p_fault=0.15, faults=[f])))
    sc += [("all @10%", dict(p_fault=0.10)), ("all @25%", dict(p_fault=0.25)),
           ("silent @2%", dict(p_fault=0.02, faults=["silent"]))]
    for name, kw in sc:
        o, ev, tmax, tavg = batch(N, **kw)
        print(f"[{name}] {dict(o)} turns avg/max={tavg:.0f}/{tmax}")
        print("    ", {k: v for k, v in sorted(ev.items()) if k in ("zombie", "done_and_blocked", "done_unaccepted", "nudge", "protocol", "narration_absorbed", "terminal_guard")})
