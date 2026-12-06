"""V1.2.1 regression tests: one or more per finding of the V1.2 re-audits (Carbon High, Neon XHigh).
Each test name carries the finding id it pins."""
import json, os, subprocess, sys, time
import pytest
from conftest import w, plan_state, review_state, REF
from dfref import gitops, guards, outbox, procs
from dfref.gitops import GitError
from test_git_seams import open_stage1, head_files

RUN = os.path.join(REF, "bin", "run")


def close_stage1(repo, with_code=True):
    if with_code:
        w(repo, "stage-1/main.go", "package main\n")
        gitops.commit(repo, "core-builder", "S1/WO-01/A1/BUILD -> VERIFY in:B", ["stage-1/"])
    w(repo, "plan/stage-1/state.json", plan_state(1, status="DONE" if with_code else "BLOCKED", current="DONE"))
    gitops.commit(repo, "lead-architect", "S1/WO-01/A1/ACCEPTED -> STAGE_DONE in:B", ["plan/stage-1/"])


# ------------------------------------------------------------------ git / hook
def test_carbon_crit01_vendor_build_dirs_are_committed(repo):
    open_stage1(repo)
    for p in ("stage-1/vendor/pkg/dist/index.js", "stage-1/vendor/mod/build/x.go", "stage-1/vendor/node_modules/a/i.js",
              "stage-1/dist/bundle.js", "stage-1/ui/build/app.js", "stage-1/main.go"):
        w(repo, p, "x\n")
    gitops.commit(repo, "core-builder", "S1/WO-01/A1/BUILD -> VERIFY in:B", ["stage-1/"])
    files = head_files(repo)
    assert {"stage-1/vendor/pkg/dist/index.js", "stage-1/vendor/mod/build/x.go", "stage-1/vendor/node_modules/a/i.js"} <= files
    assert not {"stage-1/dist/bundle.js", "stage-1/ui/build/app.js"} & files


def test_high01_crit02_stage_init_is_idempotent(repo):
    open_stage1(repo)
    close_stage1(repo)
    a = gitops.stage_init(repo, 2)
    b = gitops.stage_init(repo, 2)                      # redelivery / re-inject / crash recovery
    assert a == b and os.path.exists(os.path.join(repo, "stage-2/main.go"))
    assert gitops.git(repo, "log", "--format=%s").stdout.count("S2/PLAN/A1/INIT") == 1


def test_neon_crit02_stage_init_after_stage_blocked_without_code(repo):
    open_stage1(repo)
    close_stage1(repo, with_code=False)
    assert gitops.stage_init(repo, 2) is None
    assert os.listdir(os.path.join(repo, "stage-2")) == []


def test_neon_crit02_restore_dir_refuses_a_subtree_sha_without_wiping(repo):
    open_stage1(repo)
    w(repo, "stage-1/keep.go", "package main\n")
    gitops.commit(repo, "core-builder", "S1/WO-01/A1/BUILD -> VERIFY in:B", ["stage-1/"])
    sub = gitops.git(repo, "rev-parse", "HEAD:stage-1").stdout.strip()
    with pytest.raises(ValueError, match="not a commit"):
        gitops.restore_dir(repo, "stage-1", sub)
    assert os.listdir(os.path.join(repo, "stage-1")) == ["keep.go"]


def test_neon_crit02_deleting_plan_frozen_is_refused(repo):
    open_stage1(repo)
    w(repo, "plan/frozen", "stage-0/\n")
    gitops.commit(repo, "lead-architect", "S1/WO-01/A1/ACCEPTED -> BUILD in:B", ["plan/frozen"])
    os.unlink(os.path.join(repo, "plan/frozen"))
    with pytest.raises(GitError, match="cannot be deleted"):
        gitops.commit(repo, "lead-architect", "S1/WO-02/A1/ACCEPTED -> BUILD in:B", ["plan/frozen"])


