"""V1.3.4 T8: `SPEC_FILE: <path>` dispatches are read by bin/turn from the kickoff roots and
materialized byte for byte as plan/stage-N/dispatch.md."""
import hashlib
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfturn import specfile  # noqa: E402

WD_SPEC = "/home/wsl/df-audit-bridge/refs/dark-factory-wearedevs/pocketful/spec/stage-1.md"
MENTION = "@[[991e9ccd-db35-47c5-bf31-594b046df040]]"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def test_requested_path_parsing():
    assert specfile.requested_path("Build a service\nwith two endpoints") is None
    assert specfile.requested_path(f"{MENTION} \n\nSPEC_FILE: /home/wsl/kickoff/sf/stage-1.md\n") == "/home/wsl/kickoff/sf/stage-1.md"
    assert specfile.requested_path("@lead-architect SPEC_FILE:   /k/a b.md  ") == "/k/a b.md"
    with pytest.raises(specfile.SpecFileError, match="single line"):
        specfile.requested_path("SPEC_FILE: /k/s.md\nalso build a CLI")
    with pytest.raises(specfile.SpecFileError, match="no path"):
        specfile.requested_path("SPEC_FILE:")


def test_load_checks_roots_type_size_and_encoding(tmp_path):
    roots = tmp_path / "kickoff"
    (roots / "sf").mkdir(parents=True)
    good = roots / "sf" / "stage-1.md"
    good.write_bytes(b"# Stage 1\r\nexact bytes \xe2\x9c\x93 kept\n")
    text, info = specfile.load(str(good), [str(roots)])
    assert text.encode("utf-8") == good.read_bytes()
    assert info == {"path": str(good), "bytes": len(good.read_bytes()), "sha256": _sha(good.read_bytes())}
    outside = tmp_path / "elsewhere.md"
    outside.write_text("x\n")
    link = roots / "sf" / "link.md"
    link.symlink_to(outside)
    cases = [
        ("relative/stage-1.md", [str(roots)], "must be absolute"),
        (str(good), [], "no kickoff_roots"),
        (str(outside), [str(roots)], "outside the kickoff roots"),
        (str(link), [str(roots)], "outside the kickoff roots"),
        (str(roots / "sf" / "missing.md"), [str(roots)], "not a readable file"),
        (str(roots / "sf"), [str(roots)], "not a readable file"),
    ]
    for path, rts, why in cases:
        with pytest.raises(specfile.SpecFileError, match=why):
            specfile.load(path, rts)
    for name, data, why in [("empty.md", b"", "empty"), ("nul.md", b"a\x00b", "not a text file"),
                            ("latin.md", b"caf\xe9\n", "not UTF-8"), ("big.md", b"x" * 65, "larger than 64")]:
        (roots / name).write_bytes(data)
        with pytest.raises(specfile.SpecFileError, match=why):
            specfile.load(str(roots / name), [str(roots)], max_bytes=64)


def _spec_source(tmp_path):
    if os.path.isfile(WD_SPEC):
        return WD_SPEC, os.path.dirname(os.path.dirname(os.path.dirname(WD_SPEC)))
    root = tmp_path / "kickoff"
    (root / "demo" / "spec").mkdir(parents=True)
    spec = root / "demo" / "spec" / "stage-1.md"
    spec.write_text("# Stage 1\n" + "".join(f"- requirement line {i} with `data-testid=\"row-{i}\"`\n" for i in range(600)))
    return str(spec), str(root)


def _hook(repo, state, cfg, mid, body, seat="lead-architect"):
    from test_topology_d import _env
    p = subprocess.run([os.path.join(repo, "bin", "preturn-hook"), "--sender", "@human", "--message-id", mid],
                       input=body, text=True, capture_output=True, cwd=repo, env=_env(repo, state, cfg, seat))
    assert p.returncode == 0, p.stdout + p.stderr
    return json.loads(p.stdout)


def _set_roots(cfg, roots):
    with open(cfg, encoding="utf-8") as f:
        conf = json.load(f)
    conf["kickoff_roots"] = roots
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump(conf, f)


def test_spec_file_dispatch_is_materialized_byte_for_byte(tmp_path):
    from test_topology_d import _commit, _extract_msg, _setup_repo, _write
    from dfturn.protocol import parse_header
    spec, root = _spec_source(tmp_path)
    with open(spec, "rb") as f:
        src = f.read()
    assert len(src) > 5000                                   # over the BAND web UI paste limit
    repo, state, cfg = _setup_repo(tmp_path)
    _set_roots(cfg, [root])
    res = _hook(repo, state, cfg, "m-spec", f"{MENTION} \n\nSPEC_FILE: {spec}\n")
    assert res["outcome"] == "WORK", res
    disp = os.path.join(repo, "plan", "stage-1", "dispatch.md")
    with open(disp, "rb") as f:
        assert _sha(f.read()) == _sha(src)
    assert f"Dispatch source: SPEC_FILE {os.path.basename(spec)} ({len(src)} B, sha256 {_sha(src)[:12]})" in res["raw_output"]
    with open(os.path.join(state, "inbox", "dispatch-stage-1.md"), "rb") as f:
        assert f.read() == src

    _write(repo, "plan/stage-1/ledger.md", "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | GET /health 200 | status 200 | \"health\"\n")
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Health | 200\n")
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    msg = _extract_msg(out)
    assert f"Spec: SPEC_FILE {os.path.basename(spec)} ({len(src)} B, sha256 {_sha(src)[:12]})" in msg
    blob = subprocess.run(["git", "-C", repo, "show", "HEAD:plan/stage-1/dispatch.md"], capture_output=True, check=True).stdout
    assert _sha(blob) == _sha(src)
    st = json.loads(subprocess.run(["git", "-C", repo, "show", "HEAD:plan/stage-1/state.json"], capture_output=True,
                                   text=True, check=True).stdout)
    assert st["dispatch_source"] == {"file": os.path.basename(spec), "bytes": len(src), "sha256": _sha(src), "redacted": False}
    meta = json.loads(open(os.path.join(state, "inbox", "dispatch-stage-1.meta.json"), encoding="utf-8").read())
    assert meta["path"] == spec
    assert parse_header(msg)["action"] == "WRITE_TESTS"

    # one dispatch per stage: a second SPEC_FILE while the stage is OPEN is not steering
    res2 = _hook(repo, state, cfg, "m-spec-2", f"SPEC_FILE: {spec}")
    assert res2["outcome"] == "NO_REPLY" and "no mid-stage steering" in res2["why"]


