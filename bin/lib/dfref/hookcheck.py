"""Reference .githooks/pre-commit and commit-msg logic (contract §8, V1.2).
Runs inside the hook process, so GIT_INDEX_FILE (bin/turn's private index) is inherited."""
import hashlib, json, os, re, subprocess
from dfturn import materials, releasesummary, safeio, secretscan        # bin/lib/dfturn: ref/lib has no dfturn to shadow it
from . import seatctx
from .paths import SEATS, INFRA_PREFIXES, CRED_RX, BUILD_RX, MAX_BYTES, SUBJECT_RX, state_dir

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
STATE_RX = re.compile(r"^plan/stage-(\d+)/state\.json$")
MATERIALS_PATH_RX = re.compile(r"^plan/stage-(\d+)/materials/(.+)$")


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


def credential_hits():
    """V1.3.4 T3: [(path, pattern)] for the regular files this commit adds or changes, scanned
    like the organizers' credential check. All blobs are read with one `git cat-file --batch`."""
    base = "HEAD" if _head() else EMPTY_TREE
    raw = subprocess.run(["git", "diff", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev", base],
                         capture_output=True).stdout
    toks, want = raw.split(b"\0"), []
    for meta, path in zip(toks[0::2], toks[1::2]):
        fields = meta[1:].split() if meta.startswith(b":") else []
        if len(fields) < 5:
            continue
        rel = path.decode("utf-8", "surrogateescape")
        if fields[4][:1] in (b"A", b"M", b"T") and fields[1] in (b"100644", b"100755") and secretscan.scannable(rel):
            want.append((fields[3].decode(), rel))
    if not want:
        return []
    out = subprocess.run(["git", "cat-file", "--batch"], input=("\n".join(s for s, _ in want) + "\n").encode(),
                         capture_output=True).stdout
    hits, pos = [], 0
    for _, rel in want:
        nl = out.index(b"\n", pos)
        head, pos = out[pos:nl].split(), nl + 1
        if len(head) != 3:                      # "<sha> missing"
            continue
        size = int(head[2])
        hits += [(rel, name) for name in secretscan.scan_path(rel, out[pos:pos + size])]
        pos += size + 1
    return hits


def _frontmatter(text):
    """Scalar YAML frontmatter -> {key: str} with CRLF normalised and outer quotes stripped.
    Returns None when the file has no frontmatter block (V1.2.1)."""
    text = text.replace("\r\n", "\n")
    if not text.startswith("---\n") or "\n---" not in text[3:]:
        return None
    fm = {}
    for line in text[4:].split("\n---", 1)[0].splitlines():
        if ":" in line and not line.startswith((" ", "\t")):
            k, v = line.split(":", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            fm[k.strip()] = v
    return fm


def _norm(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


RECEIPT_KEYS = ("stage", "work_order", "attempt", "commit_sha", "verdict", "route", "reason", "tests_sha256")
RECEIPT_COPY_RX = re.compile(r"^review/stage-(\d+)/receipts/(.+)\.json$")
ARCHIVE_RX = re.compile(r"^review/stage-(\d+)/(WO-[^/]+|TESTS[^/]*)-a(\d)(?:-td(\d+))?\.md$")
UI_PREVIEW_NAME_RX = re.compile(r"^ui-preview(?:-[1-3])?(?:-mobile)?\.(?:jpg|jpeg|png)$")
UI_STATE_NAME_RX = re.compile(r"^ui-state-[1-6](?:-mobile)?\.jpg$")


def _ls(rev, path):
    return _git("ls-tree", "--name-only", rev, path).splitlines() if _head() else []


def _check_verdict_doc(label, text, errs):
    fm = _frontmatter(text)
    if not fm:
        errs.append(f"{label}: missing gate frontmatter")
        return
    m_arch = ARCHIVE_RX.match(label)
    td_suf = f"-td{m_arch.group(4)}" if (m_arch and m_arch.group(4)) else ""
    rp = os.path.join(
        state_dir(), "receipts",
        f"{fm.get('stage')}-{fm.get('work_order')}-a{fm.get('attempt')}{td_suf}.json",
    )
    try:
        rc = json.load(open(rp, encoding="utf-8"))
    except (OSError, ValueError):
        errs.append(f"{label}: no master receipt {rp}")
        return
    for k in RECEIPT_KEYS:
        if _norm(rc.get(k)) != fm.get(k):
            errs.append(f"{label}: {k} differs from the gate receipt")


def check_pre_commit():
    author = _author()
    in_seat = seatctx.seat_context() is not None
    if in_seat:
        turn = (
            seatctx.trusted_env("DF_TURN") == "1"
            or (os.environ.get("DF_TURN") == "1" and seatctx.has_trusted_tool_ancestor(("bin/turn", "bin/stage-init")))
        )
    else:
        turn = os.environ.get("DF_TURN") == "1"
    errs = []
    changes = staged()
    mat_changes = [(st_ch, fp, MATERIALS_PATH_RX.match(fp)) for st_ch, fp in changes if MATERIALS_PATH_RX.match(fp)]
    if author == "operator" and not turn:
        return errs
    hs = head_stages()
    last = max(hs) if hs else 0
    last_status = hs.get(last)
    n = last if last_status == "OPEN" else None
    opening = emergency_close = final_report = False
    if n is None and author == "lead-architect" and turn:
        p = f"plan/stage-{last + 1}/state.json"
        if ("A", p) in changes and (last == 0 or last_status in ("DONE", "BLOCKED")):
            st = json.loads(_git("show", f":{p}"))
            if st.get("status") == "OPEN":
                n, opening = last + 1, True
            elif st.get("status") == "BLOCKED" and st.get("current") == "BLOCKED" and (not in_seat) and seatctx.trusted_env("DF_HOOK") == "1":
                n, emergency_close = last + 1, True       # bin/turn emergency on a failed DISPATCH (§5.5)
        elif (
            last >= 1
            and last_status in ("DONE", "BLOCKED")
            and changes
            and all(st_ch in ("A", "M") and fp == "plan/final-report.md" for st_ch, fp in changes)
        ):
            n, final_report = last, True                  # V1.3.6 B2 T6 (A2-6.7): FINAL_REPORT commit
    if mat_changes:
        if not (author == "lead-architect" and turn and opening and n is not None):
            errs.append("plan/stage-*/materials/ is immutable (only added in lead stage opening commit)")
        else:
            meta = materials.read_meta(state_dir())
            st_mat = materials.stage_meta(meta, n)
            exp_files = st_mat.get("files") if isinstance(st_mat, dict) and isinstance(st_mat.get("files"), dict) else None
            if not exp_files:
                errs.append(f"plan/stage-{n}/materials/: missing verified materials meta for stage {n}")
            else:
                staged_shas = {}
                mat_bad = False
                for st_ch, fp, m_mat in mat_changes:
                    if st_ch != "A" or int(m_mat.group(1)) != n or "/" in m_mat.group(2):
                        errs.append(f"{fp}: materials may only be added flat for opening stage {n}")
                        mat_bad = True
                        continue
                    nm = m_mat.group(2)
                    blob = subprocess.run(["git", "show", f":{fp}"], capture_output=True).stdout
                    staged_shas[nm] = hashlib.sha256(blob).hexdigest()
                if not mat_bad:
                    if staged_shas != exp_files or materials.digest(staged_shas) != st_mat.get("sha256"):
                        errs.append(f"plan/stage-{n}/materials/: staged files do not match verified materials meta")
    if author == "operator":
        return errs
    if author == "factory-bot":
        if last_status not in ("DONE", "BLOCKED"):
            return ["factory-bot: stage-init only after the previous stage is closed"]
        n = last + 1
        if any(s != "A" or not p.startswith(f"stage-{n}/") for s, p in changes):
            errs.append("factory-bot may only add stage-%d/ files" % n)
        tree = _git("write-tree", f"--prefix=stage-{n}/").strip()
        prev = subprocess.run(["git", "rev-parse", "--verify", "-q", f"HEAD:stage-{last}"], capture_output=True, text=True)
        if prev.returncode != 0:
            errs.append(f"factory-bot: stage-{last}/ was never committed; stage-{n}/ starts empty")
        elif tree != prev.stdout.strip():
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
        "lead-architect": (
            ["plan/final-report.md"]
            if final_report
            else (
                [f"plan/stage-{n}/ledger.md", f"plan/stage-{n}/wo.md"]
                + ([f"plan/stage-{n}/state.json", f"plan/stage-{n}/dispatch.md",
                    f"plan/stage-{n}/report.md", "plan/frozen"] if turn else [])
                + ([f"plan/stage-{n}/materials/"] if (turn and opening) else [])
            )
        ),      # V1.3.4: no gate.env; V1.3.6 T6: FINAL_REPORT
        "core-builder": [f"stage-{n}/"],
        "gate-verifier": [f"verification/stage-{n}/", "review/VERDICT.md"] + ([f"review/stage-{n}/"] if turn else []),
        "craft-reviewer": [f"review/stage-{n}/craft-review.md"] + ([f"review/stage-{n}/release-check.json"] if turn else []),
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
    for p, name in credential_hits():           # seat commits only: operator and factory-bot returned above
        errs.append(secretscan.refusal(p, name))
    if any(p == "plan/frozen" and st == "D" for st, p in changes):
        errs.append("plan/frozen cannot be deleted")
    if ("M", "plan/frozen") in changes:
        old, new = _git("show", "HEAD:plan/frozen"), _git("show", ":plan/frozen")
        if not new.startswith(old):
            errs.append("plan/frozen is append-only")
    if author == "craft-reviewer":
        for st, p in changes:
            if st == "D" and p.startswith("review/"):
                errs.append(f"{p}: review history is never deleted")
            elif st != "D" and p == f"review/stage-{n}/release-check.json":
                master = os.path.join(state_dir(), "receipts", f"{n}-release-check.json")
                staged_bytes = subprocess.run(["git", "show", f":{p}"], capture_output=True).stdout
                try:
                    same = open(master, "rb").read() == staged_bytes
                except OSError:
                    same = False
                if not same:
                    errs.append(f"{p}: not byte-identical to master release-check receipt {master}")
            elif st != "D" and p == f"review/stage-{n}/craft-review.md":
                sidecar = os.path.join(state_dir(), "receipts", f"{n}-release-failures.json")
                raw_sc = safeio.read_regular(sidecar, limit=256 * 1024)
                if raw_sc is not None:
                    try:
                        sc_doc = json.loads(raw_sc.decode("utf-8", errors="replace"))
                    except ValueError:
                        sc_doc = None
                    sc_lines = sc_doc.get("lines") if isinstance(sc_doc, dict) else None
                    forbidden = releasesummary.forbidden_substrings(sc_lines if isinstance(sc_lines, list) else [])
                    if forbidden:
                        craft_text = _git("show", f":{p}")
                        hits = [tok for tok in forbidden if tok in craft_text]
                        if hits:
                            errs.append(
                                f"{p}: contains {len(hits)} forbidden test reference(s) from release-check summary "
                                "(anchor POLISH items to REQ ids or specification sections instead)"
                            )
    if author == "gate-verifier":
        for st, p in changes:
            if st == "D" and p.startswith("review/"):
                errs.append(f"{p}: review history is never deleted")
            if st == "D":
                continue
            if p == "review/VERDICT.md":
                text = _git("show", ":review/VERDICT.md")
                if not turn:
                    old = _git("show", "HEAD:review/VERDICT.md") if "review/VERDICT.md" in _ls("HEAD", "review/") else ""
                    if _frontmatter(text) != _frontmatter(old):
                        errs.append("review/VERDICT.md frontmatter is gate-written")
                else:
                    _check_verdict_doc(p, text, errs)
            elif ARCHIVE_RX.match(p):
                _check_verdict_doc(p, _git("show", f":{p}"), errs)
            elif p.startswith(f"review/stage-{n}/ui-preview"):
                bname = p.rsplit("/", 1)[-1]
                if not UI_PREVIEW_NAME_RX.fullmatch(bname):
                    errs.append(f"{p}: invalid ui-preview filename (allowed indices: 0 or 1..3)")
            elif p == f"review/stage-{n}/ui-states.json":
                pass
            elif p.startswith(f"review/stage-{n}/ui-state"):
                bname = p.rsplit("/", 1)[-1]
                if not UI_STATE_NAME_RX.fullmatch(bname):
                    errs.append(f"{p}: invalid ui-state filename (allowed slots: 1..6)")
            else:
                m = RECEIPT_COPY_RX.match(p)
                if m:
                    master = os.path.join(state_dir(), "receipts", f"{m.group(1)}-{m.group(2)}.json")
                    staged_bytes = subprocess.run(["git", "show", f":{p}"], capture_output=True).stdout
                    try:
                        same = open(master, "rb").read() == staged_bytes
                    except OSError:
                        same = False
                    if not same:
                        errs.append(f"{p}: not byte-identical to the master receipt")
    if opening and not any(p == f"plan/stage-{n}/ledger.md" for _, p in changes):
        errs.append("opening commit must add the ledger")
    if emergency_close and any(p not in (f"plan/stage-{n}/state.json", f"plan/stage-{n}/dispatch.md",
                                         f"plan/stage-{n}/report.md") for _, p in changes):
        errs.append("an emergency DISPATCH close may only write state.json, dispatch.md and report.md")
    return errs


def check_commit_msg(path):
    if _author() == "operator":
        first = open(path).readline().rstrip("\n")
        return [] if first.startswith("OPERATOR: ") else ["operator commits start with 'OPERATOR: '"]
    first = open(path).readline().rstrip("\n")
    return [] if SUBJECT_RX.match(first) else [f"bad event subject: {first!r}"]
