"""Strict JSON and domain-value validation for the HTTP contract."""
from __future__ import annotations

import json
import re

from errors import ApiError, validation
from versions import ECOSYSTEMS, order

PACKAGE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate object field")
        result[key] = value
    return result


def parse_body(raw: bytes) -> dict:
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
    except (UnicodeDecodeError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise validation("request body must be valid JSON") from exc
    if not isinstance(value, dict):
        raise validation("request body must be an object")
    return value


def fields(body: dict, allowed: set[str], required: set[str] = frozenset()) -> None:
    if set(body) - allowed or not required <= set(body):
        raise validation("request fields do not match the schema")


def integer(value, low: int | None = None, high: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise validation("expected an integer")
    if low is not None and value < low or high is not None and value > high:
        raise validation("integer is outside its permitted range")
    return value


def day(body: dict) -> int:
    if "day" not in body:
        raise validation("day is required")
    return integer(body["day"], 0)


def identifier(value, label: str = "id") -> str:
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise validation(f"invalid {label}")
    return value


def package(value) -> str:
    if not isinstance(value, str) or not PACKAGE.fullmatch(value):
        raise validation("invalid package name")
    return value


def ecosystem(value) -> str:
    if not isinstance(value, str) or value not in ECOSYSTEMS:
        raise validation("invalid ecosystem")
    return value


def version(value, ecosystem_name: str = "plain") -> tuple:
    if not isinstance(value, str):
        raise validation("invalid version")
    try:
        return order(ecosystem_name, value)
    except ValueError as exc:
        raise validation("invalid version") from exc


def windows(value) -> list[int]:
    if not isinstance(value, list) or not value:
        raise validation("windows must be a non-empty list")
    result = [integer(item, 0, 6) for item in value]
    if len(set(result)) != len(result):
        raise validation("windows must be distinct")
    return result


def criticality(value) -> int:
    return integer(value, 1, 5)


def token(value) -> str:
    if not isinstance(value, str) or not value:
        raise validation("token must be a non-empty string")
    return value


def idempotency_key(value) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 200:
        raise validation("Idempotency-Key must contain 1 to 200 characters")
    return value


def validate_reset(body: dict) -> dict:
    fields(body, {"teams", "deployments", "feed_token", "scanner_token", "ops_token"},
           {"teams", "deployments", "feed_token", "scanner_token", "ops_token"})
    if not isinstance(body["teams"], list) or not isinstance(body["deployments"], list):
        raise validation("teams and deployments must be lists")
    teams = []
    team_ids = set()
    used_tokens = set()
    for row in body["teams"]:
        if not isinstance(row, dict):
            raise validation("invalid team")
        fields(row, {"team_id", "token"}, {"team_id", "token"})
        team_id = identifier(row["team_id"], "team_id")
        value = token(row["token"])
        if team_id in team_ids or value in used_tokens:
            raise validation("team ids and tokens must be unique")
        team_ids.add(team_id)
        used_tokens.add(value)
        teams.append({"team_id": team_id, "token": value})
    for name in ("feed_token", "scanner_token", "ops_token"):
        value = token(body[name])
        if value in used_tokens:
            raise validation("tokens must be unique")
        used_tokens.add(value)
    deployments = []
    deployment_ids = set()
    for row in body["deployments"]:
        if not isinstance(row, dict):
            raise validation("invalid deployment")
        fields(row, {"deployment_id", "team_id", "criticality", "windows"},
               {"deployment_id", "team_id", "criticality", "windows"})
        deployment_id = identifier(row["deployment_id"], "deployment_id")
        team_id = identifier(row["team_id"], "team_id")
        if deployment_id in deployment_ids or team_id not in team_ids:
            raise validation("invalid or duplicate deployment")
        deployment_ids.add(deployment_id)
        deployments.append({"deployment_id": deployment_id, "team_id": team_id,
                            "criticality": criticality(row["criticality"]),
                            "windows": windows(row["windows"])})
    return {"teams": teams, "deployments": deployments,
            "feed_token": body["feed_token"], "scanner_token": body["scanner_token"],
            "ops_token": body["ops_token"]}


def validate_release(body: dict) -> dict:
    fields(body, {"ecosystem", "package", "version", "day", "requires"},
           {"package", "version", "day"})
    ecosystem_name = ecosystem(body.get("ecosystem", "plain"))
    package(body["package"])
    version(body["version"], ecosystem_name)
    release_day = day(body)
    wanted = body.get("requires", [])
    if not isinstance(wanted, list) or len(wanted) > 10:
        raise validation("requires must be a list of at most ten requirements")
    requirements, seen = [], set()
    for item in wanted:
        if not isinstance(item, dict):
            raise validation("invalid requirement")
        fields(item, {"package", "range"}, {"package", "range"})
        name = package(item["package"])
        if name == body["package"] or name in seen:
            raise validation("requirements must name distinct packages other than the release")
        seen.add(name)
        requirements.append({"package": name, "range": _range(item["range"], ecosystem_name)})
    return {"ecosystem": ecosystem_name, "package": body["package"],
            "version": body["version"], "day": release_day, "requires": requirements}


def _range(value, ecosystem_name: str) -> dict:
    if not isinstance(value, dict):
        raise validation("invalid range")
    fields(value, {"introduced", "fixed"}, {"introduced", "fixed"})
    introduced, fixed = value["introduced"], value["fixed"]
    if introduced is not None:
        version(introduced, ecosystem_name)
    if fixed is not None:
        version(fixed, ecosystem_name)
    if introduced is not None and fixed is not None and \
            version(introduced, ecosystem_name) >= version(fixed, ecosystem_name):
        raise validation("introduced must be older than fixed")
    return {"introduced": introduced, "fixed": fixed}


def validate_advisory(body: dict) -> dict:
    allowed = {"advisory_id", "ecosystem", "package", "ranges", "severity", "likelihood", "day"}
    fields(body, allowed, allowed - {"ecosystem"})
    identifier(body["advisory_id"], "advisory_id")
    ecosystem_name = ecosystem(body.get("ecosystem", "plain"))
    package(body["package"])
    if not isinstance(body["ranges"], list) or not 1 <= len(body["ranges"]) <= 10:
        raise validation("ranges must contain one to ten ranges")
    return {"advisory_id": body["advisory_id"], "ecosystem": ecosystem_name,
            "package": body["package"],
            "ranges": [_range(row, ecosystem_name) for row in body["ranges"]],
            "severity": integer(body["severity"], 0, 100),
            "likelihood": integer(body["likelihood"], 0, 1000), "day": day(body)}


def validate_scan(body: dict) -> dict:
    fields(body, {"day", "packages"}, {"day", "packages"})
    if not isinstance(body["packages"], list):
        raise validation("packages must be a list")
    result, seen = [], set()
    for row in body["packages"]:
        if not isinstance(row, dict):
            raise validation("invalid installed package")
        fields(row, {"ecosystem", "package", "version"}, {"package", "version"})
        ecosystem_name = ecosystem(row.get("ecosystem", "plain"))
        name = package(row["package"])
        version(row["version"], ecosystem_name)
        identity = (ecosystem_name, name)
        if identity in seen:
            raise validation("a package may appear only once")
        seen.add(identity)
        result.append({"ecosystem": ecosystem_name, "package": name,
                       "version": row["version"]})
    result.sort(key=lambda row: (row["ecosystem"], row["package"]))
    return {"day": day(body), "packages": result}


def validate_yank(body: dict) -> dict:
    fields(body, {"ecosystem", "package", "version", "day"}, {"package", "version", "day"})
    ecosystem_name = ecosystem(body.get("ecosystem", "plain"))
    package(body["package"])
    version(body["version"], ecosystem_name)
    return {"ecosystem": ecosystem_name, "package": body["package"],
            "version": body["version"], "day": day(body)}


def validate_freeze(body: dict) -> dict:
    names = {"deployment_id", "from", "until", "day"}
    fields(body, names, names)
    result = {"deployment_id": identifier(body["deployment_id"], "deployment_id"),
              "from": integer(body["from"], 0), "until": integer(body["until"], 0),
              "day": day(body)}
    if result["from"] < result["day"] or result["until"] < result["from"]:
        raise validation("freeze days must satisfy day <= from <= until")
    return result


def validate_change(body: dict) -> dict:
    fields(body, {"day", "criticality", "windows"}, {"day"})
    if "criticality" not in body and "windows" not in body:
        raise validation("a change needs criticality or windows")
    result = {"day": day(body)}
    if "criticality" in body:
        result["criticality"] = criticality(body["criticality"])
    if "windows" in body:
        result["windows"] = windows(body["windows"])
    return result


def validate_plan(body: dict) -> dict:
    fields(body, {"day", "slots"}, {"day", "slots"})
    return {"day": day(body), "slots": integer(body["slots"], 0, 1000)}


def validate_exploited(body: dict) -> dict:
    fields(body, {"day"}, {"day"})
    return {"day": day(body)}


def validate_token_request(body: dict) -> dict:
    fields(body, {"role", "team_id", "token", "day"}, {"token", "day"})
    if ("role" in body) == ("team_id" in body):
        raise validation("choose exactly one caller")
    result = {"token": token(body["token"]), "day": day(body)}
    if "role" in body:
        if body["role"] not in ("feed", "scanner"):
            raise validation("role must be feed or scanner")
        result["role"] = body["role"]
    else:
        result["team_id"] = identifier(body["team_id"], "team_id")
    return result


def inside(value: str, ranges: list[dict], ecosystem_name: str = "plain") -> bool:
    """Membership is inclusive at introduced and exclusive at fixed."""
    at = version(value, ecosystem_name)
    for row in ranges:
        if row["introduced"] is not None and at < version(row["introduced"], ecosystem_name):
            continue
        if row["fixed"] is not None and at >= version(row["fixed"], ecosystem_name):
            continue
        return True
    return False
