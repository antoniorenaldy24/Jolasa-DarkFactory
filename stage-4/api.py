"""HTTP routing, authentication and request validation order."""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

from catalog import advisory_view
from dashboard import HTML, PAGE
from errors import ApiError, not_found, validation
from exposures import views as exposure_views
from history import at as historical_state
from revision_validation import (validate_acceptance, validate_amendment, validate_exploited,
                                 validate_withdrawal)
from revisions import accept, amend, exploited, withdraw
from state import State
from validation import (ecosystem as validate_ecosystem, idempotency_key, identifier,
                        parse_body, validate_advisory, validate_change,
                        validate_freeze, validate_plan, validate_release, validate_reset,
                        validate_scan, validate_token_request, validate_yank)


class API:
    def __init__(self, state: State):
        self.state = state

    @staticmethod
    def _unauthenticated() -> ApiError:
        return ApiError(401, "unauthenticated", "a valid bearer token is required")

    def _caller(self, headers) -> dict:
        value = headers.get("Authorization")
        if not value or not value.startswith("Bearer ") or not value[7:]:
            raise self._unauthenticated()
        caller = self.state.caller(value[7:])
        if caller is None:
            raise self._unauthenticated()
        return caller

    @staticmethod
    def _allow(caller: dict, kind: str) -> None:
        if caller["kind"] != kind:
            raise ApiError(403, "forbidden", "caller is not allowed to make this request")

    def _mutation(self, caller: dict, path: str, headers, raw: bytes, validate, action):
        # Body validation and key syntax precede replay lookup; state checks happen in action.
        source = parse_body(raw)
        body = validate(source)
        key = idempotency_key(headers.get("Idempotency-Key"))
        return self.state.invoke(caller, path, source, key, lambda: action(body))

    @staticmethod
    def _as_of(query: dict, high_day: int, minimum: int = 0):
        values = query.get("as_of")
        if values is None:
            return None
        message = f"as_of must be an integer from {minimum} to {high_day}"
        if len(values) != 1 or not re.fullmatch(r"[0-9]+", values[0]):
            raise validation(message)
        try:
            day = int(values[0])
        except ValueError as exc:
            raise validation(message) from exc
        if not minimum <= day <= high_day:
            raise validation(message)
        return day

    @staticmethod
    def _known(query: dict, as_of: int | None, high_day: int, minimum: int = 0):
        values = query.get("known")
        if values is None:
            return None
        if as_of is None or len(values) != 1 or not re.fullmatch(r"[0-9]+", values[0]):
            raise validation("known requires as_of and must be an integer day")
        lower = max(as_of, minimum)
        message = f"known must be an integer from {lower} to {high_day}"
        try:
            known = int(values[0])
        except ValueError as exc:
            raise validation(message) from exc
        if not lower <= known <= high_day:
            raise validation(message)
        return known

    def _exposures(self, caller: dict, target: str):
        query = parse_qs(urlsplit(target).query, keep_blank_values=True)
        for name in ("deployment_id", "ecosystem", "limit", "after"):
            if len(query.get(name, ())) > 1:
                raise validation(f"{name} must appear once")
        selected = query.get("deployment_id")
        deployment_id = selected[0] if selected else None
        ecosystem = validate_ecosystem(query["ecosystem"][0]) if "ecosystem" in query else None
        limit = 100
        if "limit" in query:
            text = query["limit"][0]
            if not re.fullmatch(r"[0-9]+", text):
                raise validation("limit must be an integer from 1 to 500")
            try:
                limit = int(text)
            except ValueError as exc:
                raise validation("limit must be an integer from 1 to 500") from exc
            if not 1 <= limit <= 500:
                raise validation("limit must be an integer from 1 to 500")
        after = None
        if "after" in query:
            parts = query["after"][0].split("/")
            if len(parts) != 2:
                raise validation("after must contain a deployment id and advisory id")
            after = (identifier(parts[0], "deployment_id"),
                     identifier(parts[1], "advisory_id"))
        with self.state.lock:
            as_of = self._as_of(query, self.state.high_day, self.state.as_of_floor)
            known = self._known(query, as_of, self.state.high_day, self.state.scan_floor)
            if deployment_id is not None:
                deployment = self.state.require_deployment(deployment_id)
                if caller["kind"] == "team" and deployment["team_id"] != caller["team_id"]:
                    raise not_found("deployment not found")
            viewed = (self.state if as_of is None
                      else historical_state(self.state, as_of, known))
            rows = [row for key, row in viewed.exposures.items()
                    if (deployment_id is None or key[0] == deployment_id)
                    and (ecosystem is None or row["ecosystem"] == ecosystem)
                    and (caller["kind"] == "ops" or
                         viewed.deployments[key[0]]["team_id"] == caller["team_id"])
                    and (after is None or key > after)]
            rows.sort(key=lambda row: (row["deployment_id"], row["advisory_id"]))
            page = rows[:limit]
            return 200, {"exposures": exposure_views(viewed, page),
                         "has_more": len(rows) > limit}

    def dispatch(self, method: str, target: str, headers, raw: bytes):
        path = urlsplit(target).path
        if method == "GET" and path == "/health":
            return 200, {"status": "ok"}
        if method == "GET" and path == "/dashboard":
            return 200, HTML(PAGE)
        if method == "GET" and path == "/_test/export":
            return 200, self.state.export()
        if method == "POST" and path == "/_test/import":
            self.state.import_snapshot(parse_body(raw))
            return 204, None
        if method == "POST" and path == "/_test/reset":
            body = validate_reset(parse_body(raw))
            self.state.reset(body)
            return 204, None
        if path.startswith("/_test/"):
            raise not_found()
        caller = self._caller(headers)
        if method == "POST" and path == "/tokens":
            self._allow(caller, "ops")
            return self._mutation(caller, path, headers, raw, validate_token_request,
                                  self.state.rotate)
        if method == "POST" and path == "/releases":
            self._allow(caller, "feed")
            return self._mutation(caller, path, headers, raw, validate_release,
                                  self.state.release)
        if method == "POST" and path == "/yanks":
            self._allow(caller, "feed")
            return self._mutation(caller, path, headers, raw, validate_yank,
                                  self.state.yank)
        if method == "POST" and path == "/advisories":
            self._allow(caller, "feed")
            return self._mutation(caller, path, headers, raw, validate_advisory,
                                  self.state.advisory)
        if method == "POST" and path == "/acceptances":
            if caller["kind"] not in ("ops", "team"):
                raise ApiError(403, "forbidden", "caller is not allowed to make this request")
            return self._mutation(caller, path, headers, raw, validate_acceptance,
                                  lambda body: accept(self.state, caller, body))
        if method == "GET" and path == "/exposures":
            if caller["kind"] not in ("ops", "team"):
                raise ApiError(403, "forbidden", "caller is not allowed to make this request")
            return self._exposures(caller, target)
        if method == "GET" and path == "/summary":
            self._allow(caller, "ops")
            query = parse_qs(urlsplit(target).query, keep_blank_values=True)
            with self.state.lock:
                as_of = self._as_of(query, self.state.high_day, self.state.as_of_floor)
                known = self._known(query, as_of, self.state.high_day, self.state.scan_floor)
                viewed = (self.state if as_of is None
                          else historical_state(self.state, as_of, known))
                return 200, viewed.summary()
        match = re.fullmatch(r"/advisories/([^/]+)/amendments", path)
        if method == "POST" and match:
            self._allow(caller, "feed")
            with self.state.lock:
                advisory = self.state.require_advisory(match.group(1))
                validator = lambda body: validate_amendment(body, advisory["ecosystem"])
                return self._mutation(caller, path, headers, raw, validator,
                                      lambda body: amend(self.state, match.group(1), body))
        match = re.fullmatch(r"/advisories/([^/]+)/withdrawal", path)
        if method == "POST" and match:
            self._allow(caller, "feed")
            with self.state.lock:
                self.state.require_advisory(match.group(1))
                return self._mutation(caller, path, headers, raw, validate_withdrawal,
                                      lambda body: withdraw(self.state, match.group(1), body))
        match = re.fullmatch(r"/advisories/([^/]+)/exploited", path)
        if method == "POST" and match:
            self._allow(caller, "feed")
            with self.state.lock:
                self.state.require_advisory(match.group(1))
                return self._mutation(caller, path, headers, raw, validate_exploited,
                                      lambda body: exploited(self.state, match.group(1), body))
        match = re.fullmatch(r"/advisories/([^/]+)", path)
        if method == "GET" and match:
            self._allow(caller, "ops")
            with self.state.lock:
                return 200, {"advisory": advisory_view(self.state.require_advisory(match.group(1)))}
        match = re.fullmatch(r"/deployments/([^/]+)/scans", path)
        if method == "POST" and match:
            self._allow(caller, "scanner")
            with self.state.lock:
                self.state.require_deployment(match.group(1))
                return self._mutation(caller, path, headers, raw, validate_scan,
                                      lambda body: self.state.scan(match.group(1), body))
        match = re.fullmatch(r"/deployments/([^/]+)/changes", path)
        if method == "POST" and match:
            self._allow(caller, "ops")
            with self.state.lock:
                self.state.require_deployment(match.group(1))
                return self._mutation(caller, path, headers, raw, validate_change,
                                      lambda body: self.state.change(match.group(1), body))
        match = re.fullmatch(r"/deployments/([^/]+)", path)
        if method == "GET" and match:
            if caller["kind"] not in ("ops", "team"):
                raise ApiError(403, "forbidden", "caller is not allowed to make this request")
            with self.state.lock:
                row = self.state.require_deployment(match.group(1))
                if caller["kind"] == "team" and caller["team_id"] != row["team_id"]:
                    raise not_found("deployment not found")
                query = parse_qs(urlsplit(target).query, keep_blank_values=True)
                as_of = self._as_of(query, self.state.high_day, self.state.as_of_floor)
                viewed = self.state if as_of is None else historical_state(self.state, as_of)
                return 200, {"deployment": viewed.deployment_view(
                    viewed.require_deployment(match.group(1)))}
        if method == "POST" and path == "/freezes":
            if caller["kind"] not in ("ops", "team"):
                raise ApiError(403, "forbidden", "caller is not allowed to make this request")
            return self._mutation(caller, path, headers, raw, validate_freeze,
                                  lambda body: self.state.freeze(caller, body))
        if method == "POST" and path == "/plans":
            self._allow(caller, "ops")
            return self._mutation(caller, path, headers, raw, validate_plan, self.state.plan)
        raise not_found()
