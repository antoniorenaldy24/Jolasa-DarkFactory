"""Deterministic risk-ranked planner for daily upgrade plans."""
from __future__ import annotations

from validation import inside, version


def exposure_weight(state, exposure: dict, day: int) -> int:
    advisory = state.advisories[exposure["advisory_id"]]
    deployment = state.deployments[exposure["deployment_id"]]
    criticality = state.criticality_at(deployment, day)
    exploited = advisory["exploited_day"] is not None and advisory["exploited_day"] <= day
    overdue = day > exposure["fix_by"]
    return criticality * advisory["severity"] * (10 if exploited else 1) * (5 if overdue else 1)


def make_plan(state, day: int, slots: int) -> list[dict]:
    if slots == 0:
        return []
    candidates = []
    for (deployment_id, advisory_id), exposure in state.exposures.items():
        deployment = state.deployments.get(deployment_id)
        advisory = state.advisories.get(advisory_id)
        if deployment is None or advisory is None or day % 7 not in deployment["windows"]:
            continue
        installed = next((row["version"] for row in deployment["packages"]
                          if row["package"] == exposure["package"]), None)
        if installed is None:
            continue
        newer = [row["version"] for row in state.releases.get(exposure["package"], {}).values()
                 if version(row["version"]) > version(installed)]
        if newer:
            closing = [target for target in newer if not inside(target, advisory["ranges"])]
            candidates.append((not closing, exposure_weight(state, exposure, day), deployment_id,
                               advisory_id, exposure["package"], newer, closing))
    candidates.sort(key=lambda row: (row[0], -row[1], row[2], row[3]))
    upgrades, used = [], set()
    for _, _, deployment_id, _, name, newer, closing in candidates:
        pair = (deployment_id, name)
        if pair in used:
            continue
        target = min(closing or newer, key=version)
        upgrades.append({"deployment_id": deployment_id, "package": name, "version": target})
        used.add(pair)
        if len(upgrades) == slots:
            break
    return upgrades
