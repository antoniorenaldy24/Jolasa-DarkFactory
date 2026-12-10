#!/usr/bin/env python3
"""V1.3.4: check a submission repository the way the organizers will, before submitting.

usage: tools/submission_check.py REPO --check PKG TRACK [--check PKG TRACK ...] [--json]

For every --check, runs the organizers' own `python -m harness check REPO --track TRACK` from the
kickoff package PKG (bytecode off, so the package directory stays unchanged). Then runs two
stricter offline scans over REPO:
  * credentials: bin/lib/dfturn/secretscan.py, the strictest of the published variants;
  * mandate vocabulary: tools/mandate_vocab.py against every track vocabulary of every PKG.
Problem text is passed through the redactor before it is printed; the scans name the file and
the pattern, never the matched value.

exit: 0 when every official check and both scans are clean, 1 otherwise, 2 on usage errors.
"""
import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))
from dfturn import secretscan  # noqa: E402


def _load_mandate_vocab():
    spec = importlib.util.spec_from_file_location("df_mandate_vocab", os.path.join(HERE, "mandate_vocab.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def official_check(repo, pkg, track, timeout=900):
    """{'problems': [...], 'warnings': [...], 'count': int, 'rc': int} from the package's own check."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run([sys.executable, "-B", "-m", "harness", "check", os.path.abspath(repo), "--track", track],
                       cwd=pkg, env=env, capture_output=True, text=True, timeout=timeout)
    lines = [secretscan.redact(l, config=False) for l in (p.stderr + p.stdout).splitlines() if l.strip()]
    summary = next((l for l in reversed(lines) if re.match(r"^\d+ problem\(s\)$", l) or l.startswith("ok ")), "")
    problems = [l for l in lines if l != summary and not l.startswith("warning:")
                and not l.startswith(("Traceback", "  File ", "    "))]
    if p.returncode not in (0, 1) or not summary:
        return {"problems": problems or lines[-5:], "warnings": [], "count": -1, "rc": p.returncode}
    m = re.match(r"^(\d+) problem\(s\)$", summary)
    return {"problems": problems, "warnings": [l for l in lines if l.startswith("warning:")],
            "count": int(m.group(1)) if m else 0, "rc": p.returncode}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Organizer checks plus strict offline scans for a submission repo.")
    ap.add_argument("repo")
    ap.add_argument("--check", nargs=2, action="append", default=[], metavar=("PKG", "TRACK"),
                    help="kickoff package root and track name; repeatable")
    ap.add_argument("--json", action="store_true", help="print one JSON document instead of text")
    a = ap.parse_args(argv)
    if not os.path.isdir(a.repo):
        print(f"submission_check: {a.repo} is not a directory", file=sys.stderr)
        return 2
    if not a.check:
        print("submission_check: give at least one --check PKG TRACK", file=sys.stderr)
        return 2
    for pkg, _ in a.check:
        if not os.path.isfile(os.path.join(pkg, "harness", "check.py")):
            print(f"submission_check: {pkg} has no harness/check.py", file=sys.stderr)
            return 2

    results = []
    for pkg, track in a.check:
        res = official_check(a.repo, pkg, track)
        res.update(package=os.path.basename(os.path.normpath(pkg)), track=track)
        results.append(res)

    cred = [{"path": rel, "pattern": name} for rel, name in secretscan.scan_tree(a.repo)]
    mv = _load_mandate_vocab()
    vocabularies = {}
    for pkg in dict.fromkeys(p for p, _ in a.check):
        for track, terms in mv.kickoff_vocabularies(pkg).items():
            vocabularies[f"{os.path.basename(os.path.normpath(pkg))}:{track}"] = terms
    mandates = os.path.join(a.repo, "mandates")
    vocab = ([{"file": f, "line": n, "kind": k, "term": t, "why": w} for f, n, k, t, w in mv.scan(mandates, vocabularies)]
             if os.path.isdir(mandates) else [])

    official_bad = sum(1 for r in results if r["count"] != 0)
    ok = official_bad == 0 and not cred and not vocab
    if a.json:
        print(json.dumps({"official": results, "strict_credentials": cred, "strict_vocabulary": vocab,
                          "vocabularies": len(vocabularies), "ok": ok}, indent=2, sort_keys=True))
        return 0 if ok else 1

    for r in results:
        label = "ERROR" if r["count"] < 0 else f"{r['count']} problem(s)"
        print(f"== {r['package']}:{r['track']}  official: {label}")
        for line in r["problems"]:
            print(f"   {line}")
    print(f"== strict credential scan: {len(cred)} finding(s)")
    for c in cred:
        print(f"   {secretscan.refusal(c['path'], c['pattern'])}")
    print(f"== strict mandate vocabulary ({len(vocabularies)} vocabularies): {len(vocab)} finding(s)")
    for v in vocab:
        print(f"   mandates/{v['file']}:{v['line']}: {v['kind']} `{v['term']}` ({v['why']})")
    counts = "/".join("ERR" if r["count"] < 0 else str(r["count"]) for r in results)
    print(f"SUBMISSION_CHECK: official {counts}; strict {len(cred) + len(vocab)} -> {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
