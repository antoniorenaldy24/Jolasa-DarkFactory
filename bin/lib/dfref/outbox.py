"""Outbox slot + persistent confirmed set (contract §4.1, §7.3, §11.7 — V1.2.1).

outbox/<seat>.json        the CURRENT turn's slot only (mode SEND | NO_REPLY | WORK_PENDING), keyed by turn KEY
confirmed/<seat>.jsonl    append-only set of commit SHAs this seat has posted to their own route
counters/<seat>.json      per-KEY re-inject and defer counters (V1.2.2)
A replay is allowed only for a commit that is NOT in the confirmed set (re-audit Neon V1.2-CRIT-01)."""
from contextlib import contextmanager
import fcntl
import os
from .atomic import write_json, read_json, append_line
from .paths import state_dir


def _slot(seat):
    return os.path.join(state_dir(), "outbox", f"{seat}.json")


def _conf(seat):
    return os.path.join(state_dir(), "confirmed", f"{seat}.jsonl")


def _counters(seat):
    return os.path.join(state_dir(), "counters", f"{seat}.json")


def _counters_lock(seat):
    return _counters(seat) + ".lock"


@contextmanager
def _locked_counters(seat, exclusive=True):
    """V1.3.6 B2 T8 (A2-8.8 / A3-20): flock around counter read-modify-write and reads."""
    lp = _counters_lock(seat)
    os.makedirs(os.path.dirname(lp), exist_ok=True)
    with open(lp, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        try:
            yield
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def bump(seat, kind, key):
    """Per-KEY persistent counters ({kind: {key: n}}), independent of the slot. A slot is rewritten
    by every outcome of the seat, including stale/forward/nudge NO_REPLY turns that interleave with
    the re-injects of a stuck KEY; counters kept in the slot would be lost there (V1.2.2)."""
    with _locked_counters(seat, exclusive=True):
        d = read_json(_counters(seat), {}) or {}
        d.setdefault(kind, {})[key] = d.get(kind, {}).get(key, 0) + 1
        write_json(_counters(seat), d)
        return d[kind][key]


def count(seat, kind, key):
    with _locked_counters(seat, exclusive=False):
        return ((read_json(_counters(seat), {}) or {}).get(kind, {}) or {}).get(key, 0)


def reset(seat, kind, key):
    """V1.3.6 B1.1 FIX-5(a): reset a per-KEY counter to 0 (e.g., on re-VERIFY after TEST_DEFECT)."""
    with _locked_counters(seat, exclusive=True):
        d = read_json(_counters(seat), {}) or {}
        d.setdefault(kind, {})[key] = 0
        write_json(_counters(seat), d)


def set_slot(seat, key, mode, to=None, message=None, commit=None):
    """Write this turn's slot. Every wake of a seat consumes its defer marker (the job is re-attached
    by the model's next call). Re-inject/defer counters live in counters/<seat>.json per KEY, so
    rewriting the slot never resets them (V1.2.2, re-audit Carbon CRIT-01 / Neon M1)."""
    assert mode in ("SEND", "NO_REPLY", "WORK_PENDING")
    try:
        os.unlink(os.path.join(state_dir(), "defer", f"{seat}.json"))
    except FileNotFoundError:
        pass
    write_json(_slot(seat), {"key": key, "mode": mode, "to": to, "message": message, "commit": commit,
                             "confirmed": False})


def get_slot(seat):
    return read_json(_slot(seat))


def confirm(seat, commit):
    if commit and not is_confirmed(seat, commit):
        append_line(_conf(seat), commit)
    s = get_slot(seat)
    if s and s.get("commit") == commit:
        s["confirmed"] = True
        write_json(_slot(seat), s)


def is_confirmed(seat, commit):
    try:
        with open(_conf(seat), encoding="utf-8") as f:
            return any(l.strip() == commit for l in f)
    except FileNotFoundError:
        return False


def sweep(seats):
    """Adapter startup: slots in mode SEND whose commit is not confirmed must be posted now."""
    out = []
    for seat in seats:
        s = get_slot(seat)
        if s and s["mode"] == "SEND" and s.get("commit") and not is_confirmed(seat, s["commit"]):
            out.append((seat, s))
    return out


def hook_decision(seat, turn_key, sent_ok, no_reply_called, cap):
    """Post-turn decision (contract §7.3 order). Returns one of:
    DEFER_WAIT | CONFIRMED | POST_SLOT | SETTLE_NO_REPLY | REINJECT | EMERGENCY.
    no_reply_called is accepted for logging only; it never settles a WORK_PENDING turn."""
    if read_json(os.path.join(state_dir(), "defer", f"{seat}.json")):
        return "DEFER_WAIT"                     # step 1: a deferred job owns this turn; no re-inject counted
    s = get_slot(seat)
    if s is None or s.get("key") != turn_key:  # a stale slot from another KEY is never posted
        s = {"key": turn_key, "mode": "WORK_PENDING"}
    if sent_ok:
        return "CONFIRMED"
    if s["mode"] == "SEND":
        return "POST_SLOT"
    if s["mode"] == "NO_REPLY":
        return "SETTLE_NO_REPLY"
    # a band_no_reply the protocol did not ask for (slot WORK_PENDING, no defer marker) is a model
    # error, not a settlement: fall through to re-inject / emergency (V1.2.2, re-audit M2)
    if count(seat, "reinjects", turn_key) < cap:
        bump(seat, "reinjects", turn_key)
        return "REINJECT"
    return "EMERGENCY"
