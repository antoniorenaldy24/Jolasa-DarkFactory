"""Exposure derivation and lifecycle transitions."""
from __future__ import annotations

from dependencies import deployment_via
from validation import inside


def fix_by(opened_day: int, severity: int) -> int:
    for floor, days in ((90, 7), (70, 30), (40, 90), (0, 180)):
        if severity >= floor:
            return opened_day + days
    raise AssertionError("severity is validated")


def effective_fix_by(state, row: dict) -> int:
    """Use the advisory severity effective on the state's read day."""
    if "opened_day" not in row:
        return row["fix_by"]  # Hypothetical planner exposures already carry their due day.
    return fix_by(row["opened_day"], state.advisories[row["advisory_id"]]["severity"])


def accepted_until(state, exposure: dict, day: int | None = None) -> int | None:
    """Return the furthest accepted-risk boundary covering the read day."""
    day = state.high_day if day is None else day
    pair = (exposure["deployment_id"], exposure["advisory_id"])
    return max((row["until"] for row in state.acceptances
                if (row["deployment_id"], row["advisory_id"]) == pair
                and row["from"] <= day <= row["until"]), default=None)


def exposure_weight(state, exposure: dict, day: int) -> int:
    if accepted_until(state, exposure, day) is not None:
        return 0
    advisory = state.advisories[exposure["advisory_id"]]
    deployment = state.deployments[exposure["deployment_id"]]
    criticality = state.criticality_at(deployment, day)
    exploited = advisory["exploited_day"] is not None and advisory["exploited_day"] <= day
    overdue = day > effective_fix_by(state, exposure)
    return criticality * advisory["severity"] * (10 if exploited else 1) * (5 if overdue else 1)


def summary(state) -> dict:
    """Aggregate open exposures using the severity effective on the read day."""
    overdue = exploited_open = risk = 0
    for row in state.exposures.values():
        advisory = state.advisories[row["advisory_id"]]
        is_overdue = (accepted_until(state, row) is None
                      and state.high_day > effective_fix_by(state, row))
        is_exploited = (advisory["exploited_day"] is not None
                        and advisory["exploited_day"] <= state.high_day)
        overdue += is_overdue
        exploited_open += is_exploited
        risk += exposure_weight(state, row, state.high_day)
    return {"day": state.high_day, "open_exposures": len(state.exposures),
            "overdue": overdue, "exploited_open": exploited_open, "risk": risk}


def _desired(state, deployment: dict, day: int) -> dict[tuple[str, str], dict]:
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
    desired = _desired(state, deployment, day)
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
            advisory = state.advisories[key[1]]
            opened_day = max(day, advisory["published_day"])
            severity = advisory["severity"]
            upserts.append({**row, "opened_day": opened_day,
                            "fix_by": fix_by(opened_day, severity)})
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
    due = effective_fix_by(state, row)
    until = accepted_until(state, row)
    return {"deployment_id": row["deployment_id"], "advisory_id": row["advisory_id"],
            "ecosystem": row["ecosystem"], "package": row["package"], "version": row["version"],
            "via": via, "opened_day": row["opened_day"], "fix_by": due,
            "exploited": advisory["exploited_day"] is not None
                         and advisory["exploited_day"] <= state.high_day,
            "overdue": until is None and state.high_day > due,
            "accepted_until": until}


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
