"""Deterministic, in-process replay of the section 14 starting policy."""
from __future__ import annotations

import copy

import world_1


class _Sink:
    """Accept the world's feed/scanner calls; the starting world keeps its own truth."""

    def reset(self, _body: dict) -> None:
        return

    def post(self, path: str, _token: str, _body: dict, _key: str):
        status = 201 if path in ("/releases", "/advisories") else 200
        return status, {}


class _StartingWorld(world_1.World):
    """Use the world's arithmetic and events, replacing only the daily plan decision."""

    def compare(self) -> None:
        return

    def plan(self, slots: int) -> None:
        if slots == 0:
            return
        candidates = []
        for deployment_id, advisory_id, exposure in self.pairs():
            if not self.windowed(deployment_id):
                continue
            closing = self.closers(advisory_id, exposure)
            if not closing:
                continue
            advisory = self.advisories[advisory_id]
            due = self.due(advisory_id, exposure["opened_day"], self.day)
            value = world_1.weight(self.criticality(deployment_id, self.day),
                                   advisory["severity"], advisory["exploited_day"],
                                   self.day, due)
            candidates.append((value, deployment_id, advisory_id, exposure, closing))
        candidates.sort(key=lambda row: (-row[0], row[1], row[2]))
        used = set()
        upgrades = []
        for _, deployment_id, _, exposure, closing in candidates:
            pair = (deployment_id, exposure["package"])
            if pair in used:
                continue
            target = min(closing, key=world_1.version)
            upgrades.append({"deployment_id": deployment_id,
                             "package": exposure["package"], "version": target})
            used.add(pair)
            if len(upgrades) == slots:
                break
        for upgrade in upgrades:
            self.truth[upgrade["deployment_id"]][upgrade["package"]] = upgrade["version"]


def starting_loss(quarter: dict) -> int:
    """The exact post-plan quarter loss of the documented starting policy."""
    played = _StartingWorld(copy.deepcopy(quarter), _Sink(), 1)
    played.play()
    return played.result.loss
