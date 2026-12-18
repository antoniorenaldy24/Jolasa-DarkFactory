"""Compare dependency-compatible plans by present and near-term exposure loss."""
from __future__ import annotations

from dependencies import requirement_problem
from exposures import fix_by
from validation import inside, version


IMMEDIATE_WEIGHT = 1
ALTERNATIVE_ENTRIES = 32
BEAM_CANDIDATES = 64
BEAM_WIDTH = 16
BEAM_RESULTS = 6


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


def _horizon_loss(state, day: int, upgrades: list[dict]) -> float:
    """Expected loss through each deployment's next window."""
    from planner import _expected_weight

    moved = {_identity(row): row["version"] for row in upgrades}
    horizons = {}

    def days(deployment_id: str):
        if deployment_id not in horizons:
            deployment = state.deployments[deployment_id]
            following = day + next(offset for offset in range(1, 8)
                                   if (day + offset) % 7 in deployment["windows"])
            horizons[deployment_id] = range(day, following)
        return horizons[deployment_id]

    total = 0.0
    for (deployment_id, advisory_id), exposure in state.exposures.items():
        advisory = state.advisories[advisory_id]
        identity = (deployment_id, advisory["ecosystem"], advisory["package"])
        target = moved.get(identity)
        if target is None or inside(target, advisory["ranges"], advisory["ecosystem"]):
            total += sum(_expected_weight(state, exposure, day, future)
                         for future in days(deployment_id))
    for (deployment_id, ecosystem, name), target in moved.items():
        for advisory_id in state.by_package.get((ecosystem, name), ()):
            if (deployment_id, advisory_id) in state.exposures:
                continue
            advisory = state.advisories[advisory_id]
            if inside(target, advisory["ranges"], ecosystem):
                exposure = {"deployment_id": deployment_id, "advisory_id": advisory_id,
                            "fix_by": fix_by(day, advisory["severity"])}
                total += sum(_expected_weight(state, exposure, day, future)
                             for future in days(deployment_id))
    return total


def _value(state, day: int, upgrades: list[dict]) -> float:
    """Rank plans by immediate loss plus expected exposure until their next window."""
    return IMMEDIATE_WEIGHT * _loss(state, day, upgrades) + _horizon_loss(state, day, upgrades)


def _candidates(state, slots: int, entries: list[dict]) -> list[list[dict]]:
    """Collect fewest-upgrade closing sets, including alternative targets for one exposure."""
    from dependency_planner import _find_set

    result, seen = [], set()

    def add(additions: list[dict]) -> None:
        if not additions:
            return
        marker = _signature(additions)
        if marker not in seen:
            seen.add(marker)
            result.append(additions)

    for entry in entries:
        if entry["closing"]:
            add(_find_set(state, slots, [], entry, set()))
        if len(result) >= 64:
            return result[:64]

    # The oldest repair can enter another advisory's range. Keep a few newer alternatives,
    # including the newest closing target, without starving lower-weight exposures of their
    # primary candidate above.
    for entry in entries[:ALTERNATIVE_ENTRIES]:
        closing = entry["closing"]
        alternatives = closing[1:4] + closing[-1:]
        for target in alternatives:
            variant = {**entry, "closing": [target]}
            add(_find_set(state, slots, [], variant, set()))
            if len(result) >= 96:
                return result
    return result


def _greedy_selection(state, day: int, slots: int, candidates: list[list[dict]]) -> list[dict]:
    """The largest marginal gain first, as a fast always-available candidate."""
    from dependency_planner import _cost

    selected: list[dict] = []
    selected_value = _value(state, day, selected)
    for _ in range(len(candidates)):
        best = None
        for candidate in candidates:
            merged = _merge(state, slots, selected, candidate)
            if merged is None:
                continue
            value = _value(state, day, merged)
            gain = selected_value - value
            if gain <= 0:
                continue
            key = (-gain, _cost(merged), _signature(merged))
            if best is None or key < best[0]:
                best = key, merged, value
        if best is None:
            break
        _, selected, selected_value = best
    return selected


def _beam_selections(state, day: int, slots: int,
                     candidates: list[list[dict]]) -> list[list[dict]]:
    """Retain diverse partial plans so an expensive early gain cannot crowd out two better ones."""
    from dependency_planner import _cost

    empty_value = _value(state, day, [])
    beam = [(empty_value, 0, (), [])]
    for candidate in candidates[:BEAM_CANDIDATES]:
        additions = []
        for _, _, _, current in beam:
            merged = _merge(state, slots, current, candidate)
            if merged is None:
                continue
            marker = _signature(merged)
            additions.append((_value(state, day, merged), _cost(merged), marker, merged))
        if not additions:
            continue
        unique = {row[2]: row for row in beam + additions}
        beam = sorted(unique.values(), key=lambda row: row[:3])[:BEAM_WIDTH]
    return [row[3] for row in beam[:BEAM_RESULTS] if row[3]]


def improve_plan(state, day: int, slots: int, baseline: list[dict],
                 allow_repairs: bool) -> list[dict]:
    """Complete promising selections and retain the lowest present-plus-horizon loss."""
    from dependency_planner import _entries, _walk_plan

    candidates = _candidates(state, slots, _entries(state, day))
    if not candidates:
        return baseline
    selections = [_greedy_selection(state, day, slots, candidates)]
    selections.extend(_beam_selections(state, day, slots, candidates))
    best = baseline
    best_loss = _loss(state, day, baseline)
    best_value = _value(state, day, baseline)
    for selected in selections:
        if not selected:
            continue
        completed = _walk_plan(state, day, slots, allow_repairs, initial=selected)
        loss = _loss(state, day, completed)
        value = _value(state, day, completed)
        if value < best_value or (value == best_value and loss < best_loss):
            best, best_loss, best_value = completed, loss, value
    return best
