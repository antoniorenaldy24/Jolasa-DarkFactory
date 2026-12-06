"""Outbox slot + persistent confirmed set (contract §4.1, §7.3, §11.7 — V1.2.1).

outbox/<seat>.json        the CURRENT turn's slot only (mode SEND | NO_REPLY | WORK_PENDING), keyed by turn KEY
confirmed/<seat>.jsonl    append-only set of commit SHAs this seat has posted to their own route
A replay is allowed only for a commit that is NOT in the confirmed set (re-audit Neon V1.2-CRIT-01)."""
import os
from .atomic import write_json, read_json, append_line
from .paths import state_dir


def _slot(seat):
    return os.path.join(state_dir(), "outbox", f"{seat}.json")


def _conf(seat):
    return os.path.join(state_dir(), "confirmed", f"{seat}.jsonl")


def set_slot(seat, key, mode, to=None, message=None, commit=None):
    assert mode in ("SEND", "NO_REPLY", "WORK_PENDING")
    write_json(_slot(seat), {"key": key, "mode": mode, "to": to, "message": message, "commit": commit,
                             "confirmed": False, "reinjects": 0, "defers": 0})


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
    DEFER_WAIT | CONFIRMED | POST_SLOT | SETTLE_NO_REPLY | REINJECT | EMERGENCY."""
    if read_json(os.path.join(state_dir(), "defer", f"{seat}.json")):
        return "DEFER_WAIT"                     # step 1: a deferred job owns this turn; no re-inject counted
    s = get_slot(seat)
    if s is None or s.get("key") != turn_key:  # a stale slot from another KEY is never posted
        s = {"key": turn_key, "mode": "WORK_PENDING", "to": None, "message": None, "commit": None,
             "confirmed": False, "reinjects": 0, "defers": 0}
        write_json(_slot(seat), s)
    if sent_ok:
        return "CONFIRMED"
    if s["mode"] == "SEND":
        return "POST_SLOT"
    if s["mode"] == "NO_REPLY" or no_reply_called:
        return "SETTLE_NO_REPLY"
    if s.get("reinjects", 0) < cap:
        s["reinjects"] = s.get("reinjects", 0) + 1
        write_json(_slot(seat), s)
        return "REINJECT"
    return "EMERGENCY"
