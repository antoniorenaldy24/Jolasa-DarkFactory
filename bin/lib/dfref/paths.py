"""Shared constants of the V1.2 contract (§1, §8)."""
import importlib.util as _ilu
import os, re, sys

SEATS = ("lead-architect", "core-builder", "gate-verifier", "craft-reviewer")
BOTS = ("factory-bot", "operator")
INFRA_PREFIXES = ("bin/", ".githooks/", "mandates/", "verification/gate.sh", "verification/lib/", "FACTORY.md")
CRED_RX = re.compile(r"(^|/)(agent_config\.yaml|\.env[^/]*|[^/]*\.key|[^/]*\.pem|id_[^/]*)$")
BUILD_RX = re.compile(r"(^|/)(node_modules|\.venv|\.next|dist|target)/")
MAX_BYTES = 2 * 1024 * 1024
SUBJECT_RX = re.compile(
    r"^(S\d+/[A-Za-z0-9.\-]+/A[1-3]/[A-Z_]+ -> [A-Z_]+ in:(D[0-9a-f]{8}|B|[RNFT][0-9a-f]{7}|P|E)"
    r"|S\d+/PLAN/A1/INIT -> INIT in:B|OPERATOR: .+)$")


def _seatctx():
    if "dfref.seatctx" in sys.modules:
        return sys.modules["dfref.seatctx"]
    if __package__:
        try:
            from . import seatctx as _sc
            return _sc
        except ImportError:
            pass
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seatctx.py")
    spec = _ilu.spec_from_file_location("dfref.seatctx", p)
    mod = _ilu.module_from_spec(spec)
    sys.modules["dfref.seatctx"] = mod
    spec.loader.exec_module(mod)
    return mod


def state_dir():
    d = _seatctx().trusted_env("DF_STATE", "/var/factory") or "/var/factory"
    if os.environ.get("PYTEST_CURRENT_TEST") and os.path.normpath(d) == "/var/factory":
        raise RuntimeError("refusing default /var/factory state_dir under pytest; set DF_STATE to a tmp path")
    return d
