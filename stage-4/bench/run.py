"""Compare stage-4 quarters against the acceptance-aware starting policy using negated loss."""
from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path

MATERIALS = Path(os.environ["MATERIALS_DIR"])
sys.path.insert(0, str(MATERIALS))

import world_4  # noqa: E402


def _play(service, quarter: dict) -> dict:
    """Play one fresh service through a quarter, retaining partial-loss diagnostics."""
    broken = 0
    late = 0
    loss = 0
    try:
        played = world_4.World(copy.deepcopy(quarter), service, 4)
        played.play()
        world_4.audit(played)
        loss = played.result.loss
    except Exception as error:  # a broken seed must not prevent the remaining seeds
        broken = 1
        late = int("no response within" in str(error))
    finally:
        late = max(late, int(service.slowest > world_4.REQUEST_LIMIT))
        service.close()
    return {"value": -loss if not broken else 0, "broken": broken, "late": late}


def play(base_url: str, quarter: dict) -> dict:
    return _play(world_4.Http(base_url), quarter)


def play_starting_policy(quarter: dict) -> dict:
    from local import starting_loss
    return {"value": -starting_loss(quarter), "broken": 0, "late": 0}


def mean(values: list[int]) -> float:
    return sum(values) / len(values) if values else 0.0


def main() -> None:
    target = os.environ["TARGET_BASE_URL"]
    baseline = os.environ.get("BASELINE_BASE_URL")
    seeds = [int(value) for value in os.environ.get("SEEDS", "1").split(",") if value.strip()]
    entries = []
    profiles = ((12, 3, 12, 30, 18, "standard"),
                (16, 4, 16, 40, 21, "shared"),
                (20, 5, 20, 50, 24, "staggered"),
                (20, 5, 20, 50, 24, "interrupted"))
    for seed in seeds:
        deployments, teams, packages, advisories, days, profile = profiles[seed % len(profiles)]
        quarter = world_4.make_quarter(
            seed, deployments=deployments, teams=teams, packages=packages,
            advisories=advisories, days=days, profile=profile
        )
        entry = {"seed": seed, **play(target, quarter)}
        baseline_result = play(baseline, quarter) if baseline else play_starting_policy(quarter)
        entry["baseline_value"] = baseline_result["value"]
        entries.append(entry)
    result = {
        "seeds": len(entries),
        "per_seed": entries,
        "value": mean([entry["value"] for entry in entries]),
        "baseline_value": mean([entry["baseline_value"] for entry in entries]),
        "broken": sum(entry["broken"] for entry in entries),
        "late": sum(entry["late"] for entry in entries),
    }
    out = Path(os.environ["OUT"])
    out.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(result, separators=(",", ":"), allow_nan=False)
    (out / "score.json").write_text(encoded + "\n", encoding="utf-8")
    print(encoded)


if __name__ == "__main__":
    main()
