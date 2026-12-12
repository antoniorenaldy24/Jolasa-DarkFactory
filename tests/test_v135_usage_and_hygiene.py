"""V1.3.5 Commit 2 tests:
- tools/export_usage.py OpenCode SQLite -> official usage.json schema + compatibility with TLV harness.usage.review().
- bin/release-check discovery via $DF_STATE/inbox/dispatch-stage-N.meta.json when committed state.json omits host paths.
- FACTORY.md & README.md hygiene (valid submission_check CLI, no stale Near AI routing claim).
"""
import importlib.machinery
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_mod(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_export_usage_matches_official_schema_and_tlv_review(tmp_path):
    eu = _load_mod("eu_v135", os.path.join(ROOT, "tools", "export_usage.py"))
    ws = tmp_path / "my-sandbox"
    ws.mkdir()
    other_ws = tmp_path / "other-sandbox"
    other_ws.mkdir()
    db = tmp_path / "opencode.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE session (id TEXT PRIMARY KEY, directory TEXT)")
    con.execute("CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT)")
    con.execute("INSERT INTO session VALUES ('s1', ?)", (str(ws),))
    con.execute("INSERT INTO session VALUES ('s2', ?)", (str(ws),))
    con.execute("INSERT INTO session VALUES ('s_other', ?)", (str(other_ws),))
    msgs = [
        ("m1", "s1", 1797048935000, json.dumps({
            "modelID": "moonshotai/kimi-k3.1-pro",
            "cost": 0.05,
            "tokens": {"input": 1000, "output": 200, "reasoning": 300, "cache": {"read": 4000, "write": 50}},
        })),
        ("m2", "s1", 1797049000000, json.dumps({
            "modelID": "moonshotai/kimi-k3.1-pro",
            "cost": 0.02,
            "tokens": {"input": 500, "output": 100, "reasoning": 50, "cache": {"read": 2000, "write": 0}},
        })),
        ("m3", "s2", 1797049100000, json.dumps({
            "modelID": "deepseek/deepseek-v4.1-flash-1017",
            "cost": 0.001,
            "tokens": {"input": 300, "output": 150, "reasoning": 250, "cache": {"read": 1000, "write": 0}},
        })),
        ("m4", "s_other", 1797049200000, json.dumps({
            "modelID": "anthropic/claude-opus-5.5",
            "cost": 1.0,
            "tokens": {"input": 9999, "output": 9999, "reasoning": 0, "cache": {"read": 0, "write": 0}},
        })),
    ]
    con.executemany("INSERT INTO message VALUES (?, ?, ?, ?)", msgs)
    con.commit()
    con.close()

    out_path = tmp_path / "usage.json"
    rc = eu.main([str(ws), "--db", str(db), "--out", str(out_path)])
    assert rc == 0
    doc = json.loads(out_path.read_text(encoding="utf-8"))
    assert doc["workspace"] == "my-sandbox"
    assert doc["sessions"] == 2
    assert set(doc["models"].keys()) == {"moonshotai/kimi-k3.1-pro", "deepseek/deepseek-v4.1-flash-1017"}
    kimi = doc["models"]["moonshotai/kimi-k3.1-pro"]
    assert kimi["input"] == 1500
    assert kimi["cache_read"] == 6000
    assert kimi["cache_write"] == 50
    assert kimi["output"] == 650  # 200+300+100+50 (output + reasoning)
    assert kimi["sessions"] == 1
    assert kimi["first"] < kimi["last"]

    # Verify zero undeclared/disallowed flags against official TLV harness.usage.review()
    tlv_usage = "/home/wsl/df-audit-bridge/refs/tlv-buildathon-2026/harness/usage.py"
    if os.path.isfile(tlv_usage):
        hu = _load_mod("tlv_hu", tlv_usage)
        rev = hu.review(doc, declared=["moonshotai/kimi-k3.1-pro", "deepseek/deepseek-v4.1-flash-1017"], disallowed=())
        assert rev["model_flags"] == "", rev


