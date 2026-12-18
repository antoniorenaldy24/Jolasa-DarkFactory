"""Release, advisory and yank state transitions."""
from __future__ import annotations

from errors import conflict
from exposures import advisory_changes
from validation import version


ADVISORY_FIELDS = ("advisory_id", "ecosystem", "package", "ranges", "severity", "likelihood",
                   "published_day", "exploited_day", "amended_day", "withdrawn_day")


def advisory_view(row: dict) -> dict:
    return {name: row[name] for name in ADVISORY_FIELDS}


def release(state, body: dict) -> tuple[int, dict]:
    with state.lock:
        state._stale(body["day"])
        identity = (body["ecosystem"], body["package"])
        versions = state.releases.setdefault(identity, {})
        canonical = version(body["version"], body["ecosystem"])
        if canonical in versions:
            raise conflict("already_released", "package and version are already released")
        row = dict(body)
        state.store.mutate(body["day"], releases=[row])
        versions[canonical] = row
        state._committed(row["day"])
        return 201, {"release": dict(row)}


def advisory(state, body: dict) -> tuple[int, dict]:
    with state.lock:
        state._stale(body["day"])
        advisory_id = body["advisory_id"]
        if advisory_id in state.advisories:
            raise conflict("already_exists", "advisory id already exists")
        row = {"advisory_id": advisory_id, "ecosystem": body["ecosystem"],
               "package": body["package"], "ranges": body["ranges"],
               "severity": body["severity"], "likelihood": body["likelihood"],
               "published_day": body["day"], "exploited_day": None,
               "amended_day": None, "withdrawn_day": None}
        upserts = advisory_changes(state, row, body["day"])
        state.store.mutate(body["day"], advisories=[row], exposures=upserts)
        state.advisories[advisory_id] = row
        identity = (row["ecosystem"], row["package"])
        state.by_package.setdefault(identity, []).append(advisory_id)
        for item in upserts:
            state.exposures[(item["deployment_id"], item["advisory_id"])] = item
        state._committed(body["day"])
        return 201, {"advisory": dict(row)}


def yank(state, body: dict) -> tuple[int, dict]:
    with state.lock:
        state._stale(body["day"])
        released = state.release_for(body["ecosystem"], body["package"], body["version"])
        if released is None:
            raise conflict("unknown_release", "package and version are not released")
        canonical = version(body["version"], body["ecosystem"])
        identity = (body["ecosystem"], body["package"], canonical)
        if identity in state.yanks:
            raise conflict("already_yanked", "release is already yanked")
        row = {"ecosystem": released["ecosystem"], "package": released["package"],
               "version": released["version"], "day": body["day"]}
        state.store.mutate(body["day"], yanks=[row])
        state.yanks[identity] = row
        state._committed(body["day"])
        return 200, {"yank": dict(row)}
