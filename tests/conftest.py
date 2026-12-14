"""Pytest isolation guard (V1.3.6 B1.1 FIX-4): ensure no test ever writes to /var/factory
or reads live /opt/darkfactory defaults when DF_STATE / DF_CONFIG / DF_MANIFEST are unset."""
import json
import os
import sys
import pytest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.append(_TESTS_DIR)


@pytest.fixture(autouse=True)
def _isolate_factory_state_env(tmp_path, monkeypatch):
    state = tmp_path / "_df_state"
    state.mkdir(exist_ok=True)
    cfg = tmp_path / "_df_config.json"
    if not cfg.exists():
        cfg.write_text(
            json.dumps({
                "turn_budget_s": 1200,
                "craft_review_enabled": False,
                "allow_skip_preflight": False,
                "preflight_budget_s": 55,
                "reinject_cap": {"lead-architect": 3, "core-builder": 3, "gate-verifier": 3, "craft-reviewer": 2},
                "defer_cap": 3,
            }) + "\n",
            encoding="utf-8",
        )
    manifest = tmp_path / "_df_no_manifest"
    cur_state = os.environ.get("DF_STATE")
    if not cur_state or os.path.normpath(cur_state) == "/var/factory":
        monkeypatch.setenv("DF_STATE", str(state))
    cur_cfg = os.environ.get("DF_CONFIG")
    if not cur_cfg or os.path.normpath(cur_cfg) == "/opt/darkfactory/config.json":
        monkeypatch.setenv("DF_CONFIG", str(cfg))
    cur_man = os.environ.get("DF_MANIFEST")
    if not cur_man or os.path.normpath(cur_man).startswith("/opt/darkfactory"):
        monkeypatch.setenv("DF_MANIFEST", str(manifest))
