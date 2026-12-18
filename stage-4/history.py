"""End-of-day projections replayed from the durable accepted-request log."""
from __future__ import annotations

import copy
import json
import re
import threading

from catalog import advisory as create_advisory
from catalog import release as create_release
from revision_validation import validate_amendment, validate_exploited, validate_withdrawal
from revisions import amend, exploited, withdraw
from validation import validate_advisory, validate_change, validate_release, validate_scan


class ReplayStore:
    """Replay changes only in memory; the original log is already durable."""

    def mutate(self, *_args, **_kwargs):
        return None


def _event(path: str, body: dict, status: int):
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
    return {"day": body["day"], "action": action, "argument": argument,
            "body": copy.deepcopy(body)}


def build_events(rows: list[dict]) -> list[dict]:
    """Recover accepted domain transitions in their original completion order."""
    result = []
    for row in rows:
        if row["status"] not in (200, 201):
            continue
        try:
            body = json.loads(row["body"])
        except (TypeError, ValueError):
            continue
        if isinstance(body, dict):
            event = _event(row["path"], body, row["status"])
            if event is not None:
                result.append(event)
    result.sort(key=lambda event: event["day"])
    return result


def record_event(events: list[dict], path: str, body: dict, status: int) -> None:
    event = _event(path, body, status)
    if event is not None:
        events.append(event)
        events.sort(key=lambda item: item["day"])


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


def _apply(projection, event: dict) -> None:
    action, body, argument = event["action"], event["body"], event["argument"]
    if action == "release":
        projection.release(validate_release(body))
    elif action == "advisory":
        projection.advisory(validate_advisory(body))
    elif action == "scans":
        projection.scan(argument, validate_scan(body))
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
        exploited(projection, argument, validate_exploited(body))


def at(state, day: int):
    """Return shared current state or one cached projection at the requested day."""
    if day == state.high_day:
        return state
    cached = state._past
    if cached is not None and cached[0] == day:
        return cached[2]
    if cached is not None and cached[0] < day:
        _, index, projection = cached
    else:
        index, projection = 0, _initial(state)
    while index < len(state._events) and state._events[index]["day"] <= day:
        _apply(projection, state._events[index])
        index += 1
    projection.high_day = day
    for advisory_id, row in projection.advisories.items():
        current = state.advisories.get(advisory_id)
        if current is not None and current["exploited_day"] is not None \
                and current["exploited_day"] <= day:
            row["exploited_day"] = current["exploited_day"]
    state._past = (day, index, projection)
    return projection
