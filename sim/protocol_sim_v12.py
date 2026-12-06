#!/usr/bin/env python3
"""protocol_sim_v12.py (rev V1.2.2) — model check of the V1.2 protocol (bin/turn + adapter hooks).

What changed against protocol_sim_v11.py (each item answers a re-audit finding):
  * The adapter's pre-turn hook runs `bin/turn begin` before the model is woken. NO_REPLY and
    SEND outcomes (replay, forward, nudge, terminal note, PROTOCOL escalation, AUTO cases) are
    settled by the adapter; the model is woken only for OUTCOME: WORK.
  * AUTO cases: the lead's TESTS_READY, ACCEPTED, PROTOCOL, WEAK_TESTS and budget/INFRA
    escalations are mechanical and are committed inside `bin/turn begin`.
  * Outbox written for EVERY SEND; a KEY whose outbox is confirmed posted is never re-sent
    (this removes duplicate terminal messages to the human).
  * Post-turn hook faithful to contract §7.3 of V1.2: posts an unsent outbox, corrects a
    garbled/misrouted send, re-injects a turn that produced nothing at most CAP times
    (2 for builder/verifier, 3 for the lead), then runs a deterministic EMERGENCY commit.
    There is no unbounded retry anywhere in this model (the V1.1 variants.py shortcut is gone).
  * Faults: dup, crash_pre, crash_post (process level, any turn); plain_post, plain_pre,
    misroute, double, garbled, silent (model level, WORK turns only).
  * Invariants counted with Counter, not set: exactly one terminal message per stage to the
    human, DONE only when every WO is ACCEPTED/SUPERSEDED, no zombie WO ids.
Usage: python3 protocol_sim_v12.py [runs]
"""
import random
import sys
from collections import Counter

ROUTE = {"WRITE_TESTS": "V", "VERIFY": "V", "BUILD": "B", "REPAIR": "B", "TESTS_READY": "A",
         "ACCEPTED": "A", "ESCALATE": "A", "BLOCKED": "A", "STAGE_DONE": "H", "STAGE_BLOCKED": "H"}
INFRA_FAULTS = {"dup", "crash_pre", "crash_post"}
MODEL_FAULTS = {"plain_post", "plain_pre", "misroute", "double", "garbled", "silent", "false_no_reply"}
FAULTS = ["dup", "crash_pre", "crash_post", "plain_post", "plain_pre", "misroute", "double", "garbled", "silent"]
AUTO_A = {"TESTS_READY", "ACCEPTED"}
REINJECT_CAP = {"A": 3, "B": 2, "V": 2}


