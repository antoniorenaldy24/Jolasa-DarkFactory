"""Deterministic, in-process replay of the ecosystem-aware section 14 policy."""
from __future__ import annotations

import copy

import world_2


class _Sink:
    """Accept feed/scanner calls; the starting world keeps its own truth."""

    def reset(self, _body: dict) -> None:
        return

    def post(self, path: str, _token: str, _body: dict, _key: str):
        status = 201 if path in ("/releases", "/advisories", "/freezes") else 200
        return status, {}


def _slot_key(upgrade: dict) -> tuple:
    ecosystem = upgrade["ecosystem"]
    if ecosystem == "plain":
        return ecosystem, upgrade["deployment_id"], upgrade["package"]
    canonical = world_2.order(ecosystem, upgrade["version"])
    return "shared", ecosystem, upgrade["package"], canonical


class _StartingWorld(world_2.World):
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
            value = world_2.weight(self.criticality(deployment_id, self.day),
                                   advisory["severity"], advisory["exploited_day"],
                                   self.day, due)
            candidates.append((value, deployment_id, advisory_id, exposure, closing))
        candidates.sort(key=lambda row: (-row[0], row[1], row[2]))
        used, slot_keys, upgrades = set(), set(), []
        for _, deployment_id, _, exposure, closing in candidates:
            key = exposure["package"]
            pair = (deployment_id, key)
            if pair in used:
                continue
            ecosystem = key.split("/")[0]
            for target in sorted(closing, key=lambda text: world_2.order(ecosystem, text)):
                upgrade = {"deployment_id": deployment_id, **self.named(key), "version": target}
                slot_key = _slot_key(upgrade)
                if slot_key in slot_keys or len(slot_keys) < slots:
                    upgrades.append(upgrade)
                    used.add(pair)
                    slot_keys.add(slot_key)
                    break
        for upgrade in upgrades:
            self.truth[upgrade["deployment_id"]][self.key_of(upgrade)] = upgrade["version"]


def starting_loss(quarter: dict) -> int:
    """The exact post-plan quarter loss of the documented starting policy."""
    played = _StartingWorld(copy.deepcopy(quarter), _Sink(), 2)
    played.play()
    return played.result.loss
