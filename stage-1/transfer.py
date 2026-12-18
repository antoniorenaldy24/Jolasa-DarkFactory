"""Service-owned, integrity-checked state transfer documents."""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import re

from errors import ApiError, validation
from validation import (criticality, fields, identifier, idempotency_key, integer, package,
                        token, validate_advisory, version, windows)

FORMAT = "exposure-stage-1-transfer"
LISTS = ("teams", "deployments", "callers", "token_history", "releases", "advisories",
         "exposures", "plans", "idempotency")
STATE_FIELDS = frozenset(("high_day", *LISTS))


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def _checksum(state: dict) -> str:
    return hashlib.sha256(_canonical(state).encode("utf-8")).hexdigest()


def _ordered(state: dict) -> dict:
    result = copy.deepcopy(state)
    for name, key in (("teams", lambda r: r["team_id"]),
                      ("deployments", lambda r: r["deployment_id"]),
                      ("callers", lambda r: (r["caller_id"], r["token"])),
                      ("releases", lambda r: (r["package"], r["version"])),
                      ("advisories", lambda r: r["advisory_id"]),
                      ("exposures", lambda r: (r["deployment_id"], r["advisory_id"])),
                      ("plans", lambda r: r["day"]),
                      ("idempotency", lambda r: (r["caller_id"], r["key"]))):
        result[name].sort(key=key)
    result["token_history"].sort()
    return result


def snapshot(data: dict) -> dict:
    """Build a deterministic document and detect accidental later modification."""
    state = _ordered(data)
    return {"format": FORMAT, "digest": _checksum(state), "state": state}


def _row(row, names: set[str]) -> None:
    if not isinstance(row, dict):
        raise validation("snapshot rows must be objects")
    fields(row, names, names)


def _accepted_day(value, high_day: int) -> int:
    result = integer(value, 0)
    if result > high_day:
        raise validation("snapshot contains a day above its high-water mark")
    return result


def _unique(seen, value, label: str) -> None:
    if value in seen:
        raise validation(f"duplicate {label} in snapshot")
    if isinstance(seen, dict):
        seen[value] = None
    else:
        seen.add(value)