def _receipt(state, **kw):
    rec = {"stage": 1, "work_order": "WO-01", "attempt": 1, "commit_sha": "c0ffee", "verdict": "INFRA",
           "route": "ESCALATE", "reason": "INFRA", "tests_sha256": "012345e6", **kw}
    os.makedirs(os.path.join(state, "receipts"), exist_ok=True)
    raw = json.dumps(rec, indent=1)
    open(os.path.join(state, "receipts", "1-WO-01-a1.json"), "w").write(raw)
    return rec, raw


def test_carbon_med02_quoted_yaml_and_crlf_accepted(repo):
    open_stage1(repo)
    rec, raw = _receipt(os.environ["DF_STATE"])
    fm = "---\r\n" + "".join(f'{k}: "{v}"\r\n' for k, v in rec.items()) + "---\r\n## DEFECTS\r\n"
    w(repo, "review/VERDICT.md", fm)
    w(repo, "review/stage-1/receipts/WO-01-a1.json", raw)
    gitops.commit(repo, "gate-verifier", "S1/WO-01/A1/VERIFY -> ESCALATE in:B", ["review/"])


def test_carbon_med02_missing_frontmatter_refused(repo):
    open_stage1(repo)
    _receipt(os.environ["DF_STATE"])
    w(repo, "review/VERDICT.md", "verdict: ACCEPT\n## DEFECTS\n")
    with pytest.raises(GitError, match="missing gate frontmatter"):
        gitops.commit(repo, "gate-verifier", "S1/WO-01/A1/VERIFY -> ACCEPTED in:B", ["review/"])


def test_neon_high03_receipt_copy_and_archive_must_match_master(repo):
    open_stage1(repo)
    rec, raw = _receipt(os.environ["DF_STATE"], verdict="REJECT", route="REPAIR", reason="NONE")
    fm = "---\n" + "".join(f"{k}: {v}\n" for k, v in rec.items()) + "---\n## DEFECTS\n1. x\n"
    w(repo, "review/VERDICT.md", fm)
    w(repo, "review/stage-1/WO-01-a1.md", fm.replace("verdict: REJECT", "verdict: ACCEPT"))
    w(repo, "review/stage-1/receipts/WO-01-a1.json", raw.replace("REJECT", "ACCEPT"))
    with pytest.raises(GitError) as e:
        gitops.commit(repo, "gate-verifier", "S1/WO-01/A1/VERIFY -> REPAIR in:B", ["review/"])
    assert "byte-identical" in e.value.out and "WO-01-a1.md: verdict differs" in e.value.out


def test_neon_low01_null_fields_compare_equal(repo):
    open_stage1(repo)
    rec, raw = _receipt(os.environ["DF_STATE"], commit_sha=None)
    fm = "---\n" + "".join(f"{k}: {'null' if v is None else v}\n" for k, v in rec.items()) + "---\n"
    w(repo, "review/VERDICT.md", fm)
    gitops.commit(repo, "gate-verifier", "S1/WO-01/A1/VERIFY -> ESCALATE in:B", ["review/"])


# ------------------------------------------------------------------ strengthen-only guard
BASE = {"t.py": "import pytest\n@pytest.mark.req('REQ-01')\ndef test_a(http):\n    assert http.get('/x').json()['v'] == 42\n"}


@pytest.mark.parametrize("label,new", [
    ("assert True", BASE["t.py"].replace("http.get('/x').json()['v'] == 42", "True")),
    ("early return", BASE["t.py"].replace("    assert", "    return\n    assert")),
    ("module pytestmark skip", "import pytest\npytestmark = pytest.mark.skip\n" + BASE["t.py"][14:]),
    ("bare skip()", BASE["t.py"].replace("    assert", "    skip('x')\n    assert")),
    ("skipif decorator", BASE["t.py"].replace("@pytest.mark.req", "@pytest.mark.skipif(True, reason='x')\n@pytest.mark.req")),
])
def test_neon_crit03_strengthen_only_bypasses_are_refused(label, new):
    assert guards.strengthen_only(BASE, {"t.py": new}), label