def test_refused_spec_file_opens_no_stage_and_keeps_the_number(tmp_path):
    from test_topology_d import _setup_repo
    spec, root = _spec_source(tmp_path)
    repo, state, cfg = _setup_repo(tmp_path)
    _set_roots(cfg, [str(tmp_path / "nowhere")])
    res = _hook(repo, state, cfg, "m-bad", f"SPEC_FILE: {spec}")
    assert res["outcome"] == "NO_REPLY" and res["why"].startswith("SPEC_FILE refused:") and "outside the kickoff roots" in res["why"]
    assert not os.path.exists(os.path.join(repo, "plan", "stage-1"))
    with open(os.path.join(state, "logs", "spec-file.log"), encoding="utf-8") as f:
        assert "REFUSED stage=1 message=m-bad" in f.read()
    res = _hook(repo, state, cfg, "m-extra", f"SPEC_FILE: {spec}\nand please hurry")
    assert res["outcome"] == "NO_REPLY" and "single line" in res["why"]
    _set_roots(cfg, [root])
    res = _hook(repo, state, cfg, "m-good", f"SPEC_FILE: {spec}")
    assert res["outcome"] == "WORK" and "STAGE: 1" in res["raw_output"]


def test_spec_without_trailing_newline_stays_exact_through_commit(tmp_path):
    from test_topology_d import _commit, _setup_repo, _write
    root = tmp_path / "kickoff"
    root.mkdir()
    spec = root / "stage-1.md"
    spec.write_bytes(b"# Stage 1\nServe /health.")             # no final newline
    repo, state, cfg = _setup_repo(tmp_path)
    _set_roots(cfg, [str(root)])
    assert _hook(repo, state, cfg, "m-nl", f"SPEC_FILE: {spec}")["outcome"] == "WORK"
    _write(repo, "plan/stage-1/ledger.md", "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | GET /health 200 | status 200 | \"Serve /health.\"\n")
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Health | 200\n")
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    blob = subprocess.run(["git", "-C", repo, "show", "HEAD:plan/stage-1/dispatch.md"], capture_output=True, check=True).stdout
    assert blob == spec.read_bytes()


def test_spec_file_with_a_credential_shape_is_redacted(tmp_path):
    from test_topology_d import _setup_repo
    root = tmp_path / "kickoff"
    root.mkdir()
    spec = root / "stage-1.md"
    token = "Bearer " + "tok" + "7" * 24
    spec.write_text(f"# Stage 1\nAdmins send `Authorization: {token}`.\n")
    repo, state, cfg = _setup_repo(tmp_path)
    _set_roots(cfg, [str(root)])
    res = _hook(repo, state, cfg, "m-r", f"SPEC_FILE: {spec}")
    assert res["outcome"] == "WORK"
    with open(os.path.join(repo, "plan", "stage-1", "dispatch.md"), encoding="utf-8") as f:
        disp = f.read()
    assert token not in disp and "[REDACTED-bearer-token]" in disp and token not in res["raw_output"]
    turn = json.load(open(os.path.join(state, "turn", "lead-architect.json"), encoding="utf-8"))
    assert turn["dispatch_source"]["redacted"] is True


def test_spec_file_check_tool(tmp_path):
    root = tmp_path / "kickoff"
    root.mkdir()
    spec = root / "stage-1.md"
    spec.write_text("# Stage 1\n")
    tool = os.path.join(ROOT, "tools", "spec_file_check.py")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env.pop("DF_KICKOFF_ROOTS", None)
    p = subprocess.run([sys.executable, tool, str(spec), "--roots", str(root)], capture_output=True, text=True, env=env)
    assert p.returncode == 0 and f"post to @lead-architect: SPEC_FILE: {spec}" in p.stdout
    p = subprocess.run([sys.executable, tool, str(spec), "--roots", str(tmp_path / "x")], capture_output=True, text=True, env=env)
    assert p.returncode == 1 and p.stdout.startswith("REFUSED:")


def test_requested_path_accepts_standalone_mention_line_before_spec_file():
    """Live rehearsal fix: BAND mention on its own line followed by newline + SPEC_FILE must parse."""
    body = "@antoniorenaldy24/lead-architect \nSPEC_FILE: /home/wsl/kickoff/stage-1.md"
    assert specfile.requested_path(body) == "/home/wsl/kickoff/stage-1.md"
    body_multi = "@lead-architect\n@antoniorenaldy24/lead-architect\nSPEC_FILE: /home/wsl/kickoff/stage-2.md\n"
    assert specfile.requested_path(body_multi) == "/home/wsl/kickoff/stage-2.md"
    # Extra non-mention steering text is STILL refused!
    with pytest.raises(specfile.SpecFileError):
        specfile.requested_path("@antoniorenaldy24/lead-architect\nSPEC_FILE: /home/wsl/kickoff/stage-1.md\nplease hurry")
