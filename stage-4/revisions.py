"""Advisory revision, exploitation and acceptance mutations."""
from __future__ import annotations

from catalog import advisory_view
from errors import conflict, not_found
from exposures import advisory_reconcile


def _require_live(advisory: dict) -> None:
    if advisory["withdrawn_day"] is not None:
        raise conflict("withdrawn", "advisory is withdrawn")


def _save_advisory(state, advisory: dict, day: int) -> None:
    upserts, deletes = advisory_reconcile(state, advisory, day)
    state.store.mutate(day, advisories=[advisory], exposures=upserts,
                       remove_exposures=deletes)
    state.advisories[advisory["advisory_id"]] = advisory
    for key in deletes:
        state.exposures.pop(key, None)
    for row in upserts:
        state.exposures[(row["deployment_id"], row["advisory_id"])] = row
    state._committed(day)


def amend(state, advisory_id: str, body: dict) -> tuple[int, dict]:
    with state.lock:
        current = state.require_advisory(advisory_id)
        state._stale(body["day"])
        _require_live(current)
        updated = {**current, **{name: body[name] for name in ("ranges", "severity")
                                if name in body}, "amended_day": body["day"]}
        _save_advisory(state, updated, body["day"])
        return 200, {"advisory": advisory_view(updated)}


def withdraw(state, advisory_id: str, body: dict) -> tuple[int, dict]:
    with state.lock:
        current = state.require_advisory(advisory_id)
        state._stale(body["day"])
        _require_live(current)
        updated = {**current, "withdrawn_day": body["day"]}
        _save_advisory(state, updated, body["day"])
        return 200, {"advisory": advisory_view(updated)}


def exploited(state, advisory_id: str, body: dict) -> tuple[int, dict]:
    with state.lock:
        current = state.require_advisory(advisory_id)
        state._stale(body["day"])
        _require_live(current)
        if current["exploited_day"] is not None:
            raise conflict("already_exploited", "advisory is already flagged")
        since = body.get("since", body["day"])
        if since < current["published_day"]:
            raise conflict("before_publication", "exploitation predates publication")
        updated = {**current, "exploited_day": since}
        state.store.mutate(body["day"], advisories=[updated])
        state.advisories[advisory_id] = updated
        state._committed(body["day"])
        return 200, {"advisory": advisory_view(updated)}


def accept(state, caller: dict, body: dict) -> tuple[int, dict]:
    with state.lock:
        state._stale(body["day"])
        deployment = state.require_deployment(body["deployment_id"])
        if caller["kind"] == "team" and deployment["team_id"] != caller["team_id"]:
            raise not_found("deployment not found")
        advisory_id = body["advisory_id"]
        pair = (body["deployment_id"], advisory_id)
        advisory = state.advisories.get(advisory_id)
        if advisory is None or advisory["withdrawn_day"] is not None or pair not in state.exposures:
            raise conflict("not_exposed", "deployment has no open exposure to the advisory")
        row = {"deployment_id": body["deployment_id"], "advisory_id": advisory_id,
               "from": body["day"], "until": body["until"]}
        state.store.mutate(body["day"], acceptances=[row])
        state.acceptances.append(row)
        state._committed(body["day"])
        return 201, {"acceptance": dict(row)}