class Sim:
    def __init__(self, seed, stages=4, wo_range=(5, 10), p_fault=0.1, faults=FAULTS, p_pass=0.65,
                 p_block=0.05, p_same_tree=0.1, n_sigs=4, p_ledger_fix=0.4, p_weak=0.03,
                 prerun=True, p_defer=0.0, stuck=None, max_turns=4000):
        self.r = random.Random(seed)
        self.stages, self.wo_range = stages, wo_range
        self.p_fault, self.faults = p_fault, list(faults)
        self.p_pass, self.p_block, self.p_same_tree, self.n_sigs = p_pass, p_block, p_same_tree, n_sigs
        self.p_ledger_fix, self.p_weak, self.prerun, self.max_turns = p_ledger_fix, p_weak, prerun, max_turns
        self.p_defer, self.stuck, self._nr = p_defer, stuck, False
        self.commits, self.plan, self.review = [], {}, {}
        # confirmed = $DF_STATE/confirmed/<seat>.jsonl: an append-only, persistent set of posted commits
        # (V1.2.1; the single-slot outbox of V1.2 §11.7 forgot older confirmations — see repro/)
        self.nudged, self.confirmed = set(), set()
        self.defers = Counter()
        self.reinj = Counter()
        self.turns = self.msgs = 0
        self.human = []                                 # (stage, action, key) — every message counted
        self.ev = Counter()
        self.q = [self.msg("A", "H", {"stage": 1, "action": "DISPATCH"})]

    # ---------- helpers ----------
    def msg(self, to, frm, hdr, tag=None, bad=False, orig=None):
        self.msgs += 1
        return {"to": to, "frm": frm, "hdr": dict(hdr) if hdr else None, "tag": tag, "bad": bad,
                "id": self.msgs, "orig": orig or self.msgs}

    @staticmethod
    def key(h):
        return (h["stage"], h["wo"], h["k"], h["action"])

    def answered(self, key):
        return next((c for c in self.commits if c["key"] == key), None)

    def head(self):
        return self.commits[-1]["sha"] if self.commits else "c-1"

    def commit(self, seat, key, out, tag, tree=None):
        sha = "c%d" % len(self.commits)
        self.commits.append({"sha": sha, "author": seat, "key": key, "out": out, "in_tag": tag, "tree": tree})
        return sha

    def outmsg(self, c, via=None):
        o = dict(c["out"], sha=c["sha"])
        return {"hdr": o, "to": ROUTE[o["action"]], "tag": via, "sha": c["sha"]}

    # ---------- posting (adapter / model) ----------
    def post(self, frm, om, to=None, confirm=True):
        to = to or om["to"]
        hdr = om["hdr"]
        # an outbox is confirmed only by its own seat posting it to its own route (a nudge or a
        # terminal note relayed by another seat does not confirm the author's outbox)
        c = next((c for c in self.commits if c["sha"] == om["sha"]), None)
        confirm = confirm and c is not None and c["author"] == frm and to == om["to"]
        if to == "H":
            if frm != "A":
                to = "A"
            else:
                self.human.append((hdr["stage"], hdr["action"], self.key(hdr)))
                if confirm:
                    self.confirmed.add(om["sha"])
                return
        self.q.append(self.msg(to, frm, hdr, om["tag"]))
        if confirm:
            self.confirmed.add(om["sha"])

    def post_bad(self, frm, to):
        if to == "H":
            to = "A"                                   # garbage never reaches the human: only A may mention it
        self.q.append(self.msg(to, frm, None, bad=True))

    # ---------- bin/turn begin ----------
    def begin(self, seat, m):
        """Returns ("NO_REPLY",) | ("SEND", outmsg) | ("WORK", hdr)."""
        if m["frm"] == "H":
            n = m["hdr"]["stage"]
            h = {"stage": n, "wo": "PLAN", "k": 1, "action": "DISPATCH"}
            c = self.answered(self.key(h))
            if c:
                return self.replay_or_absorb(c)
            return ("WORK", h)
        h = m["hdr"]
        if m["bad"] or h is None or not any(c["sha"] == h.get("sha") for c in self.commits):
            res = self.malformed(seat, m)
            if res[0] != "RECOVER":
                return res
            h = res[1]
        c = self.answered(self.key(h))
        if c:
            return self.replay_or_absorb(c) if c["author"] == seat else ("NO_REPLY",)
        st = self.plan.get(h["stage"])
        if h["action"] in ("STAGE_DONE", "STAGE_BLOCKED") and st and h["wo"] == st["current"]:
            term = next(c for c in self.commits if c["out"] and c["out"]["stage"] == h["stage"]
                        and c["out"]["action"] == h["action"])
            if term["sha"] in self.confirmed:
                self.ev["terminal_absorbed"] += 1
                return ("NO_REPLY",)
            om = self.outmsg(term, "T")
            if seat != "A":
                om["to"] = "A"
            return ("SEND", om)
        if st is None or st["status"] != "OPEN":
            self.ev["terminal_guard"] += 1
            return ("NO_REPLY",)
        if h["wo"] != st["current"] or h["k"] < self.cur_attempt(h["stage"], st):
            self.ev["stale"] += 1
            return ("NO_REPLY",)
        if ROUTE[h["action"]] != seat:
            self.ev["forward"] += 1
            return ("SEND", {"hdr": dict(h), "to": ROUTE[h["action"]], "tag": "F" + self.head(), "sha": h["sha"],
                             "fwd": True})
        if seat == "A" and self.is_auto(h, st):
            return self.auto(h, m)
        return ("WORK", h)

    def cur_attempt(self, n, st):
        ks = [c["out"]["k"] for c in self.commits if c["out"] and c["out"]["stage"] == n
              and c["out"]["wo"] == st["current"] and c["out"]["action"] in ("REPAIR", "VERIFY", "BUILD")]
        return max(ks) if ks else 1

    def replay_or_absorb(self, c):
        if c["sha"] in self.confirmed or c["out"] is None:
            self.ev["absorbed"] += 1
            return ("NO_REPLY",)
        self.ev["replay"] += 1
        return ("SEND", self.outmsg(c, "R" + self.head()))

    def is_auto(self, h, st):
        if h["action"] in AUTO_A:
            return True
        if h["action"] in ("ESCALATE", "BLOCKED"):
            r = h.get("reason")
            # contract §5.4: PROTOCOL / WEAK_TESTS / INFRA, any escalation while current is TESTS*, or budget spent
            return r in ("PROTOCOL", "WEAK_TESTS", "INFRA") or st["current"].startswith("TESTS") \
                or st["interventions"] >= st["icap"]
        return False

    def auto(self, h, m):
        self.ev["auto"] += 1
        out, newplan = self.arch(h, mechanical=True)
        sha = self.commit("A", self.key(h), out, m["tag"])
        self.plan[h["stage"]] = newplan
        return ("SEND", self.outmsg(self.commits[-1]))

    def malformed(self, seat, m):
        if not self.plan:
            return ("NO_REPLY",)
        stage = max(self.plan)
        st = self.plan[stage]
        baton = None
        for c in reversed(self.commits):
            o = c["out"]
            if o and o["stage"] == stage and o["wo"] == st["current"]:
                if o["action"] in ("STAGE_DONE", "STAGE_BLOCKED"):
                    baton = None if c["sha"] in self.confirmed else c
                elif not self.answered(self.key(o)):
                    baton = c
                break
        if baton is None:
            self.ev["narration_absorbed"] += 1
            return ("NO_REPLY",)
        to = ROUTE[baton["out"]["action"]]
        if to == "H":
            to = "H" if seat == "A" else "A"
        if to == seat:
            return ("RECOVER", dict(baton["out"], sha=baton["sha"]))
        nk = (seat, self.key(baton["out"]))
        if nk not in self.nudged:
            self.nudged.add(nk)
            self.ev["nudge"] += 1
            om = self.outmsg(baton, "N" + self.head())
            om["to"] = to
            return ("SEND", om)
        if st["status"] != "OPEN":
            return ("NO_REPLY",)
        return self.protocol(seat, m, stage, st)

    def protocol(self, seat, m, stage, st):
        self.ev["protocol"] += 1
        h = {"stage": stage, "wo": "PROTO-%d" % m["orig"], "k": 1, "action": "PROTOCOL"}
        c = self.answered(self.key(h))
        if c:
            return self.replay_or_absorb(c)
        if seat == "A":
            out, newplan = self.arch(dict(h, reason="PROTOCOL"), mechanical=True)
            self.commit("A", self.key(h), out, "P")
            self.plan[stage] = newplan
            return ("SEND", self.outmsg(self.commits[-1]))
        act = "BLOCKED" if seat == "B" else "ESCALATE"
        out = {"stage": stage, "wo": st["current"], "k": self.cur_attempt(stage, st), "action": act, "reason": "PROTOCOL"}
        self.commit(seat, self.key(h), out, "P")
        return ("SEND", self.outmsg(self.commits[-1]))

    # ---------- turn ----------
    def turn(self, m):
        self.turns += 1
        seat = m["to"]
        fault = self.r.choice(self.faults) if self.r.random() < self.p_fault else None
        if fault == "crash_pre":                       # process died before anything: BAND redelivers
            self.q.append(m)
            return
        res = self.begin(seat, m)
        model_turn = res[0] == "WORK" or not self.prerun
        if res[0] != "WORK":
            if fault == "crash_post":
                self.q.append(m)                       # begin's commit (if any) persisted; send lost
                return
            if model_turn and fault in MODEL_FAULTS:
                self.ev["hook_corrected"] += 1          # outbox exists for SEND / NO_REPLY marker
            if res[0] == "SEND":
                om = res[1]
                if om.get("fwd"):
                    self.q.append(self.msg(om["to"], seat, om["hdr"], om["tag"]))
                else:
                    self.post(seat, om)
            if fault == "dup":
                self.q.append(dict(m))
            return
        h = res[1]
        if seat == "V" and h["action"] == "VERIFY" and self.defers[m["orig"]] < 3 and self.r.random() < self.p_defer:
            # bin/run printed OUTCOME: NO_REPLY + DEFERRED; the adapter's async poller re-injects the same
            # message when the gate job ends (not counted against the re-inject cap; max 3 defers per KEY)
            self.defers[m["orig"]] += 1
            self.ev["deferred"] += 1
            self.q.append(dict(m))
            return
        if self.stuck and seat == self.stuck[0] and h["stage"] == 1 and h["wo"].startswith(self.stuck[1]):
            fault = "plain_pre"                       # deterministic model failure on this WO (and its children)
        if fault in ("plain_pre", "silent", "false_no_reply"):
            self._nr = fault == "false_no_reply"      # model called band_no_reply instead of working (V1.2.2)
            return self.hook_nothing(seat, m, h)
        om = self.work(seat, m, h)
        if fault == "crash_post":
            self.q.append(m)
            return
        if fault == "plain_post":
            self.ev["hook_posted"] += 1
            self.post(seat, om)
        elif fault == "misroute":
            wrong = self.r.choice([s for s in "ABV" if s not in (seat, om["to"])] or ["A"])
            self.post(seat, om, to=wrong, confirm=False)
            self.ev["hook_corrected"] += 1
            self.post(seat, om)
        elif fault == "garbled":
            self.post_bad(seat, om["to"])
            self.ev["hook_corrected"] += 1
            self.post(seat, om)
        elif fault == "double":
            self.post(seat, om)
            self.post_bad(seat, om["to"])
        else:
            self.post(seat, om)
        if fault == "dup":
            self.q.append(dict(m))

    def hook_nothing(self, seat, m, h):
        k = (seat, m["orig"])
        if self.reinj[k] < REINJECT_CAP[seat]:
            self.reinj[k] += 1
            self.ev["reinject"] += 1
            mm = dict(m)
            mm["id"] = self.msgs = self.msgs + 1
            self.q.append(mm)
            return
        self.ev["emergency"] += 1
        om = self.emergency(seat, m, h)
        if om:
            self.post(seat, om)

    def emergency(self, seat, m, h):
        if self.answered(self.key(h)):
            return None
        n = h["stage"]
        if seat == "B":
            out = {**{x: h[x] for x in ("stage", "wo", "k")}, "action": "BLOCKED", "reason": "NO_PROGRESS"}
        elif seat == "V":
            out = {**{x: h[x] for x in ("stage", "wo", "k")}, "action": "ESCALATE", "reason": "NO_PROGRESS"}
        elif h["action"] == "DISPATCH":
            self.plan[n] = {"status": "BLOCKED", "current": "BLOCKED", "wo": {}, "order": [], "interventions": 0,
                            "icap": 0, "n_wo": 0}
            out = {"stage": n, "wo": "BLOCKED", "k": 1, "action": "STAGE_BLOCKED", "reason": "INFRA"}
        else:
            out, newplan = self.arch(dict(h, reason="PROTOCOL"), mechanical=True)
            self.plan[n] = newplan
        self.commit(seat, self.key(h), out, m["tag"])
        return self.outmsg(self.commits[-1])

    # ---------- seat work (model) + bin/turn commit ----------
    def work(self, seat, m, h):
        tree = None
        if seat == "A":
            out, newplan = self.arch(h)
            self.plan[h["stage"]] = newplan
        elif seat == "B":
            out = self.build(h)
            tree = out.pop("_tree", None)
        else:
            out, newrev = self.verify(h)
            self.review[h["stage"]] = newrev
        self.commit(seat, self.key(h), out, m["tag"], tree)
        return self.outmsg(self.commits[-1])

    def arch(self, h, mechanical=False):
        n, a = h["stage"], h["action"]
        if a == "DISPATCH":
            w = self.r.randint(*self.wo_range)
            order = ["WO-%02d" % i for i in range(1, w + 1)]
            st = {"status": "OPEN", "current": "TESTS", "interventions": 0, "icap": max(5, w), "order": order,
                  "wo": {x: "PENDING" for x in order}, "n_wo": w}
            return {"stage": n, "wo": "TESTS", "k": 1, "action": "WRITE_TESTS"}, st
        st = {**self.plan[n], "wo": dict(self.plan[n]["wo"]), "order": list(self.plan[n]["order"])}
        if a == "TESTS_READY":
            return self.next_build(n, st)
        if a == "ACCEPTED":
            st["wo"][h["wo"]] = "ACCEPTED"
            return self.next_build(n, st)
        reason = h.get("reason", "PROTOCOL")
        if reason == "INFRA" or st["interventions"] >= st["icap"]:
            st["status"], st["current"] = "BLOCKED", "BLOCKED"
            self.ev["blocked_" + ("INFRA" if reason == "INFRA" else "interventions")] += 1
            return {"stage": n, "wo": "BLOCKED", "k": 1, "action": "STAGE_BLOCKED"}, st
        st["interventions"] += 1
        i = st["interventions"]
        self.ev["intervention_" + reason] += 1
        cur = st["current"]
        if cur.startswith("TESTS"):
            st["current"] = "TESTS.r%d" % i
            return {"stage": n, "wo": st["current"], "k": 1, "action": "WRITE_TESTS"}, st
        base = cur.split(".r")[0]
        if mechanical or reason in ("WEAK_TESTS",):
            parts = 1
        else:
            parts = self.r.randint(1, 3) if reason in ("ATTEMPTS", "SIGNATURE", "TREE", "REPAIR_CAP",
                                                       "NO_PROGRESS", "REFLECTIONS") else 1
        kids = ["%s.r%d%s" % (base, i, "abc"[j]) for j in range(parts)]
        st["wo"][cur] = "SUPERSEDED"
        pos = st["order"].index(cur)
        st["order"][pos + 1:pos + 1] = kids
        for kd in kids:
            st["wo"][kd] = "PENDING"
        retest = reason == "WEAK_TESTS" or (not mechanical and self.r.random() < self.p_ledger_fix)
        if retest:                                     # ledger clarified or --retest: tests first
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
        base = {x: h[x] for x in ("stage", "wo", "k")}
        if self.r.random() < self.p_block:
            return {**base, "action": "BLOCKED", "reason": self.r.choice(["NO_PROGRESS", "REFLECTIONS", "DISPUTE"])}
        last = next((c for c in reversed(self.commits) if c["author"] == "B" and c.get("tree")), None)
        same = last and self.r.random() < self.p_same_tree
        return {**base, "action": "VERIFY", "_tree": last["tree"] if same else "t%d" % len(self.commits)}

    def verify(self, h):
        n = h["stage"]
        if n not in self.review:                      # initialised by the first WRITE_TESTS (verifier-owned)
            w = self.plan[n]["n_wo"]
            self.review[n] = {"repairs": 0, "cap": max(6, 2 * w), "rej": set(), "sig": {}, "tests_ver": 0}
        rv = {**self.review[n], "rej": set(self.review[n]["rej"]), "sig": dict(self.review[n]["sig"])}
        if h["action"] == "WRITE_TESTS":
            rv["tests_ver"] += 1
            return {"stage": n, "wo": h["wo"], "k": h["k"], "action": "TESTS_READY"}, rv
        wo, k = h["wo"], h["k"]
        tree = next(c for c in self.commits if c["sha"] == h["sha"])["tree"]
        pair = (tree, rv["tests_ver"], wo)            # scope approximated by the WO id (gate uses the REQ-list hash)
        base = {"stage": n, "wo": wo, "k": k}
        if pair in rv["rej"]:
            return {**base, "action": "ESCALATE", "reason": "TREE"}, rv
        if self.r.random() < self.p_weak:
            return {**base, "action": "ESCALATE", "reason": "WEAK_TESTS"}, rv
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

    def terminal_counts(self):
        return Counter(s for (s, a, _) in self.human if a in ("STAGE_DONE", "STAGE_BLOCKED"))

    def verdict(self):
        bad = []
        for n, st in self.plan.items():
            acts = {a for (s, a, _) in self.human if s == n and a in ("STAGE_DONE", "STAGE_BLOCKED")}
            if len(acts) > 1:
                bad.append("done_and_blocked")
            if any(w.startswith(("DONE", "BLOCKED", "PROTO", "PLAN")) for w in st["wo"]):
                bad.append("zombie")
            if st["status"] == "DONE" and any(v not in ("ACCEPTED", "SUPERSEDED") for v in st["wo"].values()):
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
    out, ev, turns, dup_runs, maxcopies = Counter(), Counter(), [], 0, 0
    for seed in range(N):
        s = Sim(seed, **kw)
        o = s.run()
        out[o] += 1
        ev.update(s.ev)
        turns.append(s.turns)
        tc = s.terminal_counts()
        m = max(tc.values()) if tc else 0
        maxcopies = max(maxcopies, m)
        dup_runs += m > 1
    return out, ev, dup_runs, maxcopies, sum(turns) / N, max(turns)