def test_carbon_med01_class_methods_do_not_collide_and_multi_arg_marks():
    src = ("import pytest\nclass TestA:\n    @pytest.mark.req('REQ-01', 'REQ-02')\n    def test_ok(self, http):\n"
           "        assert http.get('/a').status_code == 200\nclass TestB:\n    @pytest.mark.req('REQ-01')\n"
           "    def test_ok(self, http):\n        assert http.get('/b').status_code == 200\n")
    inv, errs = guards.test_inventory({"t.py": src})
    assert set(inv) == {"t.py::TestA::test_ok", "t.py::TestB::test_ok"} and not errs
    assert inv["t.py::TestA::test_ok"][0] == {"REQ-01", "REQ-02"}
    weakened = src.replace("        assert http.get('/a').status_code == 200\n", "        from pytest import skip; skip()\n")
    assert guards.strengthen_only({"t.py": src}, {"t.py": weakened})


def test_neon_crit03_conftest_hooks_and_syntax_errors_are_errors():
    errs = guards.strengthen_only({}, {"conftest.py": "def pytest_collection_modifyitems(items):\n    items.clear()\n",
                                       "t.py": "def test_(:\n"})
    assert any("forbidden" in e for e in errs) and any("syntax error" in e for e in errs)


# ------------------------------------------------------------------ static scan
@pytest.mark.parametrize("path,text,expect", [
    ("a.js", 'const g = "/*";\nload("https://cdn.tailwindcss.com");\nconst h = "*/";\n', True),     # Neon CRIT-03
    ("a.js", 'const sep = "\\\\", url = "//evil-cdn.example.com/p.js";\n', True),                     # Carbon MED-03
    ("a.css", "body{background:url(//cdn.example.com/x.png)}\n/* https://ok.example.org */\n", True),
    ("a.py", "x = 1  # see https://docs.python.org/3/\n", False),                                     # inline py comment
    ("i.html", "<script>\n// https://example.com/doc\nlet a = 1 /* //x.example.com */\n</script>\n", False),
    ("h_test.go", 'const u = "https://example.com"\n', False),                                        # unit tests skipped
    ("ui.test.ts", 'fetch("https://example.com")\n', False),
    ("i.html", '<link href="https://fonts.googleapis.com/css2">\n', True),
    ("m.go", '// https://example.com\nconst x = "http://localhost:8080"\n', False),
])
def test_static_scan_lexer(path, text, expect):
    assert bool(guards.static_scan({path: text})) == expect, guards.static_scan({path: text})


# ------------------------------------------------------------------ repro literals
def test_carbon_high04_quote_parity_and_standard_literals():
    defects = 'repro: "text/plain" instead of "ZX-99-unique-input"; header "Content-Type" must be "application/json"'
    src = {"h.go": 'if in == "ZX-99-unique-input" { return }\nif r.Header.Get("Content-Type") != "application/json" {}\n'}
    hits = guards.repro_literal_hits(src, defects, "REQ-01 | NEW | x")
    assert len(hits) == 1 and "ZX-99" in hits[0][1]


# ------------------------------------------------------------------ outbox / confirmed set / hook order
def test_neon_crit01_confirmed_set_survives_later_turns(tmp_path, monkeypatch):
    monkeypatch.setenv("DF_STATE", str(tmp_path))
    outbox.set_slot("lead-architect", "S1/WO-01/A1/ACCEPTED", "SEND", "@h", "m", "c10")
    outbox.confirm("lead-architect", "c10")
    outbox.set_slot("lead-architect", "S1/WO-02/A1/ACCEPTED", "SEND", "@h", "m", "c14")   # slot overwritten
    outbox.confirm("lead-architect", "c14")
    assert outbox.is_confirmed("lead-architect", "c10") and outbox.is_confirmed("lead-architect", "c14")


