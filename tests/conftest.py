"""Pytest isolation guard (V1.3.6 B1.1 FIX-4 + B2 T8 A2-8.9): ensure no test ever writes to
/var/factory or reads live /opt/darkfactory config/manifest/handles defaults."""
import json
import os
import sys
import pytest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT_DIR = os.path.dirname(_TESTS_DIR)
_BIN_LIB = os.path.join(_ROOT_DIR, "bin", "lib")
if _TESTS_DIR not in sys.path:
    sys.path.append(_TESTS_DIR)
if _BIN_LIB not in sys.path:
    sys.path.append(_BIN_LIB)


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
    handles = tmp_path / "_df_no_handles.json"
    cur_state = os.environ.get("DF_STATE")
    if not cur_state or os.path.normpath(cur_state) == "/var/factory":
        monkeypatch.setenv("DF_STATE", str(state))
    cur_cfg = os.environ.get("DF_CONFIG")
    if not cur_cfg or os.path.normpath(cur_cfg) == "/opt/darkfactory/config.json":
        monkeypatch.setenv("DF_CONFIG", str(cfg))
    cur_man = os.environ.get("DF_MANIFEST")
    if not cur_man or os.path.normpath(cur_man).startswith("/opt/darkfactory"):
        monkeypatch.setenv("DF_MANIFEST", str(manifest))
    cur_handles = os.environ.get("DF_HANDLES_FILE")
    if not cur_handles or os.path.normpath(cur_handles).startswith("/opt/darkfactory"):
        monkeypatch.setenv("DF_HANDLES_FILE", str(handles))
    # V1.3.7 P3 (K-7 / L-18): isolate XDG_DATA_HOME and OpenRouter base URL so tests never read host auth.json or hit public network
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "_xdg"))
    monkeypatch.setenv("DF_OPENROUTER_BASE_URL", "http://127.0.0.1:9")
    # V1.3.6 B2 T8 (A2-8.9 / A3-19): patch HOST_CONFIG_PATH so in-process DF_SEAT calls stay hermetic
    from dfturn import engine as _engine
    monkeypatch.setattr(_engine, "HOST_CONFIG_PATH", str(cfg))
