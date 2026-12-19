"""End-of-day projections replayed from the durable accepted-request log."""
from __future__ import annotations

import copy
import json
import re
import threading

from catalog import advisory as create_advisory
from catalog import release as create_release
from exposures import fix_by, scan_changes
from revision_validation import validate_amendment, validate_withdrawal
from revisions import amend, withdraw
from validation import validate_advisory, validate_change, validate_release, validate_scan


class ReplayStore:
    """Replay changes only in memory; the original log is already durable."""

    def mutate(self, *_args, **_kwargs):
        return None


def _event(path: str, body: dict, status: int, seq: int):
    if status not in (200, 201):
        return None
    action = argument = None
    if path == "/releases":
        action = "release"
    elif path == "/advisories":
        action = "advisory"
    elif path == "/acceptances":
        action = "acceptances"
    else:
        match = re.fullmatch(r"/deployments/([^/]+)/(scans|changes)", path)
        if match:
            argument = match.group(1)
            action = match.group(2)
        else:
            match = re.fullmatch(r"/advisories/([^/]+)/(exploited|amendments|withdrawal)", path)
            if match:
                argument = match.group(1)
                action = match.group(2)
    if action is None:
        return None
    return {"day": body["day"], "action": action, "argument": argument, "seq": seq,
            "body": copy.deepcopy(body)}


def build_log(rows: list[dict]) -> tuple[list[dict], list[int]]:
    """Recover day-ordered transitions and the acceptance-ordered day log."""
    events, accepted = [], []
    for row in rows:
        if row["status"] not in (200, 201):
            continue
        try:
            body = json.loads(row["body"])
        except (TypeError, ValueError):
            continue
        if not isinstance(body, dict) or not isinstance(body.get("day"), int):
            continue
        seq = len(accepted)
        accepted.append(body["day"])
        event = _event(row["path"], body, row["status"], seq)
        if event is not None:
            events.append(event)
    events.sort(key=lambda event: (event["day"], event["seq"]))
    return events, accepted


def build_events(rows: list[dict]) -> list[dict]:
    """Compatibility wrapper for callers that need only domain transitions."""
    return build_log(rows)[0]


def record_event(events: list[dict], path: str, body: dict, status: int,
                 seq: int) -> dict | None:
    event = _event(path, body, status, seq)
    if event is not None:
        events.append(event)
        events.sort(key=lambda item: (item["day"], item["seq"]))
    return event


def _initial(state):
    deployments = []
    for row in state.deployments.values():
        setting = copy.deepcopy(row["settings"][0])
        deployments.append({"deployment_id": row["deployment_id"], "team_id": row["team_id"],
                            "criticality": setting["criticality"],
                            "windows": list(setting["windows"]), "packages": [],
                            "last_scan_day": None, "settings": [setting]})
    data = {"high_day": 0, "scan_floor": 0, "teams": [], "deployments": deployments,
            "callers": [], "token_history": [], "releases": [], "advisories": [],
            "exposures": [], "plans": [], "yanks": [], "freezes": [], "acceptances": [],
            "idempotency": []}
    projection = object.__new__(state.__class__)
    projection.store = ReplayStore()
    projection.lock = threading.RLock()
    projection._install(data)
    return projection


def _replay_scan(projection, deployment_id: str, body: dict) -> None:
    """Apply an already accepted scan without repeating its current-knowledge checks."""
    current = projection.require_deployment(deployment_id)
    updated = {**current, "packages": [dict(item) for item in body["packages"]],
               "last_scan_day": body["day"]}
    upserts, deletes = scan_changes(projection, updated, body["day"])
    projection.deployments[deployment_id] = updated
    for key in deletes:
        projection.exposures.pop(key, None)
    for row in upserts:
        projection.exposures[(row["deployment_id"], row["advisory_id"])] = row
    projection._committed(body["day"])


