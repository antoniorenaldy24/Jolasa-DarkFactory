"""Deterministic daily planning, with the documented starting policy retained as a baseline."""
from __future__ import annotations

import heapq
import math

from exposures import accepted_until, exposure_weight, fix_by
from validation import inside, version


def _expected_weight(state, exposure: dict, day: int, future: int) -> float:
    """Risk-adjust future loss by the chance of exploitation not yet observed."""
    weight = exposure_weight(state, exposure, future)
    advisory = state.advisories[exposure["advisory_id"]]
    if future == day or advisory["exploited_day"] is not None:
        return weight
    probability = advisory["likelihood"] / 1000

    def cumulative(at: int) -> float:
        elapsed = at - advisory["published_day"]
        return 0.0 if elapsed <= 0 else 1 - math.exp(-elapsed / 10)

    before = cumulative(day)
    chance = probability * (cumulative(future) - before) / (1 - probability * before)
    return weight * (1 + 9 * chance)


def _frozen(state, day: int) -> set[str]:
    return {row["deployment_id"] for row in state.freezes
            if row["from"] <= day <= row["until"]}


def _yanked(state, release: dict) -> bool:
    ecosystem = release["ecosystem"]
    identity = (ecosystem, release["package"], version(release["version"], ecosystem))
    return identity in state.yanks


def _slot_key(upgrade: dict) -> tuple:
    ecosystem = upgrade["ecosystem"]
    if ecosystem == "plain":
        return ecosystem, upgrade["deployment_id"], upgrade["package"]
    canonical = version(upgrade["version"], ecosystem)
    return "shared", ecosystem, upgrade["package"], canonical


def _closing(state, exposure: dict, installed: str) -> list[dict]:
    ecosystem = exposure["ecosystem"]
    advisory = state.advisories[exposure["advisory_id"]]
    return [row for row in state.releases_for(ecosystem, exposure["package"])
            if not _yanked(state, row)
            and version(row["version"], ecosystem) > version(installed, ecosystem)
            and not inside(row["version"], advisory["ranges"], ecosystem)]


def _has_requirements(state) -> bool:
    return any(row.get("requires") for versions in state.releases.values()
               for row in versions.values())


def starting_plan(state, day: int, slots: int) -> list[dict]:
    """The section 14 starting policy, kept for deterministic benchmark comparisons."""
    if slots == 0:
        return []
    if _has_requirements(state):
        from dependency_planner import starting_plan as dependency_starting_plan
        return dependency_starting_plan(state, day, slots)
    candidates = []
    frozen = _frozen(state, day)
    for (deployment_id, advisory_id), exposure in state.exposures.items():
        if accepted_until(state, exposure, day) is not None:
            continue
        deployment = state.deployments.get(deployment_id)
        if deployment is None or deployment_id in frozen or day % 7 not in deployment["windows"]:
            continue
        installed = next((row["version"] for row in deployment["packages"]
                          if row["ecosystem"] == exposure["ecosystem"]
                          and row["package"] == exposure["package"]), None)
        if installed is None:
            continue
        closing = _closing(state, exposure, installed)
        if closing:
            candidates.append((exposure_weight(state, exposure, day), deployment_id,
                               advisory_id, exposure["ecosystem"], exposure["package"], closing))
    candidates.sort(key=lambda row: (-row[0], row[1], row[2]))
    upgrades, used, slot_keys = [], set(), set()
    for _, deployment_id, _, ecosystem, name, closing in candidates:
        identity = (deployment_id, ecosystem, name)
        if identity in used:
            continue
        for target in sorted(closing, key=lambda row: version(row["version"], ecosystem)):
            upgrade = {"deployment_id": deployment_id, "ecosystem": ecosystem,
                       "package": name, "version": target["version"]}
            slot_key = _slot_key(upgrade)
            if slot_key in slot_keys or len(slot_keys) < slots:
                upgrades.append(upgrade)
                used.add(identity)
                slot_keys.add(slot_key)
                break
    return upgrades


