import hashlib
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfref import gitops
from dfref.paths import INFRA_PREFIXES
from dfturn.protocol import verify_infra_manifest


def _write_manifest(repo: str, out_path: str) -> int:
    rels = []
    for pref in INFRA_PREFIXES:
        target = os.path.join(repo, pref.rstrip("/"))
        if os.path.isfile(target):
            rels.append(pref)
        elif os.path.isdir(target):
            for cur, dirs, files in os.walk(target):
                dirs[:] = sorted(d for d in dirs if d != "__pycache__")
                for fn in sorted(files):
                    if fn.endswith(".pyc"):
                        continue
                    rels.append(os.path.relpath(os.path.join(cur, fn), repo).replace(os.sep, "/"))
    rels = sorted(set(rels))
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        for rel in rels:
            digest = hashlib.sha256(open(os.path.join(repo, rel), "rb").read()).hexdigest()
            f.write(f"{digest}  {rel}\n")
    return len(rels)


def _init_base_repo(tmp_dir: str, with_stage_state: bool = False):
    repo = os.path.join(tmp_dir, "repo")
    state = os.path.join(tmp_dir, "state")
    manifest = os.path.join(tmp_dir, "manifest.sha256")
    os.makedirs(repo)
    for sub in ("inbox", "outbox", "confirmed", "counters", "turn", "receipts", "mutants", "jobs", "defer", "stash", "logs/gate", "preflight"):
        os.makedirs(os.path.join(state, sub), exist_ok=True)
    for d in ("bin", ".githooks", "mandates", "verification"):
        shutil.copytree(os.path.join(ROOT, d), os.path.join(repo, d))
    shutil.copy2(os.path.join(ROOT, "FACTORY.md"), os.path.join(repo, "FACTORY.md"))
    shutil.copy2(os.path.join(ROOT, ".gitignore"), os.path.join(repo, ".gitignore"))
    if with_stage_state:
        os.makedirs(os.path.join(repo, "plan/stage-1"), exist_ok=True)
        os.makedirs(os.path.join(repo, "review/stage-1"), exist_ok=True)
        os.makedirs(os.path.join(repo, "stage-1"), exist_ok=True)
        json.dump({"stage": 1, "status": "OPEN", "baseline_reqs": [], "changed_reqs": [], "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "PENDING"}}}, open(os.path.join(repo, "plan/stage-1/state.json"), "w"))
        json.dump({"stage": 1, "repairs_sent": 0, "cap": 6, "rejected": [], "signatures": {}, "verdicts": []}, open(os.path.join(repo, "review/stage-1/state.json"), "w"))
        open(os.path.join(repo, "stage-1/app.py"), "w").write("print('ok')\n")

    subprocess.run(["git", "-C", repo, "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", repo, "config", "core.hooksPath", ".githooks"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.name", "operator"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.email", "operator@factory.local"], check=True)
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    env_op = dict(os.environ, **gitops.ident_env("operator"))
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: init"], check=True, env=env_op)
    head_sha = gitops.git(repo, "rev-parse", "HEAD").stdout.strip()
    assert _write_manifest(repo, manifest) > 10
    assert verify_infra_manifest(repo, manifest) == []
    return repo, state, manifest, head_sha


def test_manifest_tampering_blocks_turn_commit_and_gate_diff_audit(tmp_path):
    repo, state, manifest, _ = _init_base_repo(str(tmp_path / "turn_case"), with_stage_state=False)
    lead_env = {**os.environ, "DF_REPO": repo, "DF_STATE": state, "DF_MANIFEST": manifest, "DF_SEAT": "lead-architect"}
    r_pre = subprocess.run(
        [os.path.join(repo, "bin", "preturn-hook"), "--sender", "@human", "--message-id", "m1"],
        input="Build service", text=True, capture_output=True, cwd=repo, env=lead_env,
    )
    assert r_pre.returncode == 0, r_pre.stdout + r_pre.stderr
    assert json.loads(r_pre.stdout)["outcome"] == "WORK"

    with open(os.path.join(repo, "FACTORY.md"), "a", encoding="utf-8") as f:
        f.write("\ntampered\n")
    assert any("FACTORY.md" in e for e in verify_infra_manifest(repo, manifest))

    r_commit = subprocess.run(
        [os.path.join(repo, "bin", "turn"), "commit"],
        capture_output=True, text=True, cwd=repo, env=lead_env,
    )
    assert r_commit.returncode == 3 and "infra manifest mismatch" in r_commit.stdout

    repo2, state2, manifest2, head2 = _init_base_repo(str(tmp_path / "gate_case"), with_stage_state=True)
    with open(os.path.join(repo2, "FACTORY.md"), "a", encoding="utf-8") as f:
        f.write("\ntampered\n")
    json.dump(
        {"case": "VERIFY", "stage": 1, "wo": "WO-01", "attempt": 1, "key": "S1/WO-01/A1", "in_commit_sha": head2},
        open(os.path.join(state2, "turn/gate-verifier.json"), "w"),
    )
    gate_env = {**os.environ, "DF_REPO": repo2, "DF_STATE": state2, "DF_MANIFEST": manifest2, "DF_SEAT": "gate-verifier"}
    r_gate = subprocess.run(
        [os.path.join(repo2, "verification", "gate.sh"), "run"],
        capture_output=True, text=True, cwd=repo2, env=gate_env,
    )
    assert r_gate.returncode == 4, r_gate.stdout + r_gate.stderr
    rc = json.load(open(os.path.join(state2, "receipts/1-WO-01-a1.json"), encoding="utf-8"))
    assert rc["verdict"] == "INFRA" and rc["route"] == "ESCALATE" and rc["reason"] == "INFRA"
