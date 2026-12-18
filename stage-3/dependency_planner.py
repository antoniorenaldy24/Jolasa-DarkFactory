"""Planning with release requirements and simultaneous deployment upgrades."""
from __future__ import annotations

from dependencies import requirement_problem, unheld_requirements
from validation import inside, version


def _slot_key(upgrade: dict) -> tuple:
    ecosystem = upgrade["ecosystem"]
    if ecosystem == "plain":
        return ecosystem, upgrade["deployment_id"], upgrade["package"]
    return "shared", ecosystem, upgrade["package"], version(upgrade["version"], ecosystem)


def _cost(upgrades: list[dict]) -> int:
    return len({_slot_key(row) for row in upgrades})


def _yanked(state, release: dict) -> bool:
    identity = (release["ecosystem"], release["package"],
                version(release["version"], release["ecosystem"]))
    return identity in state.yanks


def _targets(state, key: tuple, installed: str) -> list[dict]:
    ecosystem, name = key
    current = version(installed, ecosystem)
    return sorted((row for row in state.releases_for(ecosystem, name)
                   if not _yanked(state, row) and version(row["version"], ecosystem) > current),
                  key=lambda row: version(row["version"], ecosystem))


def _weight(state, exposure: dict, day: int) -> int:
    advisory = state.advisories[exposure["advisory_id"]]
    deployment = state.deployments[exposure["deployment_id"]]
    exploited = advisory["exploited_day"] is not None and advisory["exploited_day"] <= day
    return (state.criticality_at(deployment, day) * advisory["severity"]
            * (10 if exploited else 1) * (5 if day > exposure["fix_by"] else 1))


def _entries(state, day: int) -> list[dict]:
    frozen = {row["deployment_id"] for row in state.freezes
              if row["from"] <= day <= row["until"]}
    entries = []
    for (deployment_id, advisory_id), exposure in state.exposures.items():
        deployment = state.deployments.get(deployment_id)
        if deployment is None or deployment_id in frozen \
                or day % 7 not in deployment["windows"]:
            continue
        key = (exposure["ecosystem"], exposure["package"])
        installed = next((row["version"] for row in deployment["packages"]
                          if (row["ecosystem"], row["package"]) == key), None)
        if installed is None:
            continue
        targets = _targets(state, key, installed)
        if not targets:
            continue
        advisory = state.advisories[advisory_id]
        closing = [row for row in targets
                   if not inside(row["version"], advisory["ranges"], key[0])]
        entries.append({"exposure": exposure, "deployment": deployment, "key": key,
                        "installed": installed, "targets": targets, "closing": closing})
    entries.sort(key=lambda row: (-_weight(state, row["exposure"], day),
                                  row["exposure"]["deployment_id"],
                                  row["exposure"]["advisory_id"]))
    return entries


def _upgrade(deployment_id: str, key: tuple, target: dict) -> dict:
    return {"deployment_id": deployment_id, "ecosystem": key[0],
            "package": key[1], "version": target["version"]}


def _identity(deployment_id: str, key: tuple) -> tuple:
    return deployment_id, key[0], key[1]


def _can_add(state, slots: int, upgrades: list[dict], candidate: dict, used: set) -> bool:
    identity = _identity(candidate["deployment_id"],
                         (candidate["ecosystem"], candidate["package"]))
    if identity in used or _cost(upgrades + [candidate]) > slots:
        return False
    deployment = state.deployments[candidate["deployment_id"]]
    return requirement_problem(state, deployment, upgrades + [candidate]) is None


def _find_set(state, slots: int, upgrades: list[dict], entry: dict, used: set):
    """Find a compatible set with the fewest upgrades that closes one exposure."""
    deployment = entry["deployment"]
    deployment_id = deployment["deployment_id"]
    blocked = {key for did, ecosystem, name in used
               if did == deployment_id for key in [(ecosystem, name)]}
    running = {(row["ecosystem"], row["package"]): row["version"]
               for row in deployment["packages"]}
    seen = set()

    def extra(chosen: dict) -> list[dict]:
        return [_upgrade(deployment_id, key, {"version": target})
                for key, target in chosen.items()]

    def newer(key: tuple) -> list[dict]:
        if key in blocked or key not in running:
            return []
        rows = _targets(state, key, running[key])
        preferred = entry.get("target_order", {}).get(key)
        if preferred:
            rank = {text: index for index, text in enumerate(preferred)}
            rows.sort(key=lambda row: rank.get(row["version"], len(rank)))
        return rows

    def signature(chosen: dict):
        return frozenset((key, version(text, key[0])) for key, text in chosen.items())

    key = entry["key"]
    if _identity(deployment_id, key) in used:
        return None
    queue = []
    for target in entry["closing"]:
        chosen = {key: target["version"]}
        seen.add(signature(chosen))
        queue.append(chosen)
    index = 0
    while index < len(queue) and index < 5000:
        chosen = queue[index]
        index += 1
        additions = extra(chosen)
        if _cost(upgrades + additions) > slots:
            continue
        problem = requirement_problem(state, deployment, upgrades + additions)
        if problem is None:
            return additions
        holder, dependency, requirement = problem
        options = []
        if dependency not in chosen:
            options.extend((dependency, row) for row in newer(dependency)
                           if inside(row["version"], [requirement["range"]], dependency[0]))
        if holder not in chosen:
            options.extend((holder, row) for row in newer(holder))
        for option, target in options:
            following = {**chosen, option: target["version"]}
            marker = signature(following)
            if marker not in seen:
                seen.add(marker)
                queue.append(following)
    return None


