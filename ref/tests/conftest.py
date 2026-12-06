import json, os, shutil, subprocess, sys
import pytest

GITIGNORE = ("**/node_modules/**\n**/.venv/**\n**/dist/**\n**/target/**\n**/.next/**\n**/build/**\n*.log\n"
             "!stage-*/vendor/**\n")
REF = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REF, "lib"))


def w(repo, rel, text):
    p = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)


def plan_state(n, status="OPEN", current="TESTS", **kw):
    return json.dumps({"schema": "df.plan/1.2", "stage": n, "status": status, "current": current, **kw})


def review_state(n, **kw):
    return json.dumps({"schema": "df.review/1.2", "stage": n, "cap": 10, "repairs_sent": 0, **kw})


@pytest.fixture
def repo(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("DF_STATE", str(state))
    r = str(tmp_path / "repo")
    os.makedirs(r)
    subprocess.run(["git", "init", "-q", "-b", "main", r], check=True)
    shutil.copytree(os.path.join(REF, "hooks"), os.path.join(r, ".githooks"))
    shutil.copytree(os.path.join(REF, "lib"), os.path.join(r, "bin", "lib"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(os.path.join(REF, "bin", "run"), os.path.join(r, "bin", "run"))
    w(r, "mandates/lead-architect.md", "m\n")
    w(r, ".gitignore", GITIGNORE)
    subprocess.run(["git", "-C", r, "config", "core.hooksPath", ".githooks"], check=True)
    env = dict(os.environ, GIT_AUTHOR_NAME="operator", GIT_AUTHOR_EMAIL="op@x", GIT_COMMITTER_NAME="operator",
               GIT_COMMITTER_EMAIL="op@x")
    subprocess.run(["git", "-C", r, "add", "-A"], check=True, env=env)
    subprocess.run(["git", "-C", r, "commit", "-q", "-m", "OPERATOR: bootstrap"], check=True, env=env)
    return r
