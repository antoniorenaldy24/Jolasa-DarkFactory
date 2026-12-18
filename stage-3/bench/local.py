"""Deterministic, in-process replay of the stage-3 starting policy."""
from __future__ import annotations

import copy

import world_3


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
    canonical = world_3.order(ecosystem, upgrade["version"])
    return "shared", ecosystem, upgrade["package"], canonical


class _StartingWorld(world_3.World):
    """Use the world's arithmetic and events, replacing only the daily plan decision."""

    def compare(self) -> None:
        return

    def _newer(self, key: str) -> list:
        ecosystem = key.split("/")[0]
        return sorted(self.targets(key), key=lambda value: world_3.order(ecosystem, value))

    def _compatible_set(self, upgrades: list, slots: int, done: set,
                        deployment_id: str, targets: list, key: str) -> list | None:
        """Breadth-first search for an allowed closing set with the fewest upgrades."""
        running = self.reported[deployment_id] or {}
        if (deployment_id, key) in done:
            return None
        seen, queue = set(), [{key: target} for target in targets]
        index = 0
        while index < len(queue):
            chosen = queue[index]
            index += 1
            marker = frozenset(chosen.items())
            if marker in seen:
                continue
            seen.add(marker)
            extra = [{"deployment_id": deployment_id, **self.named(package), "version": value}
                     for package, value in chosen.items()]
            if self.cost(upgrades + extra) > slots:
                continue
            problem = self.broken(deployment_id, upgrades + extra)
            if problem is None:
                return extra
            holder, _, dependency, wanted, _ = problem
            options = []
            if dependency not in chosen and (deployment_id, dependency) not in done:
                options.extend((dependency, value) for value in self._newer(dependency)
                               if dependency in running
                               and self.older(dependency, running[dependency], value)
                               and world_3.holds(dependency.split("/")[0], value, wanted))
            if holder not in chosen and (deployment_id, holder) not in done:
                options.extend((holder, value) for value in self._newer(holder)
                               if holder in running and self.older(holder, running[holder], value))
            for package, value in options:
                queue.append({**chosen, package: value})
        return None

    def plan(self, slots: int) -> None:
        if slots == 0:
            return
        entries = []
        for deployment_id, advisory_id, exposure in self.pairs():
            if not self.windowed(deployment_id):
                continue
            key = exposure["package"]
            closing = sorted(self.closers(advisory_id, exposure),
                             key=lambda value: world_3.order(key.split("/")[0], value))
            if not closing:
                continue
            advisory = self.advisories[advisory_id]
            due = self.due(advisory_id, exposure["opened_day"], self.day)
            value = world_3.weight(self.criticality(deployment_id, self.day),
                                   advisory["severity"], advisory["exploited_day"],
                                   self.day, due)
            entries.append((-value, deployment_id, advisory_id, key, closing))
        entries.sort(key=lambda row: row[:3])
        upgrades, done = [], set()
        while True:
            added = False
            for _, deployment_id, _, key, closing in entries:
                if (deployment_id, key) in done:
                    continue
                for target in closing:
                    candidate = {"deployment_id": deployment_id, **self.named(key),
                                 "version": target}
                    if self.cost(upgrades + [candidate]) <= slots and \
                            self.conflict(upgrades + [candidate]) is None:
                        upgrades.append(candidate)
                        done.add((deployment_id, key))
                        added = True
                        break
                if added:
                    break
            if added:
                continue
            for _, deployment_id, _, key, closing in entries:
                additions = self._compatible_set(upgrades, slots, done, deployment_id,
                                                 closing, key)
                if additions:
                    upgrades.extend(additions)
                    done.update((deployment_id, package) for package in
                                {self.key_of(row) for row in additions})
                    added = True
                    break
            if not added:
                break
        for upgrade in upgrades:
            self.truth[upgrade["deployment_id"]][self.key_of(upgrade)] = upgrade["version"]


def starting_loss(quarter: dict) -> int:
    """The exact post-plan quarter loss of the documented starting policy."""
    played = _StartingWorld(copy.deepcopy(quarter), _Sink(), 3)
    played.play()
    return played.result.loss
