"""Shared constants of the V1.2 contract (§1, §8)."""
import os, re

SEATS = ("lead-architect", "core-builder", "gate-verifier", "craft-reviewer")
BOTS = ("factory-bot", "operator")
INFRA_PREFIXES = ("bin/", ".githooks/", "mandates/", "verification/gate.sh", "verification/lib/", "FACTORY.md")
CRED_RX = re.compile(r"(^|/)(agent_config\.yaml|\.env[^/]*|[^/]*\.key|[^/]*\.pem|id_[^/]*)$")
BUILD_RX = re.compile(r"(^|/)(node_modules|\.venv|\.next|dist|target)/")
MAX_BYTES = 2 * 1024 * 1024
SUBJECT_RX = re.compile(
    r"^(S\d+/[A-Za-z0-9.\-]+/A[1-3]/[A-Z_]+ -> [A-Z_]+ in:(D[0-9a-f]{8}|B|[RNFT][0-9a-f]{7}|P|E)"
    r"|S\d+/PLAN/A1/INIT -> INIT in:B|OPERATOR: .+)$")


def state_dir():
    d = os.environ.get("DF_STATE", "/var/factory")
    if os.environ.get("PYTEST_CURRENT_TEST") and os.path.normpath(d) == "/var/factory":
        raise RuntimeError("refusing default /var/factory state_dir under pytest; set DF_STATE to a tmp path")
    return d
