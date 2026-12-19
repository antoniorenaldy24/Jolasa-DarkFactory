"""Deterministic replay of the stage-4 acceptance-aware starting policy."""
from __future__ import annotations

import copy
import json
import tempfile
from urllib.parse import urlencode

import world_1
import world_2
import world_3
import world_4


class LocalService:
    """The HTTP API without a socket, for quick deterministic planner diagnostics."""

    def __init__(self):
        from api import API
        from errors import ApiError
        from state import State
        from storage import Store

        self.temp = tempfile.TemporaryDirectory()
        self.state = State(Store(f"{self.temp.name}/service.db"))
        self.api = API(self.state)
        self._api_error = ApiError
        self.calls = 0
        self.slowest = 0.0

    @staticmethod
    def _headers(token: str, key: str | None = None) -> dict:
        headers = {"Authorization": f"Bearer {token}"}
        if key is not None:
            headers["Idempotency-Key"] = key
        return headers

    def reset(self, body: dict) -> None:
        status, _ = self.api.dispatch("POST", "/_test/reset", {}, json.dumps(body).encode())
        if status != 204:
            raise world_1.WorldError(f"reset answered {status}")

    def post(self, path: str, token: str, body: dict, key: str):
        self.calls += 1
        try:
            return self.api.dispatch("POST", path, self._headers(token, key),
                                     json.dumps(body).encode())
        except self._api_error as error:
            return error.status, error.body()

    def get(self, path: str, token: str, **params) -> dict:
        self.calls += 1
        target = path + ("?" + urlencode(params) if params else "")
        try:
            status, body = self.api.dispatch("GET", target, self._headers(token), b"")
        except self._api_error as error:
            status, body = error.status, error.body()
        if status != 200:
            raise world_1.WorldError(f"GET {path} answered {status}: {body}")
        return body

    def close(self) -> None:
        self.state.close()
        self.temp.cleanup()


class _Sink:
    """Accept feed/scanner calls; the starting world keeps its own truth."""

    def reset(self, _body: dict) -> None:
        return

    def post(self, path: str, _token: str, _body: dict, _key: str):
        status = 201 if path in ("/releases", "/advisories", "/freezes", "/acceptances") else 200
        return status, {}


class _StartingWorld(world_4.World):
    """Use the world's arithmetic and events, replacing only the daily plan decision."""

    def compare(self) -> None:
        return

    def _entries(self) -> list[dict]:
        entries = []
        for deployment_id, advisory_id, exposure in self.pairs():
            if not self.windowed(deployment_id) or not self.owed(deployment_id, advisory_id):
                continue
            key = exposure["package"]
            closing = sorted(self.closers(advisory_id, exposure),
                             key=lambda text: world_2.order(key.split("/")[0], text))
            advisory = self.advisories[advisory_id]
            due = self.due(advisory_id, exposure["opened_day"], self.day)
            value = world_2.weight(self.criticality(deployment_id, self.day),
                                   advisory["severity"], advisory["exploited_day"],
                                   self.day, due)
            entries.append({"deployment_id": deployment_id, "advisory_id": advisory_id,
                            "exposure": exposure, "key": key, "closing": closing,
                            "weight": value})
        return sorted(entries, key=lambda row: (-row["weight"], row["deployment_id"],
                                                row["advisory_id"]))

    def _upgrade(self, deployment_id: str, key: str, target: str) -> dict:
        return {"deployment_id": deployment_id, **self.named(key), "version": target}

    def _find_set(self, slots: int, upgrades: list[dict], entry: dict, done: set):
        """Breadth-first coordinated search, so the first solution has fewest upgrades."""
        deployment_id, key = entry["deployment_id"], entry["key"]
        if (deployment_id, key) in done:
            return None
        running = self.reported[deployment_id] or {}
        seen, queue = set(), []

        def newer(package: str) -> list[str]:
            if (deployment_id, package) in done or package not in running:
                return []
            ecosystem = package.split("/")[0]
            return sorted((target for target in self.targets(package)
                           if self.older(package, running[package], target)),
                          key=lambda text: world_2.order(ecosystem, text))

        def extra(chosen: dict) -> list[dict]:
            return [self._upgrade(deployment_id, package, target)
                    for package, target in chosen.items()]

        for target in entry["closing"]:
            chosen = {key: target}
            seen.add(frozenset(chosen.items()))
            queue.append(chosen)
        index = 0
        while index < len(queue) and index < 5000:
            chosen = queue[index]
            index += 1
            additions = extra(chosen)
            if self.cost(upgrades + additions) > slots:
                continue
            problem = self.broken(deployment_id, upgrades + additions)
            if problem is None:
                return additions
            holder, _, dependency, wanted, _ = problem
            options = []
            if dependency not in chosen:
                options.extend((dependency, target) for target in newer(dependency)
                               if world_3.holds(dependency.split("/")[0], target, wanted))
            if holder not in chosen:
                options.extend((holder, target) for target in newer(holder))
            for package, target in options:
                following = {**chosen, package: target}
                marker = frozenset(following.items())
                if marker not in seen:
                    seen.add(marker)
                    queue.append(following)
        return None

    def plan(self, slots: int) -> None:
        if slots == 0:
            return
        entries = self._entries()
        upgrades, done = [], set()
        while True:
            added = False
            for entry in entries:
                deployment_id, key = entry["deployment_id"], entry["key"]
                if (deployment_id, key) in done:
                    continue
                for target in entry["closing"]:
                    candidate = self._upgrade(deployment_id, key, target)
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
            for entry in entries:
                additions = self._find_set(slots, upgrades, entry, done)
                if additions:
                    upgrades.extend(additions)
                    done.update((row["deployment_id"], self.key_of(row))
                                for row in additions)
                    added = True
                    break
            if not added:
                break
        for upgrade in upgrades:
            if self.carried(upgrade):
                self.truth[upgrade["deployment_id"]][self.key_of(upgrade)] = upgrade["version"]


def starting_loss(quarter: dict) -> int:
    """The exact post-plan quarter loss of the stage-4 starting policy."""
    played = _StartingWorld(copy.deepcopy(quarter), _Sink(), 4)
    played.play()
    return played.result.loss
