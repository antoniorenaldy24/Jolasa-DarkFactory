"""The exposure score of a stage: how far the service's loss on each held quarter falls below
the starting policy's (0) towards no loss at all (100), which no held quarter allows.

The held quarters and the starting policy's loss on each are in
`reference/held-quarters.jsonl.gz`, written by `tools/key.py`. A quarter on which the service
breaks a rule, answers late or misreports what it was told scores 0.
"""
from __future__ import annotations

import gzip
import importlib
import json
import pathlib

# The organizers' copy, or the one a judges package carries.
KEY = pathlib.Path(__file__).resolve().parents[1] / "reference" / "held-quarters.jsonl.gz"
if not KEY.is_file():
    KEY = pathlib.Path(__file__).resolve().parents[3] / \
        "harness/keys/exposure-held-quarters.jsonl.gz"


def quarter_score(loss: int, start_loss: int) -> float:
    """A quarter's loss as a share of the way from `start_loss` to none, within 0..100."""
    return round(100 * min(1.0, max(0.0, (start_loss - loss) / start_loss)), 1)


def score(base_url: str, stage: int, key: pathlib.Path = KEY) -> dict:
    """Play every held quarter of `stage` against the service at `base_url`."""
    sim = importlib.import_module(f"world_{stage}")
    with gzip.open(key, "rt", encoding="utf-8") as lines:
        rows = [row for row in map(json.loads, lines) if row["stage"] == stage]
    if not rows:
        raise ValueError(f"{key} holds no quarter of stage {stage}")
    quarters = []
    for row in rows:
        service = sim.Http(base_url)
        entry = {"start_loss": row["start_loss"]}
        try:
            played = sim.World(row["quarter"], service, stage)
            played.play()
            sim.audit(played)
            entry["loss"] = played.result.loss
            entry["score"] = quarter_score(entry["loss"], row["start_loss"])
        except Exception as error:  # pylint: disable=broad-exception-caught
            # whatever a service answers, one quarter scores 0 and the others still count
            entry.update(loss=None, score=0.0, broke=f"{type(error).__name__}: {error}"[:300])
        entry.update(calls=service.calls, slowest_seconds=round(service.slowest, 3))
        service.close()
        quarters.append(entry)
    return {"stage": stage, "quarters": quarters,
            "exposure_score": round(sum(q["score"] for q in quarters) / len(quarters), 1)}