def _apply(projection, event: dict) -> None:
    action, body, argument = event["action"], event["body"], event["argument"]
    if action == "release":
        projection.release(validate_release(body))
    elif action == "advisory":
        projection.advisory(validate_advisory(body))
    elif action == "scans":
        _replay_scan(projection, argument, validate_scan(body))
    elif action == "changes":
        projection.change(argument, validate_change(body))
    elif action == "amendments":
        advisory = projection.require_advisory(argument)
        amend(projection, argument, validate_amendment(body, advisory["ecosystem"]))
    elif action == "withdrawal":
        withdraw(projection, argument, validate_withdrawal(body))
    elif action == "acceptances":
        projection.acceptances.append({"deployment_id": body["deployment_id"],
                                       "advisory_id": body["advisory_id"],
                                       "from": body["day"], "until": body["until"]})
        projection._committed(body["day"])
    else:
        # Late-knowledge overlays may already carry this flag on a cached projection.
        # Replaying an accepted event must not repeat the live duplicate/conflict checks.
        advisory = projection.require_advisory(argument)
        updated = {**advisory, "exploited_day": body.get("since", body["day"])}
        projection.advisories[argument] = updated
        projection._committed(body["day"])


def reconcile_current(state) -> None:
    """Rebuild current deployment/exposure state after an out-of-order scan."""
    projection = _initial(state)
    for event in state._events:
        _apply(projection, event)
    projection.high_day = state.high_day
    deployments = [row for deployment_id, row in projection.deployments.items()
                   if state.deployments.get(deployment_id) != row]
    upserts = [row for key, row in projection.exposures.items()
               if state.exposures.get(key) != row]
    deletes = [key for key in state.exposures if key not in projection.exposures]
    state.store.mutate(state.high_day, deployments=deployments, exposures=upserts,
                       remove_exposures=deletes)
    state.deployments = projection.deployments
    state.exposures = projection.exposures
    state._past = None


def _visible_events(state, known: int | None) -> list[dict]:
    if known is None:
        return state._events
    cutoff = next((index for index, accepted_day in enumerate(state._accepted_days)
                   if accepted_day > known), len(state._accepted_days))
    return [event for event in state._events if event["seq"] < cutoff]


def _late_exploits(projection, events: list[dict], day: int) -> None:
    """Apply visible late flags whose effective `since` is on or before the read day."""
    for event in events:
        if event["action"] != "exploited":
            continue
        row = projection.advisories.get(event["argument"])
        since = event["body"].get("since", event["day"])
        if row is not None and since <= day:
            row["exploited_day"] = since


def _finish_day(projection, previous: dict, day: int) -> None:
    """Keep an exposure open at adjacent end-of-day reads on one lifetime."""
    for key, row in projection.exposures.items():
        before = previous.get(key)
        if before is not None and row["opened_day"] == day:
            row["opened_day"] = before["opened_day"]
            row["fix_by"] = fix_by(before["opened_day"],
                                   projection.advisories[key[1]]["severity"])


def _late_scans(state, events: list[dict]) -> set[int]:
    """Identify scans accepted after a higher-day request in the visible history."""
    if not events:
        return set()
    scans = {event["seq"] for event in events if event["action"] == "scans"}
    late, highest = set(), 0
    cutoff = max(event["seq"] for event in events) + 1
    for seq, accepted_day in enumerate(state._accepted_days[:cutoff]):
        if seq in scans and accepted_day < highest:
            late.add(seq)
        highest = max(highest, accepted_day)
    return late


def at(state, day: int, known: int | None = None):
    """Replay moments in day/acceptance order with the requested knowledge cutoff."""
    if known is None and day == state.high_day:
        return state
    cache_key = (day, known)
    cached = state._past
    if cached is not None and cached[0] == cache_key:
        return cached[2]
    events = _visible_events(state, known)
    late_scans = _late_scans(state, events)
    if cached is not None and cached[0][1] == known and cached[0][0] <= day:
        index, projection = cached[1], cached[2]
    else:
        index, projection = 0, _initial(state)
    while index < len(events) and events[index]["day"] <= day:
        event_day = events[index]["day"]
        previous = dict(projection.exposures)
        start = index
        while index < len(events) and events[index]["day"] == event_day:
            _apply(projection, events[index])
            index += 1
        if any(event["seq"] in late_scans for event in events[start:index]):
            _finish_day(projection, previous, event_day)
    projection.high_day = day
    _late_exploits(projection, events, day)
    state._past = (cache_key, index, projection)
    return projection
