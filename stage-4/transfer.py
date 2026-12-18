"""Service-owned, integrity-checked state transfer documents."""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import re

from errors import ApiError, validation
from transfer_state import canonical, row, validate_state

FORMAT = "exposure-stage-2-transfer"
LEGACY_FORMAT = "exposure-stage-1-transfer"


def _checksum(state: dict) -> str:
    return hashlib.sha256(canonical(state).encode("utf-8")).hexdigest()


def _ordered(state: dict) -> dict:
    result = copy.deepcopy(state)
    for name, key in (("teams", lambda r: r["team_id"]),
                      ("deployments", lambda r: r["deployment_id"]),
                      ("callers", lambda r: (r["caller_id"], r["token"])),
                      ("releases", lambda r: (r["ecosystem"], r["package"], r["version"])),
                      ("advisories", lambda r: r["advisory_id"]),
                      ("exposures", lambda r: (r["deployment_id"], r["advisory_id"])),
                      ("plans", lambda r: r["day"]),
                      ("yanks", lambda r: (r["ecosystem"], r["package"], r["version"])),
                      ("freezes", lambda r: (r["deployment_id"], r["from"], r["until"], r["day"])),
                      ("acceptances", lambda r: (r["deployment_id"], r["advisory_id"],
                                                 r["from"], r["until"]))):
        result[name].sort(key=key)
    result["token_history"].sort()
    return result


def _legacy_state(state: dict) -> dict:
    result = copy.deepcopy(state)
    for item in result.get("releases", []):
        item.setdefault("ecosystem", "plain")
    for deployment in result.get("deployments", []):
        for item in deployment.get("packages", []):
            item.setdefault("ecosystem", "plain")
    for name in ("advisories", "exposures"):
        for item in result.get(name, []):
            item.setdefault("ecosystem", "plain")
            if name == "advisories":
                item.setdefault("amended_day", None)
                item.setdefault("withdrawn_day", None)
    for plan in result.get("plans", []):
        for item in plan.get("upgrades", []):
            item.setdefault("ecosystem", "plain")
    result.setdefault("yanks", [])
    result.setdefault("freezes", [])
    result.setdefault("acceptances", [])
    return result


def snapshot(data: dict) -> dict:
    """Build a deterministic document and detect accidental later modification."""
    state = _ordered(data)
    return {"format": FORMAT, "digest": _checksum(state), "state": state}


def restore(document: dict) -> dict:
    """Validate a complete document before the caller changes any durable state."""
    try:
        row(document, {"format", "digest", "state"})
        if document["format"] not in (FORMAT, LEGACY_FORMAT):
            raise validation("unrecognized snapshot format")
        if not isinstance(document["digest"], str) or not re.fullmatch(r"[0-9a-f]{64}",
                                                                       document["digest"]):
            raise validation("invalid snapshot digest")
        if not isinstance(document["state"], dict):
            raise validation("snapshot state must be an object")
        if not hmac.compare_digest(document["digest"], _checksum(document["state"])):
            raise validation("snapshot digest does not match its state")
        state = _legacy_state(document["state"]) if document["format"] == LEGACY_FORMAT \
            else copy.deepcopy(document["state"])
        stage3 = "as_of_floor" in state and "scan_floor" not in state
        state.setdefault("scan_floor", state.get("high_day", 0) if stage3 else 0)
        state.setdefault("acceptances", [])
        for advisory in state.get("advisories", []):
            if isinstance(advisory, dict):
                advisory.setdefault("amended_day", None)
                advisory.setdefault("withdrawn_day", None)
        releases = state.get("releases")
        native_requirements = isinstance(releases, list) and any(
            isinstance(item, dict) and "requires" in item for item in releases)
        if isinstance(releases, list):
            for item in releases:
                if isinstance(item, dict):
                    item.setdefault("requires", [])
        if "as_of_floor" not in state:
            # Stage-2 documents predate historical reads. Older native stage-3
            # documents are recognizable by their explicit release requirements.
            unrestricted = document["format"] == LEGACY_FORMAT or native_requirements
            state["as_of_floor"] = 0 if unrestricted else state.get("high_day", 0)
        validate_state(state)
        return _ordered(state)
    except ApiError:
        raise
    except (TypeError, ValueError, OverflowError) as exc:
        raise validation("invalid state transfer document") from exc
