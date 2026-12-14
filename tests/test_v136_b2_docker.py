"""V1.3.6 Batch 2 — Docker E2E tests (T8-09b; T5-13b, T7-09..T7-14 added in their commits)."""
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
from unittest import mock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN_LIB = os.path.join(ROOT, "bin", "lib")
if BIN_LIB not in sys.path:
    sys.path.insert(0, BIN_LIB)


def _has_runner_image() -> bool:
    return bool(
        shutil.which("docker")
        and subprocess.run(["docker", "image", "inspect", "df-runner:v1"], capture_output=True).returncode == 0
    )


def _load_preflight_mod(name: str = "tp_b2_docker"):
    p = os.path.join(ROOT, "bin", "test-preflight")
    loader = importlib.machinery.SourceFileLoader(name, p)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


# T8-09b [D] R->G
def test_t8_09b_live_hardened_preflight_valid_suite_ok(tmp_path):
    assert _has_runner_image(), "docker and df-runner:v1 required for T8-09b"
    from test_v136_b1_t3 import _setup_write_tests_repo, _write

    repo, state, cfg, env = _setup_write_tests_repo(tmp_path)
    _write(
        repo,
        "verification/stage-1/test_valid.py",
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_health(http):\n"
        "    r = http.get('/health')\n"
        "    assert r.status_code == 200 and r.json().get('status') == 'ok'\n",
    )
    tp = _load_preflight_mod("tp_t8_09b")
    recorded_cmds = []
    real_run = subprocess.run

    def spy_run(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd[:2] == ["docker", "run"]:
            recorded_cmds.append(list(cmd))
        return real_run(cmd, *args, **kwargs)

    with mock.patch.dict(os.environ, env):
        with mock.patch.object(tp.subprocess, "run", side_effect=spy_run):
            doc, rc = tp.run_preflight(1, repo=repo, config_path=cfg)

    assert rc == 0 and doc["status"] == "OK", doc
    assert doc["selected_count"] == 1
    assert doc["executed_a"] == doc["selected_count"] and doc["executed_b"] == doc["selected_count"], doc
    assert len(recorded_cmds) >= 1
    cmd_s = " ".join(recorded_cmds[0])
    for flag in (
        "--cpus 2", "--memory 2g", "--pids-limit 512", "--cap-drop ALL",
        "--security-opt no-new-privileges", "--read-only",
        "--tmpfs /tmp:rw,size=256m", "-e PYTHONDONTWRITEBYTECODE=1",
    ):
        assert flag in cmd_s, (flag, cmd_s)
