"""Release requirements and whether they hold on a deployment."""
from __future__ import annotations

from validation import inside


def release_requirements(state, installed: dict) -> list[dict]:
    """Return the requirements listed by the release of an installed package."""
    release = state.release_for(installed["ecosystem"], installed["package"],
                                installed["version"])
    return [] if release is None else release.get("requires", [])


def requirement_holds(deployment: dict, ecosystem: str, requirement: dict) -> bool:
    """A requirement holds only when its package runs at a version inside its range."""
    installed = next((row for row in deployment["packages"]
                      if row["ecosystem"] == ecosystem
                      and row["package"] == requirement["package"]), None)
    return installed is not None and inside(installed["version"], [requirement["range"]],
                                            ecosystem)


def deployment_requirements(state, deployment: dict) -> list[tuple[dict, dict, bool]]:
    """List each installed release's requirements with its current hold status."""
    return [(installed, requirement, requirement_holds(deployment, installed["ecosystem"],
                                                       requirement))
            for installed in deployment["packages"]
            for requirement in release_requirements(state, installed)]


def running_versions(deployment: dict, upgrades=()) -> tuple[dict, set]:
    """Apply one deployment's planned upgrades to its reported packages in memory."""
    running = {(row["ecosystem"], row["package"]): row["version"]
               for row in deployment["packages"]}
    moved = set()
    for upgrade in upgrades:
        if upgrade["deployment_id"] != deployment["deployment_id"]:
            continue
        key = (upgrade["ecosystem"], upgrade["package"])
        if key in running:
            running[key] = upgrade["version"]
            moved.add(key)
    return running, moved


def _requirements_at(state, running: dict):
    for (ecosystem, name), text in sorted(running.items()):
        installed = {"ecosystem": ecosystem, "package": name, "version": text}
        for requirement in release_requirements(state, installed):
            yield (ecosystem, name), (ecosystem, requirement["package"]), requirement


def requirement_problem(state, deployment: dict, upgrades=()):
    """Return the first requirement on or of a moved package that does not hold."""
    running, moved = running_versions(deployment, upgrades)
    for holder, dependency, requirement in _requirements_at(state, running):
        if holder not in moved and dependency not in moved:
            continue
        installed = running.get(dependency)
        if installed is None or not inside(installed, [requirement["range"]], holder[0]):
            return holder, dependency, requirement
    return None


def unheld_requirements(state, deployment: dict, upgrades=()):
    """Return all currently unheld requirements, including pre-existing inconsistencies."""
    running, _ = running_versions(deployment, upgrades)
    result = []
    for holder, dependency, requirement in _requirements_at(state, running):
        installed = running.get(dependency)
        if installed is None or not inside(installed, [requirement["range"]], holder[0]):
            result.append((holder, dependency, requirement))
    return result


def deployment_via(state, deployment: dict) -> dict[tuple[str, str], list[str]]:
    """Map each running package to its ordered, unique reachable top-level names."""
    running = {(row["ecosystem"], row["package"]): row
               for row in deployment["packages"]}
    edges = {package: [] for package in running}
    required = set()
    for source, installed in running.items():
        for requirement in release_requirements(state, installed):
            target = (source[0], requirement["package"])
            if target in running:
                edges[source].append(target)
                required.add(target)

    result = {package: set() for package in running}
    for root in running.keys() - required:
        reached = set()
        pending = [root]
        while pending:
            package = pending.pop()
            if package in reached:
                continue
            reached.add(package)
            pending.extend(edges[package])
        for package in reached:
            result[package].add(root[1])
    return {package: sorted(names) for package, names in result.items()}