def test_release_check_discovers_pkg_from_state_meta_when_state_json_redacted(tmp_path, monkeypatch):
    rc_mod = _load_mod("rc_meta_v135", os.path.join(ROOT, "bin", "release-check"))
    repo = tmp_path / "repo"
    state = tmp_path / "state"
    pkg = tmp_path / "pkg"
    spec = pkg / "challenges" / "dispatch" / "spec" / "stage-1.md"
    spec.parent.mkdir(parents=True)
    spec.write_text("# Dispatch stage 1\n", encoding="utf-8")
    (pkg / "challenges" / "dispatch" / "test").mkdir(parents=True)
    (pkg / "harness").mkdir(parents=True)
    (pkg / "harness" / "cli.py").write_text("# stub\n", encoding="utf-8")

    # Committed state.json has NO host path (only basename file)
    (repo / "plan" / "stage-1").mkdir(parents=True)
    (repo / "plan" / "stage-1" / "state.json").write_text(
        json.dumps({"stage": 1, "dispatch_source": {"file": "stage-1.md", "bytes": 19, "sha256": "0" * 64}}),
        encoding="utf-8",
    )
    # Private host $DF_STATE/inbox/dispatch-stage-1.meta.json holds the real local path
    (state / "inbox").mkdir(parents=True)
    (state / "inbox" / "dispatch-stage-1.meta.json").write_text(
        json.dumps({"path": str(spec), "bytes": 19, "sha256": "0" * 64}),
        encoding="utf-8",
    )
    monkeypatch.setattr(rc_mod, "REPO", str(repo))
    monkeypatch.setattr(rc_mod, "STATE", str(state))
    monkeypatch.delenv("DF_HARNESS_PKG", raising=False)
    monkeypatch.delenv("DF_HARNESS_TRACK", raising=False)

    found_pkg, found_track, err = rc_mod._discover_pkg_and_track(1)
    assert err is None and found_track == "dispatch" and found_pkg == os.path.realpath(str(pkg))


def test_docs_hygiene_factory_cli_and_readme_current():
    fac = open(os.path.join(ROOT, "FACTORY.md"), encoding="utf-8").read()
    assert "--check <package> <track>" in fac
    assert "--kickoff" not in fac
    assert "tools/export_usage.py" in fac

    rd = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    assert "Near AI" not in rd
    assert "DF_MAX_SESSION_STEPS=42" not in rd

def test_export_usage_handles_empty_missing_special_path_and_seconds_ts(tmp_path):
    eu = _load_mod("eu_edge_v135", os.path.join(ROOT, "tools", "export_usage.py"))
    ws = tmp_path / "ws"
    ws.mkdir()

    # Missing DB
    assert eu.collect_opencode_usage(str(ws), db_path=str(tmp_path / "nope.db"))["sessions"] == 0

    # 0-byte DB (no session table)
    empty_db = tmp_path / "empty.db"
    empty_db.write_bytes(b"")
    assert eu.collect_opencode_usage(str(ws), db_path=str(empty_db))["sessions"] == 0

    # Partial DB (session table exists with matching row, message table missing)
    part_db = tmp_path / "partial.db"
    pcon = sqlite3.connect(str(part_db))
    pcon.execute("CREATE TABLE session (id TEXT PRIMARY KEY, directory TEXT)")
    pcon.execute("INSERT INTO session VALUES ('s1', ?)", (str(ws),))
    pcon.commit()
    pcon.close()
    assert eu.collect_opencode_usage(str(ws), db_path=str(part_db))["sessions"] == 0

    # Path with '?' and '#' + seconds timestamp + null-tokens row skipped
    weird_dir = tmp_path / "dir?a#b"
    weird_dir.mkdir()
    db = weird_dir / "opencode.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE session (id TEXT PRIMARY KEY, directory TEXT)")
    con.execute("CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT)")
    con.execute("INSERT INTO session VALUES ('s1', ?)", (str(ws),))
    con.execute("INSERT INTO message VALUES ('m_no_tok', 's1', 1797048935, ?)", (json.dumps({"modelID": "x/y"}),))
    con.execute("INSERT INTO message VALUES ('m_ok', 's1', 1797048935, ?)", (json.dumps({
        "modelID": "moonshotai/kimi-k3.1-pro",
        "tokens": {"input": 10, "output": 5, "reasoning": 7, "cache": {"read": 20, "write": 0}},
    }),))
    con.commit()
    con.close()
    doc = eu.collect_opencode_usage(str(ws), db_path=str(db))
    assert doc["sessions"] == 1
    assert list(doc["models"].keys()) == ["moonshotai/kimi-k3.1-pro"]
    assert doc["models"]["moonshotai/kimi-k3.1-pro"]["output"] == 12
    assert doc["models"]["moonshotai/kimi-k3.1-pro"]["first"].startswith("2026-12-12T")
    assert eu._iso_utc("") == "" and eu._iso_utc("bad") == ""