def test_carbon_high02_hook_order_defer_first_stale_slot_never_posted(tmp_path, monkeypatch):
    monkeypatch.setenv("DF_STATE", str(tmp_path))
    outbox.set_slot("gate-verifier", "OLD/KEY", "SEND", "@x", "old", "c1")            # unconfirmed slot of another KEY
    assert outbox.hook_decision("gate-verifier", "NEW/KEY", False, False, 2) == "REINJECT"
    assert outbox.hook_decision("gate-verifier", "NEW/KEY", False, False, 2) == "REINJECT"
    assert outbox.hook_decision("gate-verifier", "NEW/KEY", False, False, 2) == "EMERGENCY"
    os.makedirs(tmp_path / "defer")
    (tmp_path / "defer" / "gate-verifier.json").write_text('{"jid": "j"}')
    assert outbox.hook_decision("gate-verifier", "NEW/KEY", False, True, 2) == "DEFER_WAIT"


def test_neon_high02_startup_sweep_finds_unconfirmed_send(tmp_path, monkeypatch):
    monkeypatch.setenv("DF_STATE", str(tmp_path))
    outbox.set_slot("core-builder", "K", "SEND", "@v", "m", "c7")
    outbox.set_slot("gate-verifier", "K2", "SEND", "@a", "m", "c8")
    outbox.confirm("gate-verifier", "c8")
    assert [s for s, _ in outbox.sweep(["core-builder", "gate-verifier"])] == ["core-builder"]


# ------------------------------------------------------------------ bin/run
def run(seat, *args, env=None, cwd=None, state=None):
    e = dict(os.environ, DF_SEAT=seat, **(env or {}))
    if state:
        e["DF_STATE"] = str(state)
    if cwd:
        e["DF_REPO"] = str(cwd)
    return subprocess.run([sys.executable, RUN, *args], capture_output=True, text=True, env=e, cwd=cwd)


@pytest.mark.parametrize("args", [
    ("--", "git", "-C", ".", "commit", "-m", "x"),
    ("--", "git", "-c", "user.name=gate-verifier", "add", "review/VERDICT.md"),
    ("--", "cat", "verification"),
    ("-c", "git log -p -n 3 | head -60"),
    ("--", "git", "cat-file", "-p", "HEAD"),
    ("--", "git", "archive", "HEAD"),
    ("--", "bin/turn", "emergency"),
])
def test_bin_run_builder_denials(tmp_path, args):
    r = run("core-builder", "x", *args, state=tmp_path / "st", cwd=tmp_path)
    assert r.returncode == 126, (args, r.stdout)


def test_bin_run_denies_dynamic_state_path(tmp_path):
    st = tmp_path / "custom-state"
    r = run("lead-architect", "x", "--", "ls", str(st / "logs" / "gate"), state=st, cwd=tmp_path)
    assert r.returncode == 126


def test_bin_run_history_never_shows_verification(repo):
    w(repo, "verification/stage-1/test_s.py", "SECRET_ASSERT_123\n")
    gitops.commit(repo, "operator", "OPERATOR: seed", ["verification/"], turn=False)
    for args in (("--", "git", "log", "-p"), ("--", "git", "log", "-p", "--", "."), ("--", "git", "show", "HEAD")):
        r = run("core-builder", "h", *args, cwd=repo, state=os.environ["DF_STATE"])
        assert r.returncode == 0 and "SECRET_ASSERT_123" not in r.stdout, args


def test_neon_med02_malformed_timeout_is_usage_error(tmp_path):
    r = run("core-builder", "x", "--timeout", "10", state=tmp_path, cwd=tmp_path)
    assert r.returncode == 2 and "usage" in r.stdout


def _gate(tmp_path, body):
    g = tmp_path / "verification"
    g.mkdir(exist_ok=True)
    (g / "gate.sh").write_text("#!/bin/sh\n" + body)
    os.chmod(g / "gate.sh", 0o755)


def _turn(state, seat, key, began=None):
    os.makedirs(os.path.join(state, "turn"), exist_ok=True)
    json.dump({"key": key, "began": began or time.time()}, open(os.path.join(state, "turn", f"{seat}.json"), "w"))


