"""Executes the V1.2 contract's git seams on a real repository with the real hooks:
every transition's file set must pass the path map (re-audit CRIT-02), and every forbidden
write must be refused. Run: pytest -q ref/tests"""
import json, os, subprocess
import pytest
from conftest import w, plan_state, review_state
from dfref import gitops
from dfref.gitops import GitError

S = "S1/PLAN/A1/DISPATCH -> WRITE_TESTS in:D0123abcd"


def head_files(repo, rev="HEAD"):
    return set(gitops.git(repo, "ls-tree", "-r", "--name-only", rev).stdout.split())


def open_stage1(repo):
    w(repo, "plan/stage-1/ledger.md", "INTERFACE: http\nHEALTH: /\nREQ-01 | NEW | x | y | \"z\"\n")
    w(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | g | d\n")
    w(repo, "plan/stage-1/state.json", plan_state(1))
    w(repo, "plan/stage-1/dispatch.md", "raw $PORT `x` 'q'\n")
    return gitops.commit(repo, "lead-architect", S, ["plan/stage-1/"])


def test_full_two_stage_flow(repo):
    # Stage 1 DISPATCH opens the stage (no OPEN stage in HEAD yet) — V1.1 hook refused this.
    open_stage1(repo)
    # WRITE_TESTS: verifier initialises review state (V1.1 put tests_version in plan/ -> refused)
    w(repo, "verification/stage-1/test_a.py", "import pytest\n@pytest.mark.req('REQ-01')\ndef test_a():\n    assert 1\n")
    w(repo, "review/stage-1/state.json", review_state(1, tests_version=1))
    gitops.commit(repo, "gate-verifier", "S1/TESTS/A1/WRITE_TESTS -> TESTS_READY in:B",
                  ["verification/stage-1/", "review/stage-1/"])
    # AUTO TESTS_READY: lead touches plan only
    w(repo, "plan/stage-1/state.json", plan_state(1, current="WO-01"))
    gitops.commit(repo, "lead-architect", "S1/TESTS/A1/TESTS_READY -> BUILD in:B", ["plan/stage-1/state.json"])
    # BUILD
    w(repo, "stage-1/main.go", "package main\n")
    w(repo, "stage-1/build/out.bin", "ignored")
    b1 = gitops.commit(repo, "core-builder", "S1/WO-01/A1/BUILD -> VERIFY in:B", ["stage-1/"])
    assert "stage-1/build/out.bin" not in head_files(repo)          # .gitignore honoured
    # VERIFY with a verdict that matches the master receipt outside the repo
    rec = {"stage": 1, "work_order": "WO-01", "attempt": 1, "commit_sha": b1, "verdict": "ACCEPT",
           "route": "ACCEPTED", "reason": "NONE", "tests_sha256": "t1"}
    os.makedirs(os.path.join(os.environ["DF_STATE"], "receipts"))
    json.dump(rec, open(os.path.join(os.environ["DF_STATE"], "receipts", "1-WO-01-a1.json"), "w"))
    fm = "---\n" + "".join(f"{k}: {v}\n" for k, v in rec.items()) + "---\n## DEFECTS\n"
    w(repo, "review/VERDICT.md", fm)
    w(repo, "review/stage-1/WO-01-a1.md", fm)
    gitops.commit(repo, "gate-verifier", "S1/WO-01/A1/VERIFY -> ACCEPTED in:B", ["review/"])
    # AUTO ACCEPTED + stage close: DONE + report + frozen append
    w(repo, "plan/stage-1/state.json", plan_state(1, status="DONE", current="DONE"))
    w(repo, "plan/stage-1/report.md", "report\n")
    w(repo, "plan/frozen", "stage-1/\n")
    gitops.commit(repo, "lead-architect", "S1/WO-01/A1/ACCEPTED -> STAGE_DONE in:B",
                  ["plan/stage-1/", "plan/frozen"])
    # Stage 2: stage-init (in bin/turn begin, BEFORE the lead writes) then DISPATCH opens stage 2
    gitops.stage_init(repo, 2)
    assert os.path.exists(os.path.join(repo, "stage-2/main.go"))
    w(repo, "plan/stage-2/ledger.md", "INTERFACE: http\nHEALTH: /\nREQ-01 | BASELINE | x | y | \"z\"\n")
    w(repo, "plan/stage-2/wo.md", "")
    w(repo, "plan/stage-2/state.json", plan_state(2))
    gitops.commit(repo, "lead-architect", "S2/PLAN/A1/DISPATCH -> WRITE_TESTS in:Dabcdef01", ["plan/stage-2/"])
    # frozen stage-1 can no longer be touched by the builder
    w(repo, "stage-1/main.go", "package main // edit\n")
    with pytest.raises(GitError, match="frozen"):
        gitops.commit(repo, "core-builder", "S2/WO-01/A1/BUILD -> VERIFY in:B", ["stage-1/"])


@pytest.mark.parametrize("author,path,why", [
    ("lead-architect", "review/stage-1/state.json", "not writable"),
    ("gate-verifier", "plan/stage-1/state.json", "not writable"),
    ("core-builder", "verification/stage-1/test_x.py", "not writable"),
    ("core-builder", "bin/turn", "infra path"),
    ("core-builder", "stage-1/.env", "credentials"),
    ("core-builder", "stage-1/node_modules/a.js", "ignored|build output"),
])
def test_forbidden_writes(repo, author, path, why):
    open_stage1(repo)
    w(repo, path, "x\n")
    with pytest.raises(GitError, match=why):
        gitops.commit(repo, author, "S1/WO-01/A1/BUILD -> VERIFY in:B", [path])


def test_state_written_only_by_bin_turn(repo):
    open_stage1(repo)
    w(repo, "plan/stage-1/state.json", plan_state(1, current="WO-09"))
    with pytest.raises(GitError, match="only bin/turn"):
        gitops.commit(repo, "lead-architect", "S1/TESTS/A1/TESTS_READY -> BUILD in:B",
                      ["plan/stage-1/state.json"], turn=False)


def test_verdict_frontmatter_must_match_master_receipt(repo):
    open_stage1(repo)
    json.dump({"stage": 1, "work_order": "WO-01", "attempt": 1, "commit_sha": "c", "verdict": "REJECT",
               "route": "REPAIR", "reason": "NONE", "tests_sha256": "t"},
              open(os.path.join(os.environ["DF_STATE"], "r.json"), "w"))
    os.makedirs(os.path.join(os.environ["DF_STATE"], "receipts"))
    os.rename(os.path.join(os.environ["DF_STATE"], "r.json"), os.path.join(os.environ["DF_STATE"], "receipts", "1-WO-01-a1.json"))
    w(repo, "review/VERDICT.md", "---\nstage: 1\nwork_order: WO-01\nattempt: 1\ncommit_sha: c\nverdict: ACCEPT\n"
      "route: ACCEPTED\nreason: NONE\ntests_sha256: t\n---\n")
    with pytest.raises(GitError, match="verdict differs"):
        gitops.commit(repo, "gate-verifier", "S1/WO-01/A1/VERIFY -> ACCEPTED in:B", ["review/"])


def test_frozen_is_append_only_and_subject_regex(repo):
    open_stage1(repo)
    w(repo, "plan/stage-1/ledger.md", "changed\n")
    with pytest.raises(GitError, match="bad event subject"):
        gitops.commit(repo, "lead-architect", "fix ledger please", ["plan/stage-1/ledger.md"])


def test_factory_bot_copy_must_be_exact(repo):
    open_stage1(repo)
    w(repo, "stage-1/a.txt", "a\n")
    gitops.commit(repo, "core-builder", "S1/WO-01/A1/BUILD -> VERIFY in:B", ["stage-1/"])
    w(repo, "plan/stage-1/state.json", plan_state(1, status="DONE", current="DONE"))
    gitops.commit(repo, "lead-architect", "S1/WO-01/A1/ACCEPTED -> STAGE_DONE in:B", ["plan/stage-1/"])
    w(repo, "stage-2/a.txt", "tampered\n")
    with pytest.raises(GitError, match="exact copy"):
        gitops.commit(repo, "factory-bot", "S2/PLAN/A1/INIT -> INIT in:B", ["stage-2/"])


def test_builder_blocked_is_an_empty_commit_and_new_wo_rolls_back(repo):
    open_stage1(repo)
    w(repo, "stage-1/good.go", "package main\n")
    good = gitops.commit(repo, "core-builder", "S1/WO-01/A1/BUILD -> VERIFY in:B", ["stage-1/"])
    # later WO: builder leaves broken code and gives up
    w(repo, "stage-1/broken.go", "package main\nfunc {\n")
    gitops.commit(repo, "core-builder", "S1/WO-02/A1/BUILD -> BLOCKED in:B", empty=True)
    assert "stage-1/broken.go" not in head_files(repo)               # V1.1 committed it (re-audit HIGH-01)
    # child WO starts: bin/turn begin restores stage-1/ to the last ACCEPTED commit
    gitops.restore_dir(repo, "stage-1", good)
    assert sorted(os.listdir(os.path.join(repo, "stage-1"))) == ["good.go"]
    assert os.listdir(os.path.join(os.environ["DF_STATE"], "stash"))   # old content kept for debugging


def test_seats_never_stage_main_index(repo):
    open_stage1(repo)
    w(repo, "stage-1/x.go", "package main\n")
    subprocess.run(["git", "-C", repo, "add", "stage-1/x.go"], check=True)       # stray staged file
    w(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | g2 | d\n")
    gitops.commit(repo, "lead-architect", "S1/WO-01/A1/ESCALATE -> BUILD in:B", ["plan/stage-1/wo.md"])
    assert "stage-1/x.go" not in head_files(repo)


def test_tree_of_worktree_matches_commit(repo):
    open_stage1(repo)
    w(repo, "stage-1/m.go", "package main\n")
    w(repo, "stage-1/build/junk", "x")
    t = gitops.tree_of_worktree(repo, "stage-1")
    gitops.commit(repo, "core-builder", "S1/WO-01/A1/BUILD -> VERIFY in:B", ["stage-1/"])
    assert t == gitops.git(repo, "rev-parse", "HEAD:stage-1").stdout.strip()


def test_frozen_rewrite_refused(repo):
    open_stage1(repo)
    w(repo, "plan/frozen", "stage-0/\n")
    gitops.commit(repo, "lead-architect", "S1/WO-01/A1/ACCEPTED -> BUILD in:B", ["plan/frozen"])
    w(repo, "plan/frozen", "other/\n")
    with pytest.raises(GitError, match="append-only"):
        gitops.commit(repo, "lead-architect", "S1/WO-02/A1/ACCEPTED -> BUILD in:B", ["plan/frozen"])