def _preference(option: tuple) -> tuple:
    """Target preference within one deployment/package: value, recency, then oldest fit."""
    value, release_day, canonical, upgrade = option
    return -value, release_day, canonical, upgrade["version"]


def _order(option: tuple) -> tuple:
    """A total deterministic order that compares canonical versions only within a package."""
    value, release_day, canonical, upgrade = option
    return (-value, upgrade["deployment_id"], upgrade["ecosystem"], upgrade["package"],
            -release_day, canonical, upgrade["version"])


def _horizon_days(state, deployment: dict, day: int) -> range:
    """Days until the next window that is not already known to be frozen."""
    deployment_id = deployment["deployment_id"]
    for offset in range(1, 181):
        future = day + offset
        if future % 7 in deployment["windows"] and deployment_id not in _frozen(state, future):
            return range(day, future)
    return range(day, day + 180)


def _action_options(state, day: int, deployment: dict, ecosystem: str, name: str,
                    exposures: list[dict], installed: str) -> dict[tuple, tuple]:
    """Value every eligible target, retaining the best action for each slot it can use."""
    days = _horizon_days(state, deployment, day)
    current = {exposure["advisory_id"]: exposure for exposure in exposures}
    current_cost = sum(_expected_weight(state, exposure, day, future)
                       for exposure in exposures for future in days)
    options = {}
    installed_version = version(installed, ecosystem)
    for row in state.releases_for(ecosystem, name):
        if _yanked(state, row):
            continue
        target = row["version"]
        target_version = version(target, ecosystem)
        if target_version <= installed_version:
            continue
        if all(inside(target, state.advisories[exposure["advisory_id"]]["ranges"], ecosystem)
               for exposure in exposures):
            continue
        target_cost = 0
        for advisory_id in state.by_package.get((ecosystem, name), ()):
            advisory = state.advisories[advisory_id]
            if advisory["withdrawn_day"] is not None:
                continue
            if not inside(target, advisory["ranges"], ecosystem):
                continue
            exposure = current.get(advisory_id)
            if exposure is None:
                exposure = {"deployment_id": deployment["deployment_id"],
                            "advisory_id": advisory_id,
                            "fix_by": fix_by(day, advisory["severity"])}
            target_cost += sum(_expected_weight(state, exposure, day, future) for future in days)
        upgrade = {"deployment_id": deployment["deployment_id"], "ecosystem": ecosystem,
                   "package": name, "version": target}
        option = (current_cost - target_cost, row["day"], target_version, upgrade)
        slot_key = _slot_key(upgrade)
        previous = options.get(slot_key)
        if previous is None or _preference(option) < _preference(previous):
            options[slot_key] = option
    return options


def _allocate(candidates: dict[tuple, dict[tuple, tuple]], slots: int) -> list[dict]:
    """Activate shared targets by aggregate gain, then fill every usable remaining slot."""
    by_slot = {}
    for identity, options in candidates.items():
        for slot_key, option in options.items():
            by_slot.setdefault(slot_key, []).append((identity, option))
    chosen, selected = {}, set()
    while len(selected) < slots:
        best_key, best_gain, best_tie = None, 0, None
        for slot_key, rows in by_slot.items():
            if slot_key in selected:
                continue
            gain = 0
            for identity, option in rows:
                current = chosen.get(identity)
                base = current[0] if current is not None else 0
                gain += max(0, option[0] - base)
            if gain <= 0:
                continue
            tie = min(_order(option) for _, option in rows)
            if gain > best_gain or (gain == best_gain and (best_tie is None or tie < best_tie)):
                best_key, best_gain, best_tie = slot_key, gain, tie
        if best_key is None:
            break
        for identity, option in by_slot[best_key]:
            current = chosen.get(identity)
            if option[0] > 0 and (current is None or _preference(option) < _preference(current)):
                chosen[identity] = option
        # Reassignment can orphan a target; do not charge for a slot nobody uses.
        selected = {_slot_key(option[3]) for option in chosen.values()}

    # Low-value actions still fill an underfull plan (rule 4); an already-active shared
    # target remains available to every deployment even when no new slot can be activated.
    heap = []
    for identity, options in candidates.items():
        if identity in chosen:
            continue
        ordered = sorted(options.items(), key=lambda pair: _preference(pair[1]))
        if ordered:
            heapq.heappush(heap, (_order(ordered[0][1]), identity, 0, ordered))
    while heap:
        _, identity, index, ordered = heapq.heappop(heap)
        if identity in chosen:
            continue
        slot_key, option = ordered[index]
        if slot_key not in selected and len(selected) >= slots:
            if index + 1 < len(ordered):
                following = ordered[index + 1]
                heapq.heappush(heap, (_order(following[1]), identity, index + 1, ordered))
            continue
        chosen[identity] = option
        selected.add(slot_key)
    return [option[3] for _, option in sorted(chosen.items(), key=lambda row: _order(row[1]))]


