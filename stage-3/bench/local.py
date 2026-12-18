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


class _StartingWorld(world_3.World):
    """Use the world's arithmetic and events, replacing only the daily plan decision."""

    def compare(self) -> None:
        return

    def _closers(self, advisory_id: str, exposure: dict) -> list[str]:
        ecosystem = exposure["package"].split("/")[0]
        return sorted(self.closers(advisory_id, exposure),
                      key=lambda text: world_3.order(ecosystem, text))

    def _add(self, upgrades: list[dict], done: set, additions: list[dict]) -> None:
        upgrades.extend(additions)
        done.update((row["deployment_id"], self.key_of(row)) for row in additions)

    def closing(self, upgrades: list, slots: int, done: set,
                deployment_id: str, targets: list, key: str):
        """Breadth-first search for an allowed closing set with the fewest upgrades."""
        running = self.reported[deployment_id] or {}
        seen = set()

        def newer(package: str) -> list[str]:
            if (deployment_id, package) in done or package not in running:
                return []
            ecosystem = package.split("/")[0]
            return sorted((v for v in self.targets(package)
                           if self.older(package, running[package], v)),
                          key=lambda text: world_3.order(ecosystem, text))

        def additions(chosen: dict) -> list[dict]:
            return [{"deployment_id": deployment_id, **self.named(package), "version": v}
                    for package, v in chosen.items()]

        queue = [{key: target} for target in targets]
        index = 0
        while index < len(queue) and index < 5000:
            chosen = queue[index]
            index += 1
            extra = additions(chosen)
            if self.cost(upgrades + extra) > slots:
                continue
            problem = self.broken(deployment_id, upgrades + extra)
            if problem is None:
                return extra
            holder, _, dependency, wanted, _ = problem
            options = []
            if dependency not in chosen:
                options.extend((dependency, v) for v in newer(dependency)
                               if world_3.holds(dependency.split("/")[0], v, wanted))
            if holder not in chosen:
                options.extend((holder, v) for v in newer(holder))
            for package, target in options:
                following = {**chosen, package: target}
                marker = frozenset((name, world_3.order(name.split("/")[0], text))
                                   for name, text in following.items())
                if marker not in seen:
                    seen.add(marker)
                    queue.append(following)
        return None

    def plan(self, slots: int) -> None:
        if slots == 0:
            return
        upgrades, done = [], set()
        while True:
            added = False
            for deployment_id, advisory_id, exposure in self.pairs():
                key = exposure["package"]
                if (deployment_id, key) in done or not self.windowed(deployment_id):
                    continue
                for target in self._closers(advisory_id, exposure):
                    candidate = {"deployment_id": deployment_id, **self.named(key),
                                 "version": target}
                    if self.cost(upgrades + [candidate]) <= slots and \
                            self.conflict(upgrades + [candidate]) is None:
                        self._add(upgrades, done, [candidate])
                        added = True
                        break
                if added:
                    break
            if added:
                continue

            for deployment_id, advisory_id, exposure in self.pairs():
                key = exposure["package"]
                if (deployment_id, key) in done or not self.windowed(deployment_id):
                    continue
                additions = self.closing(upgrades, slots, done, deployment_id,
                                         self._closers(advisory_id, exposure), key)
                if additions:
                    self._add(upgrades, done, additions)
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
