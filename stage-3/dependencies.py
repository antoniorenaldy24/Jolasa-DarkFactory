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
