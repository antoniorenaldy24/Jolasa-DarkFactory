"""Reference .githooks/pre-commit and commit-msg logic (contract §8, V1.2).
Runs inside the hook process, so GIT_INDEX_FILE (bin/turn's private index) is inherited."""
import json, os, re, subprocess
from .paths import SEATS, INFRA_PREFIXES, CRED_RX, BUILD_RX, MAX_BYTES, SUBJECT_RX, state_dir

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
STATE_RX = re.compile(r"^plan/stage-(\d+)/state\.json$")


def _git(*a, check=True):
    p = subprocess.run(["git", *a], capture_output=True, text=True)
    if check and p.returncode:
        raise RuntimeError(p.stderr)
    return p.stdout


def _author():
    ident = _git("var", "GIT_AUTHOR_IDENT")
    return ident.split(" <", 1)[0].strip()


def _head():
    return subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], capture_output=True, text=True).returncode == 0


def head_stages():
    """{n: status} from HEAD:plan/stage-*/state.json"""
    if not _head():
        return {}
    out = {}
    for p in _git("ls-tree", "-r", "--name-only", "HEAD", "plan/").split():
        m = STATE_RX.match(p)
        if m:
            out[int(m.group(1))] = json.loads(_git("show", f"HEAD:{p}"))["status"]
    return out


def staged():
    base = "HEAD" if _head() else EMPTY_TREE
    rows = _git("diff", "--cached", "--name-status", "--no-renames", base).splitlines()
    return [(r.split("\t", 1)[0], r.split("\t", 1)[1]) for r in rows if r]


def _frontmatter(text):
    if not text.startswith("---\n"):
        return {}
    fm = {}
    for line in text[4:].split("\n---", 1)[0].splitlines():
        if ":" in line and not line.startswith(" "):
            k, v = line.split(":", 1)
            fm[k.strip()] = v.strip()
    return fm


def check_pre_commit():
    author, turn = _author(), os.environ.get("DF_TURN") == "1"
    errs = []
    changes = staged()
    if author == "operator":
        return errs
    hs = head_stages()
    last = max(hs) if hs else 0
    last_status = hs.get(last)
    n = last if last_status == "OPEN" else None
    opening = False
    if n is None and author == "lead-architect" and turn:
        p = f"plan/stage-{last + 1}/state.json"
        if ("A", p) in changes:
            st = json.loads(_git("show", f":{p}"))
            if st.get("status") == "OPEN" and (last == 0 or last_status in ("DONE", "BLOCKED")):
                n, opening = last + 1, True
    if author == "factory-bot":
        if last_status not in ("DONE", "BLOCKED"):
            return ["factory-bot: stage-init only after the previous stage is closed"]
        n = last + 1
        if any(s != "A" or not p.startswith(f"stage-{n}/") for s, p in changes):
            errs.append("factory-bot may only add stage-%d/ files" % n)
        tree = _git("write-tree", f"--prefix=stage-{n}/").strip()
        if tree != _git("rev-parse", f"HEAD:stage-{last}").strip():
            errs.append("factory-bot: stage-%d/ is not an exact copy of stage-%d/" % (n, last))
        return errs
    if author not in SEATS:
        return [f"unknown author {author!r}"]
    if n is None:
        return [f"{author}: no OPEN stage in HEAD and this commit does not open stage {last + 1}"]
    frozen = []
    if _head() and "plan/frozen" in _git("ls-tree", "--name-only", "HEAD", "plan/"):
        frozen = [l.strip() for l in _git("show", "HEAD:plan/frozen").splitlines() if l.strip()]
    own = {
        "lead-architect": [f"plan/stage-{n}/ledger.md", f"plan/stage-{n}/wo.md"]
        + ([f"plan/stage-{n}/state.json", f"plan/stage-{n}/dispatch.md", f"plan/stage-{n}/gate.env",
            f"plan/stage-{n}/report.md", "plan/frozen"] if turn else []),
        "core-builder": [f"stage-{n}/"],
        "gate-verifier": [f"verification/stage-{n}/", "review/VERDICT.md"] + ([f"review/stage-{n}/"] if turn else []),
    }[author]
    for st, p in changes:
        if any(p.startswith(f) for f in frozen):
            errs.append(f"{p}: stage is frozen")
        if p.startswith(INFRA_PREFIXES):
            errs.append(f"{p}: infra path (operator only)")
        if CRED_RX.search(p):
            errs.append(f"{p}: credentials are never committed")
        if BUILD_RX.search(p) and "/vendor/" not in p:
            errs.append(f"{p}: build output")
        if not any(p == o or (o.endswith("/") and p.startswith(o)) for o in own):
            errs.append(f"{p}: not writable by {author}" + ("" if turn else " (only bin/turn may write state)"))
        if st != "D":
            size = int(_git("cat-file", "-s", f":{p}").strip())
            if size > MAX_BYTES and f"stage-{n}/vendor/" not in p:
                errs.append(f"{p}: larger than 2 MB outside vendor/")
        if st != "D" and p.endswith("state.json") and p.startswith(("plan/stage-", "review/stage-")):
            try:
                doc = json.loads(_git("show", f":{p}"))
                kind = "df.plan/" if p.startswith("plan/") else "df.review/"
                if not str(doc.get("schema", "")).startswith(kind) or doc.get("stage") != n:
                    errs.append(f"{p}: schema/stage mismatch")
            except ValueError:
                errs.append(f"{p}: invalid JSON")
    if ("M", "plan/frozen") in changes:
        old, new = _git("show", "HEAD:plan/frozen"), _git("show", ":plan/frozen")
        if not new.startswith(old):
            errs.append("plan/frozen is append-only")
    if author == "gate-verifier" and any(p == "review/VERDICT.md" and s != "D" for s, p in changes):
        new_fm = _frontmatter(_git("show", ":review/VERDICT.md"))
        old_fm = _frontmatter(_git("show", "HEAD:review/VERDICT.md")) if _head() and \
            "VERDICT.md" in _git("ls-tree", "--name-only", "HEAD", "review/") else {}
        if new_fm != old_fm:
            if not turn:
                errs.append("review/VERDICT.md frontmatter is gate-written")
            else:
                rp = os.path.join(state_dir(), "receipts",
                                  f"{new_fm.get('stage')}-{new_fm.get('work_order')}-a{new_fm.get('attempt')}.json")
                try:
                    rc = json.load(open(rp))
                except OSError:
                    errs.append(f"review/VERDICT.md: no master receipt {rp}")
                else:
                    for k in ("stage", "work_order", "attempt", "commit_sha", "verdict", "route", "reason", "tests_sha256"):
                        if str(rc.get(k)) != new_fm.get(k):
                            errs.append(f"review/VERDICT.md: {k} differs from the gate receipt")
    if opening and not any(p == f"plan/stage-{n}/ledger.md" for _, p in changes):
        errs.append("opening commit must add the ledger")
    return errs


def check_commit_msg(path):
    if _author() == "operator":
        first = open(path).readline().rstrip("\n")
        return [] if first.startswith("OPERATOR: ") else ["operator commits start with 'OPERATOR: '"]
    first = open(path).readline().rstrip("\n")
    return [] if SUBJECT_RX.match(first) else [f"bad event subject: {first!r}"]
