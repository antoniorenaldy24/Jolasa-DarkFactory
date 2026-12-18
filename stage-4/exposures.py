"""Exposure derivation and lifecycle transitions."""
from __future__ import annotations

from dependencies import deployment_via
from validation import inside


def fix_by(opened_day: int, severity: int) -> int:
    for floor, days in ((90, 7), (70, 30), (40, 90), (0, 180)):
        if severity >= floor:
            return opened_day + days
    raise AssertionError("severity is validated")


def _desired(state, deployment: dict) -> dict[tuple[str, str], dict]:
    found = {}
    for installed in deployment["packages"]:
        ecosystem, name = installed["ecosystem"], installed["package"]
        running = installed["version"]
        for advisory_id in state.by_package.get((ecosystem, name), ()):
            advisory = state.advisories[advisory_id]
            if advisory["withdrawn_day"] is not None:
                continue
            if inside(running, advisory["ranges"], ecosystem):
                found[(deployment["deployment_id"], advisory_id)] = {
                    "deployment_id": deployment["deployment_id"], "advisory_id": advisory_id,
                    "ecosystem": ecosystem, "package": name, "version": running}
    return found


def scan_changes(state, deployment: dict, day: int):
    desired = _desired(state, deployment)
    old = {key: row for key, row in state.exposures.items()
           if key[0] == deployment["deployment_id"]}
    deletes = [key for key in old if key not in desired]
    upserts = []
    for key, row in desired.items():
        if key in old:
            updated = {**old[key], "ecosystem": row["ecosystem"],
                       "package": row["package"], "version": row["version"]}
            if updated != old[key]:
                upserts.append(updated)
        else:
            severity = state.advisories[key[1]]["severity"]
            upserts.append({**row, "opened_day": day, "fix_by": fix_by(day, severity)})
    return upserts, deletes


def advisory_changes(state, advisory: dict, day: int) -> list[dict]:
    upserts = []
    for deployment in state.deployments.values():
        installed = next((row for row in deployment["packages"]
                          if row["ecosystem"] == advisory["ecosystem"]
                          and row["package"] == advisory["package"]), None)
        if installed is None or not inside(installed["version"], advisory["ranges"],
                                           advisory["ecosystem"]):
            continue
        key = (deployment["deployment_id"], advisory["advisory_id"])
        if key in state.exposures:
            row = {**state.exposures[key], "ecosystem": advisory["ecosystem"],
                   "version": installed["version"]}
            if row != state.exposures[key]:
                upserts.append(row)
        else:
            upserts.append({"deployment_id": deployment["deployment_id"],
                            "advisory_id": advisory["advisory_id"],
                            "ecosystem": advisory["ecosystem"],
                            "package": advisory["package"], "version": installed["version"],
                            "opened_day": day,
                            "fix_by": fix_by(day, advisory["severity"])})
    return upserts


def advisory_reconcile(state, advisory: dict, day: int):
    """Reconcile the current open interval of one advisory after a revision."""
    desired = {}
    if advisory["withdrawn_day"] is None:
        for deployment in state.deployments.values():
            installed = next((row for row in deployment["packages"]
                              if row["ecosystem"] == advisory["ecosystem"]
                              and row["package"] == advisory["package"]), None)
            if installed is not None and inside(installed["version"], advisory["ranges"],
                                                advisory["ecosystem"]):
                key = (deployment["deployment_id"], advisory["advisory_id"])
                desired[key] = installed
    old = {key: row for key, row in state.exposures.items()
           if key[1] == advisory["advisory_id"]}
    deletes = [key for key in old if key not in desired]
    upserts = []
    for key, installed in desired.items():
        if key in old:
            updated = {**old[key], "version": installed["version"],
                       "fix_by": fix_by(old[key]["opened_day"], advisory["severity"])}
            if updated != old[key]:
                upserts.append(updated)
        else:
            upserts.append({"deployment_id": key[0], "advisory_id": key[1],
                            "ecosystem": advisory["ecosystem"],
                            "package": advisory["package"], "version": installed["version"],
                            "opened_day": day, "fix_by": fix_by(day, advisory["severity"])})
    return upserts, deletes


def view(state, row: dict, via: list[str] | None = None) -> dict:
    advisory = state.advisories[row["advisory_id"]]
    if via is None:
        deployment = state.deployments[row["deployment_id"]]
        package = (row["ecosystem"], row["package"])
        via = deployment_via(state, deployment).get(package, [])
    return {"deployment_id": row["deployment_id"], "advisory_id": row["advisory_id"],
            "ecosystem": row["ecosystem"], "package": row["package"], "version": row["version"],
            "via": via, "opened_day": row["opened_day"], "fix_by": row["fix_by"],
            "exploited": advisory["exploited_day"] is not None
                         and advisory["exploited_day"] <= state.high_day,
            "overdue": state.high_day > row["fix_by"]}


def views(state, rows: list[dict]) -> list[dict]:
    """Render a page while deriving each deployment's dependency graph only once."""
    cache = {}
    rendered = []
    for row in rows:
        deployment_id = row["deployment_id"]
        if deployment_id not in cache:
            cache[deployment_id] = deployment_via(state, state.deployments[deployment_id])
        package = (row["ecosystem"], row["package"])
        rendered.append(view(state, row, cache[deployment_id].get(package, [])))
    return rendered