SCENARIOS = [("no faults", dict(p_fault=0.0))] + \
    [(f"only {f} @15%", dict(p_fault=0.15, faults=[f])) for f in FAULTS] + \
    [("all @10%", dict(p_fault=0.10)), ("all @25%", dict(p_fault=0.25)), ("all @40%", dict(p_fault=0.40)),
     ("all @25%, no pre-run (model runs begin)", dict(p_fault=0.25, prerun=False)),
     ("all @25% + 30% of VERIFY turns deferred", dict(p_fault=0.25, p_defer=0.30))]

if __name__ == "__main__":
    N = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    print(f"runs per scenario: {N} | 4 stages, 5-10 WOs/stage, p_pass=0.65, re-slice 1->1..3, p_weak=0.03")
    for name, kw in SCENARIOS:
        o, ev, dups, mx, tavg, tmax = batch(N, **kw)
        print(f"[{name}] {dict(o)} | runs with >1 terminal msg/stage: {dups} (max {mx}) | turns avg/max={tavg:.0f}/{tmax}")
        print("     ", {k: v for k, v in sorted(ev.items()) if k in (
            "zombie", "done_and_blocked", "done_unaccepted", "nudge", "protocol", "reinject", "emergency",
            "auto", "replay", "hook_posted", "hook_corrected", "terminal_absorbed", "deferred")})
