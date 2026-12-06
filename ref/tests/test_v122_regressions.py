"""V1.2.2 regression tests: one or more per finding of the V1.2.1 re-audits (Carbon High CRIT-01/02,
HIGH-01, MED-01, LOW-01; Neon XHigh M1-M5). Names carry the finding id. Carbon's T37-T41 and Neon's
five proposed tests are all included."""
import json, os, subprocess, sys, time
import pytest
from conftest import w, plan_state, REF
from dfref import gitops, guards, outbox, procs
from dfref.gitops import GitError
from test_git_seams import open_stage1
from test_v121_regressions import close_stage1

RUN = os.path.join(REF, "bin", "run")


def run(seat, *args, env=None, cwd=None, state=None):
    e = dict(os.environ, DF_SEAT=seat, **(env or {}))
    if state:
        e["DF_STATE"] = str(state)
    if cwd:
        e["DF_REPO"] = str(cwd)
    return subprocess.run([sys.executable, RUN, *args], capture_output=True, text=True, env=e, cwd=cwd)


# ------------------------------------------------------------------ outbox (Carbon CRIT-01, Neon M1/M2)
def test_T37_carbon_crit01_neon_m1_reinject_cap_reached_across_wakes(tmp_path, monkeypatch):
    monkeypatch.setenv("DF_STATE", str(tmp_path))
    seq = []
    for _ in range(3):                                        # every wake runs bin/turn begin -> set_slot
        outbox.set_slot("core-builder", "S1/WO-01/A1/BUILD", "WORK_PENDING")
        seq.append(outbox.hook_decision("core-builder", "S1/WO-01/A1/BUILD", False, False, 2))
    assert seq == ["REINJECT", "REINJECT", "EMERGENCY"]
    assert outbox.count("core-builder", "reinjects", "S1/WO-02/A1/BUILD") == 0     # a new KEY starts from zero


def test_T37b_counters_survive_interleaved_turns_of_other_keys(tmp_path, monkeypatch):
    """A stuck KEY's re-injects interleave with redeliveries/nudges answered NO_REPLY on the same
    seat; each rewrites the slot. Counters live per KEY outside the slot, so the cap still holds."""
    monkeypatch.setenv("DF_STATE", str(tmp_path))
    seq = []
    for i in range(3):
        outbox.set_slot("core-builder", "S1/WO-01/A1/BUILD", "WORK_PENDING")
        seq.append(outbox.hook_decision("core-builder", "S1/WO-01/A1/BUILD", False, False, 2))
        outbox.set_slot("core-builder", f"S1/WO-00/A{i % 3 + 1}/BUILD", "NO_REPLY")   # interleaved stale message
    assert seq == ["REINJECT", "REINJECT", "EMERGENCY"]


def test_neon_m2_hallucinated_no_reply_during_work_is_not_a_settlement(tmp_path, monkeypatch):
    monkeypatch.setenv("DF_STATE", str(tmp_path))
    outbox.set_slot("core-builder", "K", "WORK_PENDING")
    assert outbox.hook_decision("core-builder", "K", False, True, 2) == "REINJECT"
    outbox.set_slot("core-builder", "K2", "NO_REPLY")                        # a protocol NO_REPLY still settles
    assert outbox.hook_decision("core-builder", "K2", False, True, 2) == "SETTLE_NO_REPLY"


def test_T38_carbon_crit01b_wake_clears_stale_defer_marker(tmp_path, monkeypatch):
    monkeypatch.setenv("DF_STATE", str(tmp_path))
    os.makedirs(tmp_path / "defer")
    (tmp_path / "defer" / "lead-architect.json").write_text('{"jid": "old"}')
    outbox.set_slot("lead-architect", "K", "SEND", "@b", "m", "c1")
    assert not (tmp_path / "defer" / "lead-architect.json").exists()
    assert outbox.hook_decision("lead-architect", "K", False, False, 3) == "POST_SLOT"


# ------------------------------------------------------------------ hook (Carbon CRIT-02)
def _emergency_close(repo, n, extra=()):
    w(repo, f"plan/stage-{n}/state.json", plan_state(n, status="BLOCKED", current="BLOCKED"))
    for p in extra:
        w(repo, p, "x\n")
    return gitops.commit(repo, "lead-architect", f"S{n}/PLAN/A1/DISPATCH -> STAGE_BLOCKED in:E",
                         [f"plan/stage-{n}/"], extra_env={"DF_HOOK": "1"})