def test_carbon_crit02_undelivered_job_never_answers_a_new_key(tmp_path):
    st = tmp_path / "st"
    _gate(tmp_path, "sleep 2\necho RESULT-OF-$(cat key.txt)\nexit 3\n")
    (tmp_path / "key.txt").write_text("WO-01")
    _turn(st, "gate-verifier", "S1/WO-01/A1/VERIFY")
    env = {"DF_JOB_POLL_S": "0.5"}
    assert run("gate-verifier", "g", "--", "verification/gate.sh", "run", env=env, state=st, cwd=tmp_path).returncode == 75
    time.sleep(3)                                          # job finishes, never delivered (turn was cut)
    (tmp_path / "key.txt").write_text("WO-02")
    _turn(st, "gate-verifier", "S1/WO-02/A1/VERIFY")
    for _ in range(20):
        r = run("gate-verifier", "g", "--", "verification/gate.sh", "run", env=env, state=st, cwd=tmp_path)
        if r.returncode != 75:
            break
    assert "RESULT-OF-WO-02" in r.stdout and "WO-01" not in r.stdout
    assert r.returncode == 3                               # Neon CRIT-04: real exit code, not 1


def test_neon_crit04_dead_job_process_does_not_lock_forever(tmp_path):
    st = tmp_path / "st"
    _gate(tmp_path, "sleep 30\n")
    _turn(st, "gate-verifier", "K")
    env = {"DF_JOB_POLL_S": "0.5"}
    assert run("gate-verifier", "g", "--", "verification/gate.sh", "run", env=env, state=st, cwd=tmp_path).returncode == 75
    jobs = [d for d in os.listdir(st / "jobs") if not d.endswith(".json")]
    meta = json.load(open(st / "jobs" / jobs[0] / "meta.json"))
    os.killpg(meta["pgid"], 9)                             # the runner dies (OOM, WSL restart)
    time.sleep(0.5)
    r = run("gate-verifier", "g", "--", "verification/gate.sh", "run", env=env, state=st, cwd=tmp_path)
    assert r.returncode == 137 and "job process lost" in r.stdout


def test_neon_high01_deferred_when_turn_budget_runs_out_and_done_wins(tmp_path):
    st = tmp_path / "st"
    _gate(tmp_path, "sleep 3\necho DONE\n")
    _turn(st, "gate-verifier", "K", began=time.time() - 1000)
    env = {"DF_JOB_POLL_S": "5", "DF_TURN_BUDGET_S": "1000"}
    r = run("gate-verifier", "g", "--", "verification/gate.sh", "run", env=env, state=st, cwd=tmp_path)
    assert r.stdout.startswith("OUTCOME: NO_REPLY") and "DEFERRED" in r.stdout
    assert os.path.exists(st / "defer" / "gate-verifier.json")
    time.sleep(3.5)                                        # re-delivered after the job ended: done beats budget
    r = run("gate-verifier", "g", "--", "verification/gate.sh", "run", env=env, state=st, cwd=tmp_path)
    assert r.returncode == 0 and "DONE" in r.stdout


def test_no_progress_banner_after_20_calls(repo):
    st = os.environ["DF_STATE"]
    for i in range(21):
        r = run("core-builder", "n", "--", "true", cwd=repo, state=st)
    assert "NO-PROGRESS: 20 calls" in r.stdout
    w(repo, "stage-1/new.go", "package main\n")
    r = run("core-builder", "n", "--", "true", cwd=repo, state=st)
    assert "NO-PROGRESS" not in r.stdout


def test_background_groups_are_recorded_and_reaped(tmp_path, monkeypatch):
    st = tmp_path / "st"
    monkeypatch.setenv("DF_STATE", str(st))
    r = run("core-builder", "bg", "-c", "sleep 300 >/tmp/bg.log 2>&1 </dev/null &", state=st, cwd=tmp_path)
    assert r.returncode == 0
    d = json.load(open(st / "turn" / "core-builder-pgids.json"))
    assert d["pgids"] and procs.group_alive(d["pgids"][0])
    procs.reap("core-builder")
    time.sleep(0.3)
    assert not procs.group_alive(d["pgids"][0])
