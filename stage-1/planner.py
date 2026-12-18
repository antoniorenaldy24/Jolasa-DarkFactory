"""Deterministic daily planning, with the documented starting policy retained as a baseline."""
from __future__ import annotations

import math
from bisect import bisect_right

from exposures import fix_by
from validation import inside, version


def exposure_weight(state, exposure: dict, day: int) -> int:
    advisory = state.advisories[exposure["advisory_id"]]
    deployment = state.deployments[exposure["deployment_id"]]
    criticality = state.criticality_at(deployment, day)
    exploited = advisory["exploited_day"] is not None and advisory["exploited_day"] <= day
    overdue = day > exposure["fix_by"]
    return criticality * advisory["severity"] * (10 if exploited else 1) * (5 if overdue else 1)


def _planning_weight(state, exposure: dict, day: int, future: int) -> float:
    """Expected weight, conditional on an advisory not being exploited by the plan day."""
    if future == day:
        return exposure_weight(state, exposure, future)
    advisory = state.advisories[exposure["advisory_id"]]
    if advisory["exploited_day"] is not None:
        return exposure_weight(state, exposure, future)
    deployment = state.deployments[exposure["deployment_id"]]
    base = (state.criticality_at(deployment, future) * advisory["severity"]
            * (5 if future > exposure["fix_by"] else 1))
    probability = advisory["likelihood"] / 1000
    survived = math.exp(-max(0, day - advisory["published_day"]) / 10)
    newly_exploited = (probability * survived * -math.expm1(-(future - day) / 10)
                       / max(1e-15, 1 - probability + probability * survived))
    return base * (1 + 9 * newly_exploited)


def _closing(state, exposure: dict, installed: str) -> list[str]:
    advisory = state.advisories[exposure["advisory_id"]]
    return [row["version"] for row in state.releases.get(exposure["package"], {}).values()
            if version(row["version"]) > version(installed)
            and not inside(row["version"], advisory["ranges"])]


def starting_plan(state, day: int, slots: int) -> list[dict]:
    """The section 14 starting policy, kept for deterministic benchmark comparisons."""
    if slots == 0:
        return []
    candidates = []
    for (deployment_id, advisory_id), exposure in state.exposures.items():
        deployment = state.deployments.get(deployment_id)
        if deployment is None or day % 7 not in deployment["windows"]:
            continue
        installed = next((row["version"] for row in deployment["packages"]
                          if row["package"] == exposure["package"]), None)
        if installed is None:
            continue
        closing = _closing(state, exposure, installed)
        if closing:
            candidates.append((exposure_weight(state, exposure, day), deployment_id,
                               advisory_id, exposure["package"], closing))
    candidates.sort(key=lambda row: (-row[0], row[1], row[2]))
    upgrades, used = [], set()
    for _, deployment_id, _, name, closing in candidates:
        pair = (deployment_id, name)
        if pair in used:
            continue
        upgrades.append({"deployment_id": deployment_id, "package": name,
                         "version": min(closing, key=version)})
        used.add(pair)
        if len(upgrades) == slots:
            break
    return upgrades


def _best_action(state, day: int, deployment: dict, name: str,
                 exposures: list[dict], installed: str):
    """Choose the target with the lowest residual exposure cost before the next window."""
    next_window = day + next(offset for offset in range(1, 8)
                             if (day + offset) % 7 in deployment["windows"])
    days = range(day, next_window)
    current = {exposure["advisory_id"]: exposure for exposure in exposures}
    current_cost = sum(_planning_weight(state, exposure, day, future)
                       for exposure in exposures for future in days)
    best = None
    installed_version = version(installed)
    for row in state.releases.get(name, {}).values():
        target = row["version"]
        target_version = version(target)
        if target_version <= installed_version:
            continue
        if all(inside(target, state.advisories[exposure["advisory_id"]]["ranges"])
               for exposure in exposures):
            continue
        target_cost = 0
        for advisory_id in state.by_package.get(name, ()):
            advisory = state.advisories[advisory_id]
            if not inside(target, advisory["ranges"]):
                continue
            exposure = current.get(advisory_id)
            if exposure is None:
                exposure = {"deployment_id": deployment["deployment_id"],
                            "advisory_id": advisory_id,
                            "fix_by": fix_by(day, advisory["severity"])}
            target_cost += sum(_planning_weight(state, exposure, day, future)
                               for future in days)
        value = current_cost - target_cost
        if (best is None or value > best[0]
                or (value == best[0] and target_version > best[1])):
            best = (value, target_version, target)
    if best is None:
        return None
    return best[0], {"deployment_id": deployment["deployment_id"],
                     "package": name, "version": best[2]}


def _proactive_actions(state, day: int, slots: int, selected: list[dict]) -> list[dict]:
    """Use otherwise idle slots to move stale packages to the newest known-safe release."""
    used = {(row["deployment_id"], row["package"]) for row in selected}
    cache = {}
    candidates = []
    for deployment_id, deployment in state.deployments.items():
        if day % 7 not in deployment["windows"]:
            continue
        for installed in deployment["packages"]:
            name = installed["package"]
            if (deployment_id, name) in used:
                continue
            if name not in cache:
                ordered = sorted(state.releases.get(name, {}), key=version)
                advisories = [state.advisories[key] for key in state.by_package.get(name, ())]
                safe = [target for target in ordered
                        if all(not inside(target, advisory["ranges"]) for advisory in advisories)]
                cache[name] = ([version(target) for target in ordered],
                               safe[-1] if safe else None)
            versions, target = cache[name]
            installed_version = version(installed["version"])
            if target is None or version(target) <= installed_version:
                continue
            backlog = len(versions) - bisect_right(versions, installed_version)
            value = (state.criticality_at(deployment, day)
                     * (1 + len(state.by_package.get(name, ()))) * backlog)
            candidates.append((-value, deployment_id, name, target))
    candidates.sort()
    return [{"deployment_id": deployment_id, "package": name, "version": target}
            for _, deployment_id, name, target in candidates[:slots]]


def make_plan(state, day: int, slots: int) -> list[dict]:
    """Maximize exposure loss avoided before each deployment's next maintenance window."""
    if slots == 0:
        return []
    grouped = {}
    for (deployment_id, _), exposure in state.exposures.items():
        deployment = state.deployments.get(deployment_id)
        if deployment is not None and day % 7 in deployment["windows"]:
            grouped.setdefault((deployment_id, exposure["package"]), []).append(exposure)
    actions = []
    for (deployment_id, name), exposures in grouped.items():
        deployment = state.deployments[deployment_id]
        installed = next((row["version"] for row in deployment["packages"]
                          if row["package"] == name), None)
        if installed is None:
            continue
        action = _best_action(state, day, deployment, name, exposures, installed)
        if action is not None:
            actions.append(action)
    actions.sort(key=lambda row: (-row[0], row[1]["deployment_id"], row[1]["package"]))
    selected = [action for _, action in actions[:slots]]
    if len(selected) < slots:
        selected += _proactive_actions(state, day, slots - len(selected), selected)
    return selected
