"""In-memory domain state with durable, row-level commits."""
from __future__ import annotations

import copy
import json
import threading

from errors import ApiError, conflict, not_found
from exposures import advisory_changes, scan_changes
from planner import exposure_weight, make_plan
from storage import Store
from transfer import restore, snapshot


class State:
    def __init__(self, store: Store):
        self.store = store
        self.lock = threading.RLock()
        self._install(store.load())

    def _install(self, data: dict) -> None:
        self.high_day = data["high_day"]
        self.teams = {row["team_id"]: dict(row) for row in data["teams"]}
        self.deployments = {row["deployment_id"]: row for row in data["deployments"]}
        self.callers = {row["token"]: {"caller_id": row["caller_id"], "kind": row["kind"],
                                       "team_id": row["team_id"]} for row in data["callers"]}
        self.token_history = set(data["token_history"])
        self.releases = {}
        for row in data["releases"]:
            self.releases.setdefault(row["package"], {})[row["version"]] = dict(row)
        self.advisories = {row["advisory_id"]: row for row in data["advisories"]}
        self.by_package = {}
        for advisory_id, row in self.advisories.items():
            self.by_package.setdefault(row["package"], []).append(advisory_id)
        self.exposures = {(row["deployment_id"], row["advisory_id"]): row
                          for row in data["exposures"]}
        self.plans = {row["day"]: row for row in data["plans"]}
        self.idempotency = {(row["caller_id"], row["key"]): row
                            for row in data.get("idempotency", [])}

    def close(self) -> None:
        self.store.close()

    def reset(self, body: dict) -> None:
        with self.lock:
            deployments = []
            for row in body["deployments"]:
                deployments.append({**row, "packages": [], "last_scan_day": None,
                                    "settings": [{"day": 0, "criticality": row["criticality"],
                                                  "windows": list(row["windows"])}]})
            callers = []
            for kind in ("feed", "scanner", "ops"):
                callers.append({"token": body[f"{kind}_token"], "caller_id": kind,
                                "kind": kind, "team_id": None})
            for row in body["teams"]:
                callers.append({"token": row["token"], "caller_id": f"team:{row['team_id']}",
                                "kind": "team", "team_id": row["team_id"]})
            history = {row["token"] for row in callers}
            data = {"high_day": 0, "teams": body["teams"], "deployments": deployments,
                    "callers": callers, "token_history": sorted(history),
                    "releases": [], "advisories": [], "exposures": [], "plans": [],
                    "idempotency": []}
            self.store.reset(data)
            self._install(data)

    def caller(self, token: str):
        return self.callers.get(token)

    def export(self) -> dict:
        with self.lock:
            return snapshot(self.store.export())

    def import_snapshot(self, document: dict) -> None:
        with self.lock:
            data = restore(document)
            self.store.import_data(data)
            self._install(data)

    def invoke(self, caller: dict, path: str, source: dict, key: str, operation):
        """Run a mutation once per caller/key and durably replay its completed response."""
        with self.lock:
            caller_id = caller["caller_id"]
            fingerprint = json.dumps(source, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False)
            previous = self.idempotency.get((caller_id, key))
            if previous is not None:
                if previous["path"] != path or previous["body"] != fingerprint:
                    raise conflict("idempotency_key_reuse",
                                   "idempotency key was used for a different request")
                return previous["status"], copy.deepcopy(previous["response"])
            try:
                status, response = operation()
            except ApiError as error:
                status, response = error.status, error.body()
            row = {"caller_id": caller_id, "key": key, "path": path, "body": fingerprint,
                   "status": status, "response": copy.deepcopy(response)}
            self.store.save_response(row)
            self.idempotency[(caller_id, key)] = row
            return status, response

    def require_deployment(self, deployment_id: str) -> dict:
        row = self.deployments.get(deployment_id)
        if row is None:
            raise not_found("deployment not found")
        return row

    def require_advisory(self, advisory_id: str) -> dict:
        row = self.advisories.get(advisory_id)
        if row is None:
            raise not_found("advisory not found")
        return row

    def _stale(self, day: int) -> None:
        if day < self.high_day:
            raise conflict("stale_time", "day is older than the highest accepted day")

    def _committed(self, day: int) -> None:
        self.high_day = max(self.high_day, day)

    @staticmethod
    def deployment_view(row: dict) -> dict:
        return {"deployment_id": row["deployment_id"], "team_id": row["team_id"],
                "criticality": row["criticality"], "windows": list(row["windows"]),
                "packages": [dict(item) for item in row["packages"]],
                "last_scan_day": row["last_scan_day"]}

    @staticmethod
    def criticality_at(row: dict, day: int) -> int:
        return [item["criticality"] for item in row["settings"] if item["day"] <= day][-1]

    def release(self, body: dict) -> tuple[int, dict]:
        with self.lock:
            self._stale(body["day"])
            versions = self.releases.setdefault(body["package"], {})
            if body["version"] in versions:
                raise conflict("already_released", "package and version are already released")
            row = dict(body)
            self.store.mutate(body["day"], releases=[row])
            versions[row["version"]] = row
            self._committed(row["day"])
            return 201, {"release": dict(row)}

    def advisory(self, body: dict) -> tuple[int, dict]:
        with self.lock:
            self._stale(body["day"])
            advisory_id = body["advisory_id"]
            if advisory_id in self.advisories:
                raise conflict("already_exists", "advisory id already exists")
            row = {"advisory_id": advisory_id, "package": body["package"],
                   "ranges": body["ranges"], "severity": body["severity"],
                   "likelihood": body["likelihood"], "published_day": body["day"],
                   "exploited_day": None}
            upserts = advisory_changes(self, row, body["day"])
            self.store.mutate(body["day"], advisories=[row], exposures=upserts)
            self.advisories[advisory_id] = row
            self.by_package.setdefault(row["package"], []).append(advisory_id)
            for item in upserts:
                self.exposures[(item["deployment_id"], item["advisory_id"])] = item
            self._committed(body["day"])
            return 201, {"advisory": dict(row)}

    def exploited(self, advisory_id: str, body: dict) -> tuple[int, dict]:
        with self.lock:
            row = self.require_advisory(advisory_id)
            self._stale(body["day"])
            if row["exploited_day"] is not None:
                raise conflict("already_exploited", "advisory is already flagged")
            updated = {**row, "exploited_day": body["day"]}
            self.store.mutate(body["day"], advisories=[updated])
            self.advisories[advisory_id] = updated
            self._committed(body["day"])
            return 200, {"advisory": dict(updated)}

    def scan(self, deployment_id: str, body: dict) -> tuple[int, dict]:
        with self.lock:
            current = self.require_deployment(deployment_id)
            self._stale(body["day"])
            for item in body["packages"]:
                if item["version"] not in self.releases.get(item["package"], {}):
                    raise conflict("unknown_release", "package and version are not released")
            updated = {**current, "packages": [dict(item) for item in body["packages"]],
                       "last_scan_day": body["day"]}
            upserts, deletes = scan_changes(self, updated, body["day"])
            self.store.mutate(body["day"], deployments=[updated], exposures=upserts,
                              remove_exposures=deletes)
            self.deployments[deployment_id] = updated
            for key in deletes:
                self.exposures.pop(key, None)
            for item in upserts:
                self.exposures[(item["deployment_id"], item["advisory_id"])] = item
            self._committed(body["day"])
            return 200, {"deployment": self.deployment_view(updated)}

    def change(self, deployment_id: str, body: dict) -> tuple[int, dict]:
        with self.lock:
            current = self.require_deployment(deployment_id)
            self._stale(body["day"])
            updated = {**current, "settings": list(current["settings"])}
            for name in ("criticality", "windows"):
                if name in body:
                    updated[name] = body[name]
            updated["settings"].append({"day": body["day"],
                                        "criticality": updated["criticality"],
                                        "windows": list(updated["windows"])})
            self.store.mutate(body["day"], deployments=[updated])
            self.deployments[deployment_id] = updated
            self._committed(body["day"])
            return 200, {"deployment": self.deployment_view(updated)}

    def rotate(self, body: dict) -> tuple[int, dict]:
        with self.lock:
            self._stale(body["day"])
            if "team_id" in body:
                team_id = body["team_id"]
                if team_id not in self.teams:
                    raise not_found("team not found")
                caller_id, kind = f"team:{team_id}", "team"
                answer = {"team_id": team_id, "day": body["day"]}
            else:
                caller_id, kind, team_id = body["role"], body["role"], None
                answer = {"role": kind, "day": body["day"]}
            if body["token"] in self.token_history:
                raise conflict("token_taken", "token has already been used")
            old = [value for value, row in self.callers.items()
                   if row["caller_id"] == caller_id]
            new = {"token": body["token"], "caller_id": caller_id, "kind": kind,
                   "team_id": team_id}
            teams = []
            if team_id is not None:
                team = {**self.teams[team_id], "token": body["token"]}
                teams.append(team)
            self.store.mutate(body["day"], teams=teams, callers=[new],
                              remove_callers=old, history=[body["token"]])
            for value in old:
                self.callers.pop(value, None)
            self.callers[body["token"]] = {"caller_id": caller_id, "kind": kind,
                                           "team_id": team_id}
            self.token_history.add(body["token"])
            if teams:
                self.teams[team_id] = teams[0]
            self._committed(body["day"])
            return 200, {"token": answer}

    def plan(self, body: dict) -> tuple[int, dict]:
        with self.lock:
            self._stale(body["day"])
            if body["day"] in self.plans:
                raise conflict("already_planned", "a plan already exists for this day")
            row = {"day": body["day"], "slots": body["slots"],
                   "upgrades": make_plan(self, body["day"], body["slots"])}
            self.store.mutate(body["day"], plans=[row])
            self.plans[row["day"]] = row
            self._committed(body["day"])
            return 201, {"plan": row}

    def summary(self) -> dict:
        """Return aggregate open-exposure counts and risk at the highest accepted day."""
        overdue = exploited_open = risk = 0
        for row in self.exposures.values():
            advisory = self.advisories[row["advisory_id"]]
            is_overdue = self.high_day > row["fix_by"]
            is_exploited = (advisory["exploited_day"] is not None
                            and advisory["exploited_day"] <= self.high_day)
            overdue += is_overdue
            exploited_open += is_exploited
            risk += exposure_weight(self, row, self.high_day)
        return {"day": self.high_day, "open_exposures": len(self.exposures),
                "overdue": overdue, "exploited_open": exploited_open, "risk": risk}
