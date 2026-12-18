"""Compare dependency-compatible closing sets by their combined immediate loss reduction."""
from __future__ import annotations

from dependencies import requirement_problem
from exposures import fix_by
from validation import inside, version


def _identity(row: dict) -> tuple:
    return row["deployment_id"], row["ecosystem"], row["package"]


def _signature(upgrades: list[dict]) -> tuple:
    return tuple(sorted((row["deployment_id"], row["ecosystem"], row["package"],
                         version(row["version"], row["ecosystem"]), row["version"])
                        for row in upgrades))


def _merge(state, slots: int, current: list[dict], candidate: list[dict]):
    """Join two valid sets unless they move one package differently or break a requirement."""
    from dependency_planner import _cost

    merged = list(current)
    present = {_identity(row): row for row in merged}
    affected = set()
    for row in candidate:
        identity = _identity(row)
        previous = present.get(identity)
        if previous is not None:
            if version(previous["version"], row["ecosystem"]) != \
                    version(row["version"], row["ecosystem"]):
                return None
            continue
        merged.append(row)
        present[identity] = row
        affected.add(row["deployment_id"])
    if len(merged) == len(current) or _cost(merged) > slots:
        return None
    for deployment_id in affected:
        deployment = state.deployments[deployment_id]
        if requirement_problem(state, deployment, merged) is not None:
            return None
    return merged


def _loss(state, day: int, upgrades: list[dict]) -> int:
    """Post-plan day's weight, including exposures an upgrade would newly open."""
    from dependency_planner import _weight

    moved = {_identity(row): row["version"] for row in upgrades}
    total = 0
    for (deployment_id, advisory_id), exposure in state.exposures.items():
        advisory = state.advisories[advisory_id]
        identity = (deployment_id, advisory["ecosystem"], advisory["package"])
        target = moved.get(identity)
        if target is None or inside(target, advisory["ranges"], advisory["ecosystem"]):
            total += _weight(state, exposure, day)
    for (deployment_id, ecosystem, name), target in moved.items():
        for advisory_id in state.by_package.get((ecosystem, name), ()):
            if (deployment_id, advisory_id) in state.exposures:
                continue
            advisory = state.advisories[advisory_id]
            if inside(target, advisory["ranges"], ecosystem):
                exposure = {"deployment_id": deployment_id, "advisory_id": advisory_id,
                            "fix_by": fix_by(day, advisory["severity"])}
                total += _weight(state, exposure, day)
    return total


def _candidates(state, slots: int, entries: list[dict]) -> list[list[dict]]:
    """Collect each exposure's fewest-upgrade closing set, including coordinated cascades."""
    from dependency_planner import _find_set

    result, seen = [], set()
    for entry in entries:
        if not entry["closing"]:
            continue
        additions = _find_set(state, slots, [], entry, set())
        if not additions:
            continue
        marker = _signature(additions)
        if marker not in seen:
            seen.add(marker)
            result.append(additions)
        if len(result) >= 64:
            break
    return result


def improve_plan(state, day: int, slots: int, baseline: list[dict],
                 allow_repairs: bool) -> list[dict]:
    """Use a strictly better full plan, otherwise retain the corrected starting walk exactly."""
    from dependency_planner import _cost, _entries, _walk_plan

    candidates = _candidates(state, slots, _entries(state, day))
    if not candidates:
        return baseline
    selected: list[dict] = []
    selected_loss = _loss(state, day, selected)
    for _ in range(len(candidates)):
        best = None
        for candidate in candidates:
            merged = _merge(state, slots, selected, candidate)
            if merged is None:
                continue
            loss = _loss(state, day, merged)
            gain = selected_loss - loss
            if gain <= 0:
                continue
            key = (-gain, _cost(merged), _signature(merged))
            if best is None or key < best[0]:
                best = key, merged, loss
        if best is None:
            break
        _, selected, selected_loss = best
    if not selected:
        return baseline
    completed = _walk_plan(state, day, slots, allow_repairs, initial=selected)
    return completed if _loss(state, day, completed) < _loss(state, day, baseline) else baseline