def _repair(state, slots: int, upgrades: list[dict], entry: dict, used: set):
    """Offer an oldest compatible repair when an exposure has no closing upgrade."""
    deployment = entry["deployment"]
    deployment_id = deployment["deployment_id"]
    key = entry["key"]
    if _identity(deployment_id, key) in used:
        return None
    problems = unheld_requirements(state, deployment, upgrades)
    if not any(key in (holder, dependency) for holder, dependency, _ in problems):
        return None
    for target in entry["targets"]:
        candidate = _upgrade(deployment_id, key, target)
        if _can_add(state, slots, upgrades, candidate, used):
            return candidate
    return None


def _shared_full(state, slots: int, entries: list[dict], upgrades: list[dict],
                 used: set) -> list[dict]:
    """Reuse active shared targets once, without restarting an already full plan."""
    active = {_slot_key(row) for row in upgrades}
    for entry in entries:
        deployment_id = entry["deployment"]["deployment_id"]
        key = entry["key"]
        if _identity(deployment_id, key) in used:
            continue
        closing = [target for target in entry["closing"]
                   if _slot_key(_upgrade(deployment_id, key, target)) in active]
        if not closing:
            continue
        added = False
        for target in closing:
            candidate = _upgrade(deployment_id, key, target)
            if _can_add(state, slots, upgrades, candidate, used):
                upgrades.append(candidate)
                used.add(_identity(deployment_id, key))
                added = True
                break
        if added:
            continue
        additions = _find_set(state, slots, upgrades, {**entry, "closing": closing}, used)
        if additions:
            upgrades.extend(additions)
            for row in additions:
                used.add(_identity(row["deployment_id"],
                                   (row["ecosystem"], row["package"])))
    return upgrades


def _walk(state, slots: int, entries: list[dict], upgrades: list[dict], used: set,
          allow_repairs: bool, prefer_sets: bool = False) -> list[dict]:
    """Complete a plan, optionally coordinating a preferred target before falling back."""
    while True:
        if allow_repairs and _cost(upgrades) >= slots:
            return _shared_full(state, slots, entries, upgrades, used)
        # The starting walk may reuse shared slot groups even at full capacity.
        added = False
        for entry in entries:
            deployment_id = entry["deployment"]["deployment_id"]
            key = entry["key"]
            if _identity(deployment_id, key) in used:
                continue
            for target in entry["closing"]:
                candidate = _upgrade(deployment_id, key, target)
                if _can_add(state, slots, upgrades, candidate, used):
                    upgrades.append(candidate)
                    used.add(_identity(deployment_id, key))
                    added = True
                    break
                if prefer_sets and _cost(upgrades + [candidate]) <= slots:
                    additions = _find_set(state, slots, upgrades,
                                          {**entry, "closing": [target]}, used)
                    if additions:
                        upgrades.extend(additions)
                        for row in additions:
                            used.add(_identity(row["deployment_id"],
                                               (row["ecosystem"], row["package"])))
                        added = True
                        break
            if added:
                break
        if added:
            continue

        for entry in entries:
            additions = _find_set(state, slots, upgrades, entry, used)
            if additions:
                upgrades.extend(additions)
                for row in additions:
                    used.add(_identity(row["deployment_id"],
                                       (row["ecosystem"], row["package"])))
                added = True
                break
        if added:
            continue

        if allow_repairs:
            for entry in entries:
                candidate = _repair(state, slots, upgrades, entry, used)
                if candidate is not None:
                    upgrades.append(candidate)
                    used.add(_identity(candidate["deployment_id"],
                                       (candidate["ecosystem"], candidate["package"])))
                    added = True
                    break
        if not added:
            break
    return upgrades


def complete_plan(state, day: int, slots: int, entries: list[dict],
                  upgrades: list[dict], used: set) -> list[dict]:
    """Fill every useful remaining slot without violating rule 4."""
    del day
    return _walk(state, slots, entries, upgrades, used, True, prefer_sets=True)


def dependency_plan(state, day: int, slots: int, allow_repairs: bool = True) -> list[dict]:
    """Optimize loss, or replay the starting walk for benchmark comparisons."""
    if slots == 0:
        return []
    entries = _entries(state, day)
    if allow_repairs:
        from dependency_optimizer import optimized_plan
        return optimized_plan(state, day, slots, entries)
    return _walk(state, slots, entries, [], set(), False)


def starting_plan(state, day: int, slots: int) -> list[dict]:
    """The stage-3 starting policy, without discretionary non-closing repairs."""
    return dependency_plan(state, day, slots, allow_repairs=False)