def _validate_state(state: dict) -> None:
    fields(state, STATE_FIELDS, STATE_FIELDS)
    high_day = integer(state["high_day"], 0)
    for name in LISTS:
        if not isinstance(state[name], list):
            raise validation(f"snapshot {name} must be a list")

    releases = set()
    for row in state["releases"]:
        _row(row, {"package", "version", "day"})
        package(row["package"])
        version(row["version"])
        _accepted_day(row["day"], high_day)
        _unique(releases, (row["package"], row["version"]), "release")

    teams = {}
    for row in state["teams"]:
        _row(row, {"team_id", "token"})
        identifier(row["team_id"], "team_id")
        token(row["token"])
        _unique(teams, row["team_id"], "team")
        teams[row["team_id"]] = row

    deployments = {}
    for row in state["deployments"]:
        names = {"deployment_id", "team_id", "criticality", "windows", "packages",
                 "last_scan_day", "settings"}
        _row(row, names)
        identifier(row["deployment_id"], "deployment_id")
        _unique(deployments, row["deployment_id"], "deployment")
        if row["team_id"] not in teams:
            raise validation("snapshot deployment has an unknown team")
        criticality(row["criticality"])
        windows(row["windows"])
        if not isinstance(row["settings"], list) or not row["settings"]:
            raise validation("snapshot deployment settings must be a non-empty list")
        previous = -1
        for setting in row["settings"]:
            _row(setting, {"day", "criticality", "windows"})
            current = _accepted_day(setting["day"], high_day)
            if current < previous:
                raise validation("snapshot settings are out of order")
            previous = current
            criticality(setting["criticality"])
            windows(setting["windows"])
        if row["settings"][0]["day"] != 0:
            raise validation("snapshot deployment has no initial settings")
        latest = row["settings"][-1]
        if (row["criticality"], row["windows"]) != (latest["criticality"], latest["windows"]):
            raise validation("snapshot deployment does not match its latest settings")
        if not isinstance(row["packages"], list):
            raise validation("snapshot packages must be a list")
        installed = set()
        for item in row["packages"]:
            _row(item, {"package", "version"})
            package(item["package"])
            version(item["version"])
            pair = (item["package"], item["version"])
            _unique(installed, pair, "installed package")
            if pair not in releases:
                raise validation("snapshot installed package was not released")
        if row["last_scan_day"] is not None:
            _accepted_day(row["last_scan_day"], high_day)
        elif row["packages"]:
            raise validation("snapshot installed packages require a scan day")
        deployments[row["deployment_id"]] = row

    callers = {}
    current_tokens = set()
    for row in state["callers"]:
        _row(row, {"token", "caller_id", "kind", "team_id"})
        token(row["token"])
        _unique(current_tokens, row["token"], "current token")
        _unique(callers, row["caller_id"], "caller")
        kind = row["kind"]
        if kind == "team":
            if row["team_id"] not in teams or row["caller_id"] != f"team:{row['team_id']}":
                raise validation("invalid team caller in snapshot")
            if teams[row["team_id"]]["token"] != row["token"]:
                raise validation("snapshot team token does not match its caller")
        elif kind in ("feed", "scanner", "ops"):
            if row["caller_id"] != kind or row["team_id"] is not None:
                raise validation("invalid role caller in snapshot")
        else:
            raise validation("unknown caller kind in snapshot")
        callers[row["caller_id"]] = row

    history = set()
    for value in state["token_history"]:
        token(value)
        _unique(history, value, "historical token")
    if not current_tokens <= history:
        raise validation("snapshot is missing current token history")

    advisories = {}
    for row in state["advisories"]:
        names = {"advisory_id", "package", "ranges", "severity", "likelihood",
                 "published_day", "exploited_day"}
        _row(row, names)
        _unique(advisories, row["advisory_id"], "advisory")
        validate_advisory({"advisory_id": row["advisory_id"], "package": row["package"],
                           "ranges": row["ranges"], "severity": row["severity"],
                           "likelihood": row["likelihood"], "day": row["published_day"]})
        _accepted_day(row["published_day"], high_day)
        if row["exploited_day"] is not None:
            _accepted_day(row["exploited_day"], high_day)
        advisories[row["advisory_id"]] = row

    exposures = set()
    for row in state["exposures"]:
        names = {"deployment_id", "advisory_id", "package", "version", "opened_day", "fix_by"}
        _row(row, names)
        pair = (row["deployment_id"], row["advisory_id"])
        _unique(exposures, pair, "exposure")
        if row["deployment_id"] not in deployments or row["advisory_id"] not in advisories:
            raise validation("snapshot exposure has an unknown reference")
        advisory = advisories[row["advisory_id"]]
        if row["package"] != advisory["package"]:
            raise validation("snapshot exposure package does not match its advisory")
        if not any(item == {"package": row["package"], "version": row["version"]}
                   for item in deployments[row["deployment_id"]]["packages"]):
            raise validation("snapshot exposure is not installed on its deployment")
        opened = _accepted_day(row["opened_day"], high_day)
        offset = next(days for floor, days in ((90, 7), (70, 30), (40, 90), (0, 180))
                      if advisory["severity"] >= floor)
        if integer(row["fix_by"], 0) != opened + offset:
            raise validation("snapshot exposure has an invalid fix-by day")

    plan_days = set()
    for row in state["plans"]:
        _row(row, {"day", "slots", "upgrades"})
        _unique(plan_days, _accepted_day(row["day"], high_day), "plan day")
        slots = integer(row["slots"], 0, 1000)
        if not isinstance(row["upgrades"], list) or len(row["upgrades"]) > slots:
            raise validation("snapshot plan has invalid upgrades")
        upgrades = set()
        for item in row["upgrades"]:
            _row(item, {"deployment_id", "package", "version"})
            pair = (item["deployment_id"], item["package"])
            _unique(upgrades, pair, "plan upgrade")
            if item["deployment_id"] not in deployments:
                raise validation("snapshot plan has an unknown deployment")
            package(item["package"])
            version(item["version"])
            if (item["package"], item["version"]) not in releases:
                raise validation("snapshot plan upgrade was not released")

    responses = set()
    for row in state["idempotency"]:
        names = {"caller_id", "key", "path", "body", "status", "response"}
        _row(row, names)
        if row["caller_id"] not in callers:
            raise validation("snapshot response has an unknown caller")
        idempotency_key(row["key"])
        _unique(responses, (row["caller_id"], row["key"]), "idempotency key")
        if not isinstance(row["path"], str) or not row["path"]:
            raise validation("snapshot response has an invalid path")
        if not isinstance(row["body"], str):
            raise validation("snapshot response has an invalid request fingerprint")
        try:
            source = json.loads(row["body"])
        except (TypeError, ValueError) as exc:
            raise validation("snapshot response has an invalid request fingerprint") from exc
        if not isinstance(source, dict) or _canonical(source) != row["body"]:
            raise validation("snapshot response has a non-canonical request fingerprint")
        integer(row["status"], 100, 599)
        if not isinstance(row["response"], dict):
            raise validation("snapshot response body must be an object")


def restore(document: dict) -> dict:
    """Validate a complete document before the caller changes any durable state."""
    try:
        _row(document, {"format", "digest", "state"})
        if document["format"] != FORMAT:
            raise validation("unrecognized snapshot format")
        if not isinstance(document["digest"], str) or not re.fullmatch(r"[0-9a-f]{64}",
                                                                       document["digest"]):
            raise validation("invalid snapshot digest")
        if not isinstance(document["state"], dict):
            raise validation("snapshot state must be an object")
        fields(document["state"], STATE_FIELDS, STATE_FIELDS)
        if not hmac.compare_digest(document["digest"], _checksum(document["state"])):
            raise validation("snapshot digest does not match its state")
        _validate_state(document["state"])
        return _ordered(document["state"])
    except ApiError:
        raise
    except (TypeError, ValueError, OverflowError) as exc:
        raise validation("invalid state transfer document") from exc
