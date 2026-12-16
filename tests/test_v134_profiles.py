"""V1.3.4 ADR-009 Part 1: multi-model profile bundles (c17a-ow, c17b-hybrid, c15-apex),
profile_lib validator, profile_switch atomic updater, and live OpenCode 1.19.6 resolution."""
import copy
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOST = os.path.join(ROOT, "host")
OPENCODE = os.environ.get("DF_OPENCODE", "/home/wsl/.opencode/bin/opencode")
PROFILES = ("c17a-ow", "c17b-hybrid", "c15-apex", "c17c-ow")


def _load_tool(name):
    spec = importlib.util.spec_from_file_location(f"df_tool_{name}", os.path.join(ROOT, "tools", f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pl = _load_tool("profile_lib")
ps = _load_tool("profile_switch")


@pytest.mark.parametrize("pname", PROFILES)
def test_profile_bundle_passes_validator(pname):
    assert pl.validate_profile(HOST, pname) == []
    prof = pl.load_profile(HOST, pname)
    assert prof["name"] == pname
    assert sorted(prof["seats"]) == sorted(pl.SEATS)


def test_active_file_defaults_to_c17c_ow():
    assert pl.active_profile_name(HOST) == "c17c-ow"
    prof = pl.load_profile(HOST)
    assert prof["seats"]["lead-architect"]["model"] == "moonshotai/kimi-k3.1-pro"
    assert prof["seats"]["core-builder"]["model"] == "moonshotai/kimi-k3.1-pro"
    assert prof["seats"]["gate-verifier"]["model"] == "deepseek/deepseek-v4.1-flash-1214"
    assert prof["seats"]["craft-reviewer"]["model"] == "moonshotai/kimi-k3.1-pro"


def test_validator_rejects_protocol_and_security_violations():
    prof = pl.load_profile(HOST, "c17a-ow")
    b_spec = prof["seats"]["core-builder"]
    b_cfg = json.load(open(os.path.join(pl.profile_dir(HOST, "c17a-ow"), "opencode-core-builder.json"), encoding="utf-8"))

    # 1. :exacto suffix forbidden
    bad = copy.deepcopy(b_cfg)
    bad["model"] = "openrouter/moonshotai/kimi-k3.1-pro:exacto"
    assert any("colon" in e for e in pl.validate_seat_config("core-builder", bad, b_spec))

    # 2. missing small_model
    bad = copy.deepcopy(b_cfg)
    bad.pop("small_model")
    assert any("small_model" in e for e in pl.validate_seat_config("core-builder", bad, b_spec))

    # 2b. unpaired limit.output (missing context) or missing output
    bad = copy.deepcopy(b_cfg)
    bad["provider"]["openrouter"]["models"]["moonshotai/kimi-k3.1-pro"]["limit"] = {"output": 16384}
    assert any("limit must pair" in e for e in pl.validate_seat_config("core-builder", bad, b_spec))
    bad = copy.deepcopy(b_cfg)
    bad["provider"]["openrouter"]["models"]["moonshotai/kimi-k3.1-pro"]["limit"] = {"context": 262144}
    assert any("limit must pair" in e for e in pl.validate_seat_config("core-builder", bad, b_spec))

    # 3. quantizations filter on open-weight seat forbidden
    bad = copy.deepcopy(b_cfg)
    bad["provider"]["openrouter"]["models"]["moonshotai/kimi-k3.1-pro"]["options"]["provider"]["quantizations"] = ["fp8"]
    assert any("quantizations" in e for e in pl.validate_seat_config("core-builder", bad, b_spec))

    # 4. allow_fallbacks=True on open-weight seat forbidden
    bad = copy.deepcopy(b_cfg)
    bad["provider"]["openrouter"]["models"]["moonshotai/kimi-k3.1-pro"]["options"]["provider"]["allow_fallbacks"] = True
    assert any("allow_fallbacks" in e for e in pl.validate_seat_config("core-builder", bad, b_spec))

    # 5. missing F3 Layer 1 denies
    for rel in ("review/stage-*/receipts/**", "review/stage-*/state.json"):
        bad = copy.deepcopy(b_cfg)
        bad["permission"]["read"].pop(rel)
        assert any(rel in e for e in pl.validate_seat_config("core-builder", bad, b_spec))

    # 6. broad /tmp/** external_directory forbidden (F4)
    bad = copy.deepcopy(b_cfg)
    bad["permission"]["external_directory"] = {"*": "deny", "/tmp/**": "allow"}
    assert any("external_directory" in e for e in pl.validate_seat_config("core-builder", bad, b_spec))

    # 7. missing ADR-009 read deny forbidden
    bad = copy.deepcopy(b_cfg)
    bad["permission"]["read"].pop("ADR-009-MULTI-MODEL-PROFILES.md")
    assert any("ADR-009-MULTI-MODEL-PROFILES.md" in e for e in pl.validate_seat_config("core-builder", bad, b_spec))

    # 8. proprietary seat must omit options
    h_prof = pl.load_profile(HOST, "c17b-hybrid")
    l_spec = h_prof["seats"]["lead-architect"]
    l_cfg = json.load(open(os.path.join(pl.profile_dir(HOST, "c17b-hybrid"), "opencode-lead-architect.json"), encoding="utf-8"))
    assert pl.validate_seat_config("lead-architect", l_cfg, l_spec) == []
    bad_prop = copy.deepcopy(l_cfg)
    bad_prop["provider"]["openrouter"]["models"]["anthropic/claude-opus-5.5"]["options"] = {"provider": {"order": ["Anthropic"]}}
    assert any("sticky caching" in e for e in pl.validate_seat_config("lead-architect", bad_prop, l_spec))


def test_profile_switch_updates_active_configs_mandates_and_freeze(tmp_path):
    repo = tmp_path / "repo"
    for rel in ("host", "mandates", "ref"):
        shutil.copytree(os.path.join(ROOT, rel), repo / rel, ignore=shutil.ignore_patterns("__pycache__"))
    for rel in ("FREEZE.md", "STAGE2-INFRASTRUCTURE-CONTRACT.md"):
        shutil.copy2(os.path.join(ROOT, rel), repo / rel)

    for pname in PROFILES:
        assert ps.switch_profile(str(repo), pname) == []
        assert ps.switch_profile(str(repo), pname, check_only=True) == []
        assert (repo / "host" / "opencode" / "ACTIVE").read_text(encoding="utf-8").strip() == pname
        prof = pl.load_profile(str(repo / "host"), pname)
        for seat in pl.SEATS:
            assert (repo / "host" / "opencode" / f"opencode-{seat}.json").read_bytes() == (
                repo / "host" / "opencode" / "profiles" / pname / f"opencode-{seat}.json"
            ).read_bytes()
            m_lines = (repo / "mandates" / f"{seat}.md").read_text(encoding="utf-8").splitlines()
            assert m_lines[:3] == pl.expected_mandate_header(prof["seats"][seat])
        # Verify FREEZE.md remains 24/24 valid
        ftext = (repo / "FREEZE.md").read_text(encoding="utf-8")
        block = re.search(r"^```\n(.*?)^```$", ftext, re.S | re.M).group(1)
        rows = [l.split("  ", 1) for l in block.splitlines() if l.strip()]
        assert len(rows) == 24
        for digest, rel in rows:
            assert hashlib.sha256((repo / rel).read_bytes()).hexdigest() == digest, (pname, rel)


@pytest.mark.skipif(not os.access(OPENCODE, os.X_OK), reason="opencode binary absent")
@pytest.mark.parametrize("seat", pl.SEATS)
def test_opencode_resolves_all_c17a_ow_seat_configs_live(tmp_path, seat):
    prof = pl.load_profile(HOST, "c17a-ow")
    model = prof["seats"][seat]["model"]
    cfg_path = os.path.join(pl.profile_dir(HOST, "c17a-ow"), f"opencode-{seat}.json")
    env = dict(os.environ, XDG_DATA_HOME=str(tmp_path / "data"), OPENROUTER_API_KEY="dummy-not-a-key",
               OPENCODE_CONFIG=cfg_path)
    p = subprocess.run([OPENCODE, "models", "openrouter", "--verbose"], capture_output=True, text=True,
                       env=env, cwd=str(tmp_path), timeout=120)
    assert p.returncode == 0, p.stderr[-1500:]
    text = "\n" + p.stdout
    marker = "\nopenrouter/" + model + "\n{"
    assert marker in text
    start = text.find(marker) + len(marker) - 1
    depth = 0
    for end, ch in enumerate(text[start:], start):
        depth += {"{": 1, "}": -1}.get(ch, 0)
        if depth == 0:
            break
    entry = json.loads(text[start:end + 1])
    caps = entry["capabilities"]
    assert entry["api"]["id"] == model
    assert caps["interleaved"] is False
    want_ctx = 131072 if seat == "gate-verifier" else 262144
    want_out = 32768 if seat == "gate-verifier" else 16384
    assert entry["limit"]["context"] == want_ctx and entry["limit"]["output"] == want_out
    if seat == "craft-reviewer":
        assert caps["attachment"] is True and caps["input"]["image"] is True


@pytest.mark.skipif(not os.access(OPENCODE, os.X_OK), reason="opencode binary absent")
def test_opencode_resolves_c17c_ow_verifier_live(tmp_path):
    prof = pl.load_profile(HOST, "c17c-ow")
    model = prof["seats"]["gate-verifier"]["model"]
    assert model == "deepseek/deepseek-v4.1-flash-1214"
    cfg_path = os.path.join(pl.profile_dir(HOST, "c17c-ow"), "opencode-gate-verifier.json")
    env = dict(os.environ, XDG_DATA_HOME=str(tmp_path / "data"), OPENROUTER_API_KEY="dummy-not-a-key",
               OPENCODE_CONFIG=cfg_path)
    p = subprocess.run([OPENCODE, "models", "openrouter", "--verbose"], capture_output=True, text=True,
                       env=env, cwd=str(tmp_path), timeout=120)
    assert p.returncode == 0, p.stderr[-1500:]
    text = "\n" + p.stdout
    marker = "\nopenrouter/" + model + "\n{"
    assert marker in text
    start = text.find(marker) + len(marker) - 1
    depth = 0
    for end, ch in enumerate(text[start:], start):
        depth += {"{": 1, "}": -1}.get(ch, 0)
        if depth == 0:
            break
    entry = json.loads(text[start:end + 1])
    caps = entry["capabilities"]
    assert entry["api"]["id"] == model
    assert caps["interleaved"] is False
    assert entry["limit"]["context"] == 131072 and entry["limit"]["output"] == 32768


def test_profile_dir_rejects_missing_open_weight_order(tmp_path):
    pdir = tmp_path / "bad-prof"
    shutil.copytree(pl.profile_dir(HOST, "c17a-ow"), pdir)
    prof = json.loads((pdir / "profile.json").read_text(encoding="utf-8"))
    prof["seats"]["core-builder"]["order"] = []
    (pdir / "profile.json").write_text(json.dumps(prof, indent=2), encoding="utf-8")
    errs = pl.validate_profile_dir(str(pdir))
    assert any("core-builder.order" in e for e in errs), errs


def test_profile_switch_prevalidates_freeze_without_partial_writes(tmp_path):
    repo = tmp_path / "repo"
    for rel in ("host", "mandates"):
        shutil.copytree(os.path.join(ROOT, rel), repo / rel, ignore=shutil.ignore_patterns("__pycache__"))
    (repo / "FREEZE.md").write_text("# broken freeze with no mandate entries\n", encoding="utf-8")
    before_active = (repo / "host" / "opencode" / "ACTIVE").read_text(encoding="utf-8")
    before_lead = (repo / "mandates" / "lead-architect.md").read_text(encoding="utf-8")
    errs = ps.switch_profile(str(repo), "c17b-hybrid")
    assert errs and any("FREEZE.md missing entry" in e for e in errs)
    assert (repo / "host" / "opencode" / "ACTIVE").read_text(encoding="utf-8") == before_active
    assert (repo / "mandates" / "lead-architect.md").read_text(encoding="utf-8") == before_lead
