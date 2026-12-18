"""Validation for complete service-owned state transfer documents."""
from __future__ import annotations

import json

from errors import ApiError, validation
from validation import (criticality, ecosystem, fields, identifier, idempotency_key, integer,
                        package, token, validate_advisory, validate_freeze, validate_release,
                        version, windows)

LISTS = ("teams", "deployments", "callers", "token_history", "releases", "advisories",
         "exposures", "plans", "yanks", "freezes", "acceptances", "idempotency")
STATE_FIELDS = frozenset(("high_day", "as_of_floor", "scan_floor", *LISTS))


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def row(value, names: set[str]) -> None:
    if not isinstance(value, dict):
        raise validation("snapshot rows must be objects")
    fields(value, names, names)


def accepted_day(value, high_day: int) -> int:
    result = integer(value, 0)
    if result > high_day:
        raise validation("snapshot contains a day above its high-water mark")
    return result


def unique(seen, value, label: str) -> None:
    if value in seen:
        raise validation(f"duplicate {label} in snapshot")
    if isinstance(seen, dict):
        seen[value] = None
    else:
        seen.add(value)


def validate_state(state: dict) -> None:
    fields(state, STATE_FIELDS, STATE_FIELDS)
    high_day = integer(state["high_day"], 0)
    if integer(state["as_of_floor"], 0) > high_day:
        raise validation("snapshot historical-read floor exceeds its high-water mark")
    if integer(state["scan_floor"], 0) > high_day:
        raise validation("snapshot scan floor exceeds its high-water mark")
    for name in LISTS:
        if not isinstance(state[name], list):
            raise validation(f"snapshot {name} must be a list")

    releases = {}
    for item in state["releases"]:
        row(item, {"ecosystem", "package", "version", "day", "requires"})
        validated = validate_release(item)
        eco = validated["ecosystem"]
        canonical_version = version(validated["version"], eco)
        accepted_day(validated["day"], high_day)
        unique(releases.setdefault((eco, validated["package"]), set()), canonical_version, "release")

    teams = {}
    for item in state["teams"]:
        row(item, {"team_id", "token"})
        identifier(item["team_id"], "team_id")
        token(item["token"])
        unique(teams, item["team_id"], "team")
        teams[item["team_id"]] = item

    deployments = {}
    for item in state["deployments"]:
        names = {"deployment_id", "team_id", "criticality", "windows", "packages",
                 "last_scan_day", "settings"}
        row(item, names)
        identifier(item["deployment_id"], "deployment_id")
        unique(deployments, item["deployment_id"], "deployment")
        if item["team_id"] not in teams:
            raise validation("snapshot deployment has an unknown team")
        criticality(item["criticality"])
        windows(item["windows"])
        if not isinstance(item["settings"], list) or not item["settings"]:
            raise validation("snapshot deployment settings must be a non-empty list")
        previous = -1
        for setting in item["settings"]:
            row(setting, {"day", "criticality", "windows"})
            current = accepted_day(setting["day"], high_day)
            if current < previous:
                raise validation("snapshot settings are out of order")
            previous = current
            criticality(setting["criticality"])
            windows(setting["windows"])
        if item["settings"][0]["day"] != 0:
            raise validation("snapshot deployment has no initial settings")
        latest = item["settings"][-1]
        if (item["criticality"], item["windows"]) != (latest["criticality"], latest["windows"]):
            raise validation("snapshot deployment does not match its latest settings")
        if not isinstance(item["packages"], list):
            raise validation("snapshot packages must be a list")
        installed = set()
        for package_row in item["packages"]:
            row(package_row, {"ecosystem", "package", "version"})
            eco = ecosystem(package_row["ecosystem"])
            package(package_row["package"])
            identity = (eco, package_row["package"])
            unique(installed, identity, "installed package")
            if version(package_row["version"], eco) not in releases.get(identity, set()):
                raise validation("snapshot installed package was not released")
        if item["last_scan_day"] is not None:
            accepted_day(item["last_scan_day"], high_day)
        elif item["packages"]:
            raise validation("snapshot installed packages require a scan day")
        deployments[item["deployment_id"]] = item

    callers, current_tokens = {}, set()
    for item in state["callers"]:
        row(item, {"token", "caller_id", "kind", "team_id"})
        token(item["token"])
        unique(current_tokens, item["token"], "current token")
        unique(callers, item["caller_id"], "caller")
        kind = item["kind"]
        if kind == "team":
            if item["team_id"] not in teams or item["caller_id"] != f"team:{item['team_id']}":
                raise validation("invalid team caller in snapshot")
            if teams[item["team_id"]]["token"] != item["token"]:
                raise validation("snapshot team token does not match its caller")
        elif kind in ("feed", "scanner", "ops"):
            if item["caller_id"] != kind or item["team_id"] is not None:
                raise validation("invalid role caller in snapshot")
        else:
            raise validation("unknown caller kind in snapshot")
        callers[item["caller_id"]] = item

    history = set()
    for value in state["token_history"]:
        token(value)
        unique(history, value, "historical token")
    if not current_tokens <= history:
        raise validation("snapshot is missing current token history")

    advisories = {}
    for item in state["advisories"]:
        names = {"advisory_id", "ecosystem", "package", "ranges", "severity", "likelihood",
                 "published_day", "exploited_day", "amended_day", "withdrawn_day"}
        row(item, names)
        unique(advisories, item["advisory_id"], "advisory")
        validate_advisory({"advisory_id": item["advisory_id"], "ecosystem": item["ecosystem"],
                           "package": item["package"], "ranges": item["ranges"],
                           "severity": item["severity"], "likelihood": item["likelihood"],
                           "day": item["published_day"]})
        accepted_day(item["published_day"], high_day)
        if item["exploited_day"] is not None:
            accepted_day(item["exploited_day"], high_day)
            if item["exploited_day"] < item["published_day"]:
                raise validation("snapshot exploitation predates publication")
        for name in ("amended_day", "withdrawn_day"):
            if item[name] is not None:
                accepted_day(item[name], high_day)
        advisories[item["advisory_id"]] = item

    exposures = set()
    for item in state["exposures"]:
        names = {"deployment_id", "advisory_id", "ecosystem", "package", "version",
                 "opened_day", "fix_by"}
        row(item, names)
        pair = (item["deployment_id"], item["advisory_id"])
        unique(exposures, pair, "exposure")
        if item["deployment_id"] not in deployments or item["advisory_id"] not in advisories:
            raise validation("snapshot exposure has an unknown reference")
        advisory = advisories[item["advisory_id"]]
        if (item["ecosystem"], item["package"]) != (advisory["ecosystem"], advisory["package"]):
            raise validation("snapshot exposure package does not match its advisory")
        expected = {"ecosystem": item["ecosystem"], "package": item["package"],
                    "version": item["version"]}
        if expected not in deployments[item["deployment_id"]]["packages"]:
            raise validation("snapshot exposure is not installed on its deployment")
        opened = accepted_day(item["opened_day"], high_day)
        offset = next(days for floor, days in ((90, 7), (70, 30), (40, 90), (0, 180))
                      if advisory["severity"] >= floor)
        if integer(item["fix_by"], 0) != opened + offset:
            raise validation("snapshot exposure has an invalid fix-by day")

    plan_days = set()
    for item in state["plans"]:
        row(item, {"day", "slots", "upgrades"})
        unique(plan_days, accepted_day(item["day"], high_day), "plan day")
        slots = integer(item["slots"], 0, 1000)
        if not isinstance(item["upgrades"], list):
            raise validation("snapshot plan has invalid upgrades")
        upgrades = set()
        shared_slots = set()
        plain_slots = 0
        for upgrade in item["upgrades"]:
            row(upgrade, {"deployment_id", "ecosystem", "package", "version"})
            eco = ecosystem(upgrade["ecosystem"])
            package(upgrade["package"])
            identity = (upgrade["deployment_id"], eco, upgrade["package"])
            unique(upgrades, identity, "plan upgrade")
            if upgrade["deployment_id"] not in deployments:
                raise validation("snapshot plan has an unknown deployment")
            canonical_version = version(upgrade["version"], eco)
            if canonical_version not in releases.get((eco, upgrade["package"]), set()):
                raise validation("snapshot plan upgrade was not released")
            if eco == "plain":
                plain_slots += 1
            else:
                shared_slots.add((eco, upgrade["package"], canonical_version))
        if plain_slots + len(shared_slots) > slots:
            raise validation("snapshot plan exceeds its slots")

    for item in state["yanks"]:
        row(item, {"ecosystem", "package", "version", "day"})
        eco = ecosystem(item["ecosystem"])
        package(item["package"])
        accepted_day(item["day"], high_day)
        if version(item["version"], eco) not in releases.get((eco, item["package"]), set()):
            raise validation("snapshot yank was not released")
    for item in state["freezes"]:
        validate_freeze(item)
        accepted_day(item["day"], high_day)
        if item["deployment_id"] not in deployments:
            raise validation("snapshot freeze has an unknown deployment")
    for item in state["acceptances"]:
        row(item, {"deployment_id", "advisory_id", "from", "until"})
        identifier(item["deployment_id"], "deployment_id")
        identifier(item["advisory_id"], "advisory_id")
        if item["deployment_id"] not in deployments or item["advisory_id"] not in advisories:
            raise validation("snapshot acceptance has an unknown reference")
        start = accepted_day(item["from"], high_day)
        if integer(item["until"], 0) < start:
            raise validation("snapshot acceptance ends before it starts")

    responses = set()
    for item in state["idempotency"]:
        names = {"caller_id", "key", "path", "body", "status", "response"}
        row(item, names)
        if item["caller_id"] not in callers:
            raise validation("snapshot response has an unknown caller")
        idempotency_key(item["key"])
        unique(responses, (item["caller_id"], item["key"]), "idempotency key")
        if not isinstance(item["path"], str) or not item["path"]:
            raise validation("snapshot response has an invalid path")
        if not isinstance(item["body"], str):
            raise validation("snapshot response has an invalid request fingerprint")
        try:
            source = json.loads(item["body"])
        except (TypeError, ValueError) as exc:
            raise validation("snapshot response has an invalid request fingerprint") from exc
        if not isinstance(source, dict) or canonical(source) != item["body"]:
            raise validation("snapshot response has a non-canonical request fingerprint")
        integer(item["status"], 100, 599)
        if not isinstance(item["response"], dict):
            raise validation("snapshot response body must be an object")