def test_T39_carbon_crit02_emergency_dispatch_close_passes_the_hook(repo):
    _emergency_close(repo, 1)                                  # stage 1, nothing in HEAD yet
    st = json.loads(gitops.git(repo, "show", "HEAD:plan/stage-1/state.json").stdout)
    assert st["status"] == "BLOCKED"
    gitops.stage_init(repo, 2)                                 # previous stage BLOCKED without code
    _emergency_close(repo, 2)                                  # stage 2 as well


def test_T39_emergency_close_requires_DF_HOOK_and_only_state_files(repo):
    w(repo, "plan/stage-1/state.json", plan_state(1, status="BLOCKED", current="BLOCKED"))
    with pytest.raises(GitError, match="does not open stage 1"):
        gitops.commit(repo, "lead-architect", "S1/PLAN/A1/DISPATCH -> STAGE_BLOCKED in:E", ["plan/stage-1/"])
    with pytest.raises(GitError, match="emergency DISPATCH close may only write"):
        _emergency_close(repo, 1, extra=["plan/stage-1/ledger.md"])


# ------------------------------------------------------------------ bin/run (Carbon HIGH-01, MED-01, LOW-01)
@pytest.fixture
def secret_repo(repo):
    w(repo, "verification/stage-1/test_s.py", "SECRET_ORACLE_991\n")
    w(repo, "stage-1/main.go", "package main\n")
    gitops.commit(repo, "operator", "OPERATOR: seed", ["verification/", "stage-1/"], turn=False)
    return repo


@pytest.mark.parametrize("args", [
    ("-c", "true\ngit log -p -n 2"),
    ("-c", "PAGER=cat git log -p -n 2"),
    ("-c", "(git log -p -n 2)"),
    ("--", "env", "git", "log", "-p", "-n", "2"),
    ("--", "timeout", "5", "git", "log", "-p"),
    ("-c", "true\ngit tag bypassed"),
    ("-c", "curl -s https://example.invalid\necho localhost"),
    ("--", "bash", "-c", "git log -p"),
    ("--", "python3", "-c", "import subprocess; subprocess.run(['git','log','-p'])"),
])
def test_T40_carbon_high01_builder_shell_bypasses_denied(secret_repo, args):
    r = run("core-builder", "x", *args, cwd=secret_repo, state=os.environ["DF_STATE"])
    assert r.returncode == 126 and "SECRET_ORACLE_991" not in r.stdout, (args, r.stdout)
    assert "bypassed" not in gitops.git(secret_repo, "tag").stdout


@pytest.mark.parametrize("seat", ["gate-verifier", "lead-architect"])
def test_T40_nested_git_writes_denied_for_every_seat(secret_repo, seat):
    for args in (("--", "bash", "-c", "git commit -m x"), ("-c", "true\ngit -c user.name=x add -A"),
                 ("--", "env", "GIT_PAGER=cat", "git", "tag", "t1")):
        r = run(seat, "x", *args, cwd=secret_repo, state=os.environ["DF_STATE"])
        assert r.returncode == 126, (seat, args, r.stdout)


def test_T41_carbon_med01_git_blame_works_and_stays_filtered(secret_repo):
    r = run("core-builder", "b", "--", "git", "blame", "stage-1/main.go", cwd=secret_repo, state=os.environ["DF_STATE"])
    assert r.returncode == 0 and "package main" in r.stdout
    r = run("core-builder", "b", "--", "git", "blame", "review/stage-1/receipts/WO-01-a1.json",
            cwd=secret_repo, state=os.environ["DF_STATE"])
    assert r.returncode == 126


def test_T41_carbon_low01_verdict_edit_resets_no_progress(secret_repo):
    st = os.environ["DF_STATE"]
    for _ in range(21):
        r = run("gate-verifier", "n", "--", "true", cwd=secret_repo, state=st)
    assert "NO-PROGRESS" in r.stdout
    w(secret_repo, "review/VERDICT.md", "---\n---\n## DEFECTS\n1. x\n")
    r = run("gate-verifier", "n", "--", "true", cwd=secret_repo, state=st)
    assert "NO-PROGRESS" not in r.stdout