def _preventive_upgrades(state, day: int, slots: int, upgrades: list[dict]) -> list[dict]:
    """Spend otherwise unused slots moving never-advised packages off old releases."""
    used = {(row["deployment_id"], row["ecosystem"], row["package"]) for row in upgrades}
    slot_keys = {_slot_key(row) for row in upgrades}
    frozen = _frozen(state, day)
    groups = {}
    for deployment in state.deployments.values():
        deployment_id = deployment["deployment_id"]
        if deployment_id in frozen or day % 7 not in deployment["windows"]:
            continue
        for installed in deployment["packages"]:
            ecosystem, name = installed["ecosystem"], installed["package"]
            identity = (deployment_id, ecosystem, name)
            if identity in used or state.by_package.get((ecosystem, name)):
                continue
            installed_version = version(installed["version"], ecosystem)
            targets = [row for row in state.releases_for(ecosystem, name)
                       if not _yanked(state, row)
                       and version(row["version"], ecosystem) > installed_version]
            # Very old installs are often below future advisory ranges; leave them in place.
            if not targets or len(targets) > 3:
                continue
            target = max(targets, key=lambda row: version(row["version"], ecosystem))
            upgrade = {"deployment_id": deployment_id, "ecosystem": ecosystem,
                       "package": name, "version": target["version"]}
            groups.setdefault(_slot_key(upgrade), []).append(
                (deployment["criticality"], identity, upgrade))
    ordered = sorted(groups.items(), key=lambda pair: (
        -sum(value for value, _, _ in pair[1]),
        min((row["deployment_id"], row["ecosystem"], row["package"], row["version"])
            for _, _, row in pair[1])))
    for slot_key, rows in ordered:
        if slot_key not in slot_keys and len(slot_keys) >= slots:
            continue
        for _, identity, upgrade in rows:
            if identity not in used:
                upgrades.append(upgrade)
                used.add(identity)
        slot_keys.add(slot_key)
    return upgrades


def make_plan(state, day: int, slots: int) -> list[dict]:
    """Maximize exposure loss avoided, coordinating targets that can share a slot."""
    if slots == 0:
        return []
    if _has_requirements(state):
        from dependency_planner import dependency_plan
        return dependency_plan(state, day, slots)
    grouped = {}
    frozen = _frozen(state, day)
    for (deployment_id, _), exposure in state.exposures.items():
        if accepted_until(state, exposure, day) is not None:
            continue
        deployment = state.deployments.get(deployment_id)
        if deployment is not None and deployment_id not in frozen \
                and day % 7 in deployment["windows"]:
            identity = (deployment_id, exposure["ecosystem"], exposure["package"])
            grouped.setdefault(identity, []).append(exposure)
    candidates = {}
    for (deployment_id, ecosystem, name), exposures in grouped.items():
        deployment = state.deployments[deployment_id]
        installed = next((row["version"] for row in deployment["packages"]
                          if row["ecosystem"] == ecosystem and row["package"] == name), None)
        if installed is None:
            continue
        options = _action_options(state, day, deployment, ecosystem, name, exposures, installed)
        if options:
            candidates[(deployment_id, ecosystem, name)] = options
    upgrades = _allocate(candidates, slots)
    return _preventive_upgrades(state, day, slots, upgrades)
