"""Reference gate verdict/ROUTE decision (contract §9.3) including the V1.2 mutation rules.
State that changes inside one VERIFY turn lives in $DF_STATE/mutants/<KEY>.json (gate-owned)."""
import json, os
from .paths import state_dir


def route_reject(k, signature, prev_sig, n_failed, prev_n_failed, repairs_sent, cap):
    if k >= 3:
        return "ESCALATE", "ATTEMPTS"
    if prev_sig is not None and signature == prev_sig and not (prev_n_failed is not None and n_failed < prev_n_failed):
        return "ESCALATE", "SIGNATURE"
    if repairs_sent >= cap:
        return "ESCALATE", "REPAIR_CAP"
    return "REPAIR", "NONE"


def mutation_decision(key, tests_sha, requests_seen, killed, path=None):
    """killed: {"M1": bool|None, "M2": ..., "M3": ...} (None = not applicable / INVALID).
    Returns (verdict, route, reason, mutation_flag)."""
    path = path or os.path.join(state_dir(), "mutants", key.replace("/", "_") + ".json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rec = json.load(open(path)) if os.path.exists(path) else {"survivals": 0, "tests": []}
    if requests_seen == 0:
        return "WEAK_TESTS", "ESCALATE", "WEAK_TESTS", "no-traffic"
    survivors = [m for m, v in killed.items() if v is False]
    if not survivors:
        return "ACCEPT", "ACCEPTED", "NONE", "ok"
    if rec["survivals"] >= 1 and rec["tests"] and rec["tests"][-1] == tests_sha:
        return "MUTANT_SURVIVED", "NONE", "NONE", "tests-unchanged"   # not counted: strengthen first
    rec["survivals"] += 1
    rec["tests"].append(tests_sha)
    json.dump(rec, open(path, "w"))
    if rec["survivals"] == 1:
        return "MUTANT_SURVIVED", "NONE", "NONE", "first"
    if "M1" in survivors:
        return "WEAK_TESTS", "ESCALATE", "WEAK_TESTS", "m1-survived"
    return "ACCEPT", "ACCEPTED", "NONE", "weak"