# ------------------------------------------------------------------ attachable jobs (Neon M3, M5)
def test_neon_m3_vendor_fetch_never_kills_itself_while_filling_vendor(repo):
    st = os.environ["DF_STATE"]
    w(repo, "bin/vendor-fetch", "#!/bin/sh\nmkdir -p stage-1/vendor\necho a > stage-1/vendor/a.whl\nsleep 2\n"
      "echo b > stage-1/vendor/b.whl\necho VENDORED\n")
    os.chmod(os.path.join(repo, "bin/vendor-fetch"), 0o755)
    os.makedirs(os.path.join(st, "turn"), exist_ok=True)
    json.dump({"key": "S1/WO-01/A1/BUILD", "began": time.time()}, open(os.path.join(st, "turn", "core-builder.json"), "w"))
    env = {"DF_JOB_POLL_S": "0.5"}
    for _ in range(20):
        r = run("core-builder", "vf", "--", "bin/vendor-fetch", env=env, cwd=repo, state=st)
        if r.returncode != 75:
            break
    assert r.returncode == 0 and "VENDORED" in r.stdout
    assert len([d for d in os.listdir(os.path.join(st, "jobs")) if not d.endswith(".json")]) == 1


def _gate(tmp_path, body):
    (tmp_path / "verification").mkdir(exist_ok=True)
    (tmp_path / "verification" / "gate.sh").write_text("#!/bin/sh\n" + body)
    os.chmod(tmp_path / "verification" / "gate.sh", 0o755)


def test_neon_m5_defer_cap_and_outcome_stays_first_line(tmp_path, monkeypatch):
    st = tmp_path / "st"
    monkeypatch.setenv("DF_STATE", str(st))
    _gate(tmp_path, "sleep 30\n")
    os.makedirs(st / "turn")
    json.dump({"key": "S1/WO-01/A1/VERIFY", "began": time.time() - 5000}, open(st / "turn" / "gate-verifier.json", "w"))
    json.dump({"fp": procs.fingerprint("gate-verifier", str(tmp_path)), "n": 40}, open(st / "turn" / "gate-verifier-calls.json", "w"))
    env = {"DF_JOB_POLL_S": "0.5", "DF_TURN_BUDGET_S": "1000"}
    for i in range(3):
        outbox.set_slot("gate-verifier", "S1/WO-01/A1/VERIFY", "WORK_PENDING")          # the wake
        r = run("gate-verifier", "g", "--", "verification/gate.sh", "run", env=env, cwd=tmp_path, state=st)
        assert r.stdout.splitlines()[0] == "OUTCOME: NO_REPLY" and "DEFERRED" in r.stdout, r.stdout
    outbox.set_slot("gate-verifier", "S1/WO-01/A1/VERIFY", "WORK_PENDING")
    r = run("gate-verifier", "g", "--", "verification/gate.sh", "run", env=env, cwd=tmp_path, state=st)
    assert r.returncode == 124 and "3 turn budgets" in r.stdout
    assert not (st / "defer" / "gate-verifier.json").exists()


# ------------------------------------------------------------------ guards (Neon M4)
UI = ("import pytest\nfrom playwright.sync_api import expect\n@pytest.mark.req('REQ-07')\n"
      "def test_home(page, base_url):\n    page.goto(base_url)\n    expect(page.get_by_text('Hello')).to_be_visible()\n")
RAISES = ("import pytest\n@pytest.mark.req('REQ-08')\ndef test_bad(http):\n    with pytest.raises(ValueError):\n"
          "        http.get('/x').json()['missing']\n")


def test_neon_m4_playwright_expect_and_pytest_raises_are_assertions():
    assert guards.strengthen_only({}, {"test_ui.py": UI, "test_r.py": RAISES}) == []


@pytest.mark.parametrize("weak", [
    UI.replace("expect(page.get_by_text('Hello')).to_be_visible()", "expect(page.get_by_text('Hello'))"),
    UI.replace("expect(page.get_by_text('Hello')).to_be_visible()", "expect(True).to_be_truthy()"),
    UI.replace("    expect(page.get_by_text('Hello')).to_be_visible()\n", "    pass\n"),
])
def test_neon_m4_hollow_expect_is_still_refused(weak):
    assert guards.strengthen_only({}, {"test_ui.py": weak})


# ------------------------------------------------------------------ stage_init (Carbon LOW-01.2, counter-proposal)
def test_stage_init_recall_never_overwrites_work_on_disk(repo):
    open_stage1(repo)
    close_stage1(repo)
    gitops.stage_init(repo, 2)
    w(repo, "stage-2/main.go", "package main // builder work in progress\n")
    gitops.stage_init(repo, 2)                                 # late re-call: must not roll anything back
    assert "work in progress" in open(os.path.join(repo, "stage-2/main.go")).read()
    os.unlink(os.path.join(repo, "stage-2/main.go"))           # a missing copy is re-materialised
    gitops.stage_init(repo, 2)
    assert os.path.exists(os.path.join(repo, "stage-2/main.go"))
