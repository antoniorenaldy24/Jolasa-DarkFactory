"""Re-run the V1.2.1 re-audit claims against a V1.2.1 tree (default: history/v1.2.1).
usage: python3 repro/v1.2.1/probe_v121.py <tree with ref/>"""
import json, os, subprocess, sys, tempfile
T = os.path.abspath(sys.argv[1])
sys.path.insert(0, os.path.join(T, "ref", "lib"))
os.environ["DF_STATE"] = tempfile.mkdtemp()
from dfref import outbox, guards, procs, gitops
out = []
def rec(k, v): out.append(f"{k}: {v}")

# CRIT-01 / M1: reinject counter reset by set_slot on every wake
seq = []
for wake in range(4):
    outbox.set_slot("core-builder", "S1/WO-01/A1/BUILD", "WORK_PENDING")
    seq.append(outbox.hook_decision("core-builder", "S1/WO-01/A1/BUILD", False, False, 2))
rec("CRIT-01/M1 four wakes (cap 2)", seq)
# M2: hallucinated band_no_reply on WORK_PENDING
outbox.set_slot("gate-verifier", "K", "WORK_PENDING")
rec("M2 no_reply during WORK_PENDING", outbox.hook_decision("gate-verifier", "K", False, True, 2))
# CRIT-01b: stale defer file hijacks a later SEND slot
os.makedirs(os.path.join(os.environ["DF_STATE"], "defer"), exist_ok=True)
open(os.path.join(os.environ["DF_STATE"], "defer", "lead-architect.json"), "w").write('{"jid":"x"}')
outbox.set_slot("lead-architect", "K2", "SEND", "@b", "m", "c1")
rec("CRIT-01b stale defer vs SEND slot", outbox.hook_decision("lead-architect", "K2", False, False, 3))
# M4: Playwright expect / pytest.raises
ui = ("import pytest\nfrom playwright.sync_api import expect\n@pytest.mark.req('REQ-07')\n"
      "def test_home(page, base_url):\n    page.goto(base_url)\n    expect(page.get_by_text('Hello')).to_be_visible()\n")
rec("M4 Playwright expect refused", guards.strengthen_only({}, {"test_ui.py": ui}))
# M3: vendor-fetch writing vendor/ changes the job fingerprint
r = tempfile.mkdtemp(); subprocess.run(["git", "init", "-q", r])
os.makedirs(os.path.join(r, "stage-1/vendor")); open(os.path.join(r, "stage-1/go.mod"), "w").write("m\n")
a = procs.fingerprint("core-builder", r)
open(os.path.join(r, "stage-1/vendor/pkg.whl"), "w").write("x")
rec("M3 fingerprint changes while vendor-fetch writes vendor/", a != procs.fingerprint("core-builder", r))
# bin/run source checks (CRIT-01 defer cap, M5 banner order)
src = open(os.path.join(T, "ref", "bin", "run")).read()
rec("M5 defers cap read in bin/run", '"defers"' in src or "defers" in src.split("def job")[1])
rec("M5 banner printed before job()", 'print(banner, end="")\n            job(' in src)
# HIGH-01 / MED-01: run the real bin/run as the builder
repo = tempfile.mkdtemp(); env0 = dict(os.environ, GIT_AUTHOR_NAME="o", GIT_AUTHOR_EMAIL="o@x", GIT_COMMITTER_NAME="o", GIT_COMMITTER_EMAIL="o@x")
subprocess.run(["git", "init", "-q", repo])
os.makedirs(os.path.join(repo, "verification/stage-1")); os.makedirs(os.path.join(repo, "stage-1"))
open(os.path.join(repo, "verification/stage-1/test_s.py"), "w").write("SECRET_ORACLE_991\n")
open(os.path.join(repo, "stage-1/main.go"), "w").write("package main\n")
subprocess.run(["git", "-C", repo, "add", "-A"], env=env0); subprocess.run(["git", "-C", repo, "commit", "-qm", "s"], env=env0)
def brun(*a):
    e = dict(os.environ, DF_SEAT="core-builder", DF_REPO=repo)
    return subprocess.run([sys.executable, os.path.join(T, "ref", "bin", "run"), *a], capture_output=True, text=True, env=e, cwd=repo)
for label, args in [("newline -c", ("-c", "true\ngit log -p -n 2")), ("env-assign -c", ("-c", "PAGER=cat git log -p -n 2")),
                    ("subshell -c", ("-c", "(git log -p -n 2)")), ("env wrapper --", ("--", "env", "git", "log", "-p", "-n", "2")),
                    ("newline git tag", ("-c", "true\ngit tag bypassed")), ("curl newline", ("-c", "curl -s https://example.invalid\necho localhost"))]:
    p = brun("x", *args)
    rec(f"HIGH-01 {label}", f"rc={p.returncode} leaked={'SECRET_ORACLE_991' in p.stdout}")
rec("HIGH-01 tag created", subprocess.run(["git", "-C", repo, "tag"], capture_output=True, text=True).stdout.strip() or "-")
p = brun("b", "--", "git", "blame", "stage-1/main.go")
rec("MED-01 git blame rc", p.returncode)
print("\n".join(out))
