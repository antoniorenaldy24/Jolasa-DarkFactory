"""Deterministic daily planning, with the documented starting policy retained as a baseline."""
from __future__ import annotations

from exposures import fix_by
from validation import inside, version


def exposure_weight(state, exposure: dict, day: int) -> int:
    advisory = state.advisories[exposure["advisory_id"]]
    deployment = state.deployments[exposure["deployment_id"]]
    criticality = state.criticality_at(deployment, day)
    exploited = advisory["exploited_day"] is not None and advisory["exploited_day"] <= day
    overdue = day > exposure["fix_by"]
    return criticality * advisory["severity"] * (10 if exploited else 1) * (5 if overdue else 1)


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


def starting_plan(state, day: int, slots: int) -> list[dict]:
    """The section 14 starting policy, kept for deterministic benchmark comparisons."""
    if slots == 0:
        return []
    candidates = []
    frozen = _frozen(state, day)
    for (deployment_id, advisory_id), exposure in state.exposures.items():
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


def _best_action(state, day: int, deployment: dict, ecosystem: str, name: str,
                 exposures: list[dict], installed: str, allowed_slots=None):
    """Choose the lowest-residual-cost target, optionally within existing slots."""
    next_window = day + next(offset for offset in range(1, 8)
                             if (day + offset) % 7 in deployment["windows"])
    days = range(day, next_window)
    current = {exposure["advisory_id"]: exposure for exposure in exposures}
    current_cost = sum(exposure_weight(state, exposure, future)
                       for exposure in exposures for future in days)
    best = None
    installed_version = version(installed, ecosystem)
    for row in state.releases_for(ecosystem, name):
        if _yanked(state, row):
            continue
        target = row["version"]
        target_version = version(target, ecosystem)
        upgrade = {"deployment_id": deployment["deployment_id"], "ecosystem": ecosystem,
                   "package": name, "version": target}
        if allowed_slots is not None and _slot_key(upgrade) not in allowed_slots:
            continue
        if target_version <= installed_version:
            continue
        if all(inside(target, state.advisories[exposure["advisory_id"]]["ranges"], ecosystem)
               for exposure in exposures):
            continue
        target_cost = 0
        for advisory_id in state.by_package.get((ecosystem, name), ()):
            advisory = state.advisories[advisory_id]
            if not inside(target, advisory["ranges"], ecosystem):
                continue
            exposure = current.get(advisory_id)
            if exposure is None:
                exposure = {"deployment_id": deployment["deployment_id"],
                            "advisory_id": advisory_id,
                            "fix_by": fix_by(day, advisory["severity"])}
            target_cost += sum(exposure_weight(state, exposure, future) for future in days)
        value = current_cost - target_cost
        release_day = row["day"]
        if (best is None or value > best[0]
                or (value == best[0] and (release_day > best[3]
                    or (release_day == best[3] and target_version < best[1])))):
            best = (value, target_version, target, release_day, upgrade)
    if best is None:
        return None
    return best[0], best[4]


def make_plan(state, day: int, slots: int) -> list[dict]:
    """Maximize exposure loss avoided before each deployment's next maintenance window."""
    if slots == 0:
        return []
    grouped = {}
    frozen = _frozen(state, day)
    for (deployment_id, _), exposure in state.exposures.items():
        deployment = state.deployments.get(deployment_id)
        if deployment is not None and deployment_id not in frozen \
                and day % 7 in deployment["windows"]:
            identity = (deployment_id, exposure["ecosystem"], exposure["package"])
            grouped.setdefault(identity, []).append(exposure)
    actions = []
    pending = {}
    for (deployment_id, ecosystem, name), exposures in grouped.items():
        deployment = state.deployments[deployment_id]
        installed = next((row["version"] for row in deployment["packages"]
                          if row["ecosystem"] == ecosystem and row["package"] == name), None)
        if installed is None:
            continue
        identity = (deployment_id, ecosystem, name)
        pending[identity] = (deployment, exposures, installed)
        action = _best_action(state, day, deployment, ecosystem, name, exposures, installed)
        if action is not None:
            actions.append(action)
    actions.sort(key=lambda row: (-row[0], row[1]["deployment_id"],
                                  row[1]["ecosystem"], row[1]["package"]))
    upgrades, slot_keys = [], set()
    for _, action in actions:
        slot_key = _slot_key(action)
        if slot_key not in slot_keys and len(slot_keys) >= slots:
            identity = (action["deployment_id"], action["ecosystem"], action["package"])
            deployment, exposures, installed = pending[identity]
            alternative = _best_action(state, day, deployment, action["ecosystem"],
                                       action["package"], exposures, installed,
                                       allowed_slots=slot_keys)
            if alternative is None:
                continue
            action = alternative[1]
            slot_key = _slot_key(action)
        upgrades.append(action)
        slot_keys.add(slot_key)
    return upgrades
