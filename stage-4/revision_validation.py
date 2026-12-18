"""Validation for stage-4 advisory revisions and accepted risk."""
from __future__ import annotations

from errors import validation
from validation import _range, day, fields, identifier, integer


def validate_exploited(body: dict) -> dict:
    fields(body, {"day", "since"}, {"day"})
    result = {"day": day(body)}
    if "since" in body:
        result["since"] = integer(body["since"], 0, result["day"])
    return result


def validate_amendment(body: dict, ecosystem: str) -> dict:
    fields(body, {"day", "ranges", "severity"}, {"day"})
    if "ranges" not in body and "severity" not in body:
        raise validation("an amendment needs ranges or severity")
    result = {"day": day(body)}
    if "ranges" in body:
        ranges = body["ranges"]
        if not isinstance(ranges, list) or not 1 <= len(ranges) <= 10:
            raise validation("ranges must contain one to ten ranges")
        result["ranges"] = [_range(row, ecosystem) for row in ranges]
    if "severity" in body:
        result["severity"] = integer(body["severity"], 0, 100)
    return result


def validate_withdrawal(body: dict) -> dict:
    fields(body, {"day"}, {"day"})
    return {"day": day(body)}


def validate_acceptance(body: dict) -> dict:
    names = {"deployment_id", "advisory_id", "until", "day"}
    fields(body, names, names)
    result = {"deployment_id": identifier(body["deployment_id"], "deployment_id"),
              "advisory_id": identifier(body["advisory_id"], "advisory_id"),
              "until": integer(body["until"], 0), "day": day(body)}
    if result["until"] < result["day"]:
        raise validation("until must be at least day")
    return result
