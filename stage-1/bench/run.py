"""Run deterministic quarters and report negated post-plan loss for each seed."""
from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path

MATERIALS = Path(os.environ["MATERIALS_DIR"])
sys.path.insert(0, str(MATERIALS))

import world_1  # noqa: E402


def play(base_url: str, quarter: dict) -> dict:
    """Play one fresh service through a quarter, retaining partial-loss diagnostics."""
    service = world_1.Http(base_url)
    broken = 0
    late = 0
    loss = 0
    try:
        played = world_1.World(copy.deepcopy(quarter), service, 1)
        played.play()
        world_1.audit(played)
        loss = played.result.loss
    except Exception as error:  # a broken seed must not prevent the remaining seeds
        broken = 1
        late = int("no response within" in str(error))
    finally:
        late = max(late, int(service.slowest > world_1.REQUEST_LIMIT))
        service.close()
    return {"value": -loss if not broken else 0, "broken": broken, "late": late}


def mean(values: list[int]) -> float:
    return sum(values) / len(values) if values else 0.0


def main() -> None:
    target = os.environ["TARGET_BASE_URL"]
    baseline = os.environ.get("BASELINE_BASE_URL")
    seeds = [int(value) for value in os.environ.get("SEEDS", "1").split(",") if value.strip()]
    entries = []
    for seed in seeds:
        quarter = world_1.make_quarter(
            seed, deployments=16, teams=4, packages=16, advisories=40, days=21
        )
        entry = {"seed": seed, **play(target, quarter)}
        if baseline:
            entry["baseline_value"] = play(baseline, quarter)["value"]
        entries.append(entry)
    result = {
        "seeds": len(entries),
        "per_seed": entries,
        "value": mean([entry["value"] for entry in entries]),
        "broken": sum(entry["broken"] for entry in entries),
        "late": sum(entry["late"] for entry in entries),
    }
    if baseline:
        result["baseline_value"] = mean([entry["baseline_value"] for entry in entries])
    out = Path(os.environ["OUT"])
    out.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(result, separators=(",", ":"), allow_nan=False)
    (out / "score.json").write_text(encoded + "\n", encoding="utf-8")
    print(encoded)


if __name__ == "__main__":
    main()
