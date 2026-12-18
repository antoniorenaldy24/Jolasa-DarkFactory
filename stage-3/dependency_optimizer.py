"""Loss-minimizing target selection for deployments with release requirements."""
from __future__ import annotations

from dependency_planner import _upgrade, complete_plan
from exposures import fix_by
from validation import inside, version


def _horizon(deployment: dict, day: int) -> range:
    following = day + next(offset for offset in range(1, 8)
                           if (day + offset) % 7 in deployment["windows"])
    return range(day, following)


def _target_order(state, day: int, entry: dict, exposed: dict) -> list[str]:
    """Rank every newer release by its effect on all advisories for that package."""
    from planner import _expected_weight

    deployment, key = entry["deployment"], entry["key"]
    deployment_id = deployment["deployment_id"]
    current = {advisory_id: exposure
               for advisory_id, exposure in exposed.get(deployment_id, {}).items()
               if (exposure["ecosystem"], exposure["package"]) == key}
    days = _horizon(deployment, day)
    before = sum(_expected_weight(state, exposure, day, future)
                 for exposure in current.values() for future in days)

    def target_key(target):
        after = 0.0
        for advisory_id in state.by_package.get(key, ()):
            advisory = state.advisories[advisory_id]
            if not inside(target["version"], advisory["ranges"], key[0]):
                continue
            exposure = current.get(advisory_id)
            if exposure is None:
                exposure = {"deployment_id": deployment_id, "advisory_id": advisory_id,
                            "fix_by": fix_by(day, advisory["severity"])}
            after += sum(_expected_weight(state, exposure, day, future) for future in days)
        return after - before, version(target["version"], key[0]), target["version"]

    return [row["version"] for row in sorted(entry["targets"], key=target_key)]


def _preferred_entries(state, day: int, entries: list[dict]) -> list[dict]:
    """Share whole-package target values with coordinated dependency searches."""
    exposed = {}
    for (deployment_id, advisory_id), exposure in state.exposures.items():
        exposed.setdefault(deployment_id, {})[advisory_id] = exposure
    orders = {}
    for entry in entries:
        deployment_id = entry["deployment"]["deployment_id"]
        deployment_orders = orders.setdefault(deployment_id, {})
        if entry["key"] not in deployment_orders:
            deployment_orders[entry["key"]] = _target_order(state, day, entry, exposed)
    preferred = []
    for entry in entries:
        deployment_id = entry["deployment"]["deployment_id"]
        target_order = orders[deployment_id]
        rank = {text: index for index, text in enumerate(target_order[entry["key"]])}
        closing = sorted(entry["closing"], key=lambda row: rank[row["version"]])
        preferred.append({**entry, "closing": closing, "target_order": target_order})
    return preferred


def optimized_plan(state, day: int, slots: int, entries: list[dict]) -> list[dict]:
    """Choose valuable targets during the streaming walk, without eager set enumeration."""
    entries = _preferred_entries(state, day, entries)
    return complete_plan(state, day, slots, entries, [], set())
