"""Re-run the V1.2 re-audit claims against the UNMODIFIED V1.2 ref/ (base/). Prints one line per claim."""
import os, sys, json, subprocess, tempfile, shutil, importlib.util
BASE = sys.argv[1]
sys.path.insert(0, os.path.join(BASE, "ref", "lib"))
from dfref import guards, gitops, hookcheck
def sh(*a, cwd=None, env=None, inp=None):
    return subprocess.run(a, cwd=cwd, env=env, capture_output=True, text=True, input=inp)
out = []
def rec(k, v): out.append(f"{k}: {v}")

# --- guards.strengthen_only bypasses
OLD = {"t.py": "import pytest\n@pytest.mark.req('REQ-01')\ndef test_a(http):\n    assert http.get('/x').json()['v'] == 42\n"}
rec("assert True bypass", guards.strengthen_only(OLD, {"t.py": OLD["t.py"].replace("http.get('/x').json()['v'] == 42", "True")}))
rec("early return bypass", guards.strengthen_only(OLD, {"t.py": OLD["t.py"].replace("    assert", "    return\n    assert")}))
rec("pytestmark skip bypass", guards.strengthen_only(OLD, {"t.py": "import pytest\npytestmark = pytest.mark.skip\n" + OLD["t.py"][14:]}))
rec("bare skip() bypass", guards.strengthen_only(OLD, {"t.py": OLD["t.py"].replace("    assert", "    skip('x')\n    assert")}))
cls = "import pytest\nclass TestA:\n    @pytest.mark.req('REQ-01')\n    def test_ok(self):\n        assert 1 == 1\nclass TestB:\n    @pytest.mark.req('REQ-01')\n    def test_ok(self):\n        assert 2 == 2\n"
rec("class collision keys", sorted(guards.test_inventory({"t.py": cls})))
# --- static_scan
rec("/* in string hides CDN", guards.static_scan({"a.js": 'const g = "/*";\nload("https://cdn.tailwindcss.com");\nconst h = "*/";\n'}))
rec("py inline comment FP", guards.static_scan({"a.py": "x = 1  # see https://docs.python.org/3/\n"}))
rec("escaped backslash FN", guards.static_scan({"a.js": 'const sep = "\\\\", url = "//evil-cdn.example.com/p.js";\n'}))
rec("html <script> // comment FP", guards.static_scan({"i.html": "<script>\n// https://example.com/doc\n</script>\n"}))
rec("go unit test FP", guards.static_scan({"h_test.go": 'const u = "https://example.com"\n'}))
# --- repro literal parity
rec("STR_RX parity", guards.repro_literal_hits({"h.go": 'if in == "ZX-99-unique-input" {}\nif r.Header.Get("Content-Type") != "application/json" {}\n'},
    'repro: "text/plain" instead of "ZX-99-unique-input" header "Content-Type"', "REQ"))
# --- git: gitignore vendor, stage_init twice, restore_dir subtree, frozen delete
st = tempfile.mkdtemp(); os.environ["DF_STATE"] = st
r = tempfile.mkdtemp(); sh("git", "init", "-q", r)
open(os.path.join(r, ".gitignore"), "w").write("node_modules/\n.venv/\ndist/\ntarget/\n.next/\nbuild/\n")
for p in ("stage-1/main.go", "stage-1/vendor/pkg/dist/index.js", "stage-1/vendor/pkg/package.json"):
    os.makedirs(os.path.dirname(os.path.join(r, p)), exist_ok=True); open(os.path.join(r, p), "w").write("x\n")
env = dict(os.environ, GIT_AUTHOR_NAME="o", GIT_AUTHOR_EMAIL="o@x", GIT_COMMITTER_NAME="o", GIT_COMMITTER_EMAIL="o@x")
sh("git", "add", "-A", "--", "stage-1/", ".gitignore", cwd=r, env=env); sh("git", "commit", "-qm", "x", cwd=r, env=env)
files = sh("git", "ls-tree", "-r", "--name-only", "HEAD", cwd=r).stdout.split()
rec("vendor/dist dropped by .gitignore", "stage-1/vendor/pkg/dist/index.js" not in files)
open(os.path.join(r, "plan_state"), "w")
os.makedirs(os.path.join(r, "plan/stage-1"), exist_ok=True)
open(os.path.join(r, "plan/stage-1/state.json"), "w").write(json.dumps({"schema": "df.plan/1.2", "stage": 1, "status": "DONE"}))
sh("git", "add", "plan", cwd=r, env=env); sh("git", "commit", "-qm", "y", cwd=r, env=env)
try:
    gitops.stage_init(r, 2); gitops.stage_init(r, 2); rec("stage_init twice", "ok")
except Exception as e:
    rec("stage_init twice", str(e).splitlines()[0][:90] + " | " + [l for l in str(e).splitlines() if "overlaps" in l][0][:80])
sub = sh("git", "rev-parse", "HEAD:stage-2", cwd=r).stdout.strip()
gitops.restore_dir(r, "stage-2", sub)
rec("restore_dir(subtree) leaves stage-2", os.listdir(os.path.join(r, "stage-2")))
# --- bin/run deny + job id
spec = importlib.util.spec_from_loader("binrun", loader=None)
src = open(os.path.join(BASE, "ref", "bin", "run")).read().replace('if __name__ == "__main__":', "if False:")
for seat in ("core-builder",):
    ns = {"__name__": "x"}; os.environ["DF_SEAT"] = seat; exec(compile(src, "run", "exec"), ns)
    import re
    for cmd in ("git -C . commit -m x", "git -c user.name=v add review/VERDICT.md", "cat verification", f"ls {st}/logs/gate"):
        rec(f"deny[{cmd}]", [w for rx, w in ns["DENY_ALL"] + ns["DENY_SEAT"][seat] if re.search(rx, cmd)])
    rec("rewrite git -C . log -p", ns["rewrite_git_for_builder"](["git", "-C", ".", "log", "-p"]))
    rec("rewrite git log -p -- .", ns["rewrite_git_for_builder"](["git", "log", "-p", "--", "."]))
rec("job id has no KEY/tree", "jid = hashlib.sha256((SEAT" in src)
rec("job rc masked to 1", '0 if m["rc"] == 0 else 1' in src)
rec("NO-PROGRESS/DEFERRED/pgid in bin/run", ["NO-PROGRESS" in src, "DEFERRED" in src, "pgid" in src.lower()])
print("\n".join(out))
