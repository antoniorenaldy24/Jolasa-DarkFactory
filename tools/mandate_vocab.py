#!/usr/bin/env python3
"""V1.3.4: the organizers' gate-4 mandate scan, run offline before a submission.

SHAPES and terms_in() below are copied verbatim from harness/vocabulary.py of the
sf-buildathon-2026 kickoff package (sha256 3bf4d54d09150decba143181e71439bd430a4ddbb17d8b2329ed1cfefc81b336
over the LF-normalised file, as listed in its kickoff-manifest.json). The tlv-buildathon-2026
and dark-factory-wearedevs packages carry the same SHAPES. Each mandate line is tokenised
exactly as `harness check` does it, and a term is reported when:

* it has the endpoint shape, whatever the track: track vocabularies are mostly endpoints,
  and a mandate that names none cannot collide on that shape (`stage-<n>/ledger.md`
  yields `/ledger`; `stage-N/ledger.md` yields none);
* it is in a track vocabulary of a kickoff package given with --kickoff, read from
  challenges/<track>/vocabulary.json or from the inline TRACK_VOCABULARY of older
  packages (parsed with ast, never imported).

usage: tools/mandate_vocab.py [--kickoff PKG]... [MANDATES_DIR]
exit:  0 clean, 1 findings, 2 usage or read error
"""
import argparse
import ast
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ---- verbatim from harness/vocabulary.py (see the module docstring) ----
SHAPES = (
    ("endpoint", re.compile(r"(?<![a-z0-9_])/[a-z][a-z0-9_]*(?:[/-][a-z0-9_{}]+)*")),
    ("identifier", re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")),
    ("test id", re.compile(r"\b[a-z][a-z0-9]*(?:-[a-z0-9]+)+\b")),
)


def terms_in(text: str):
    """(kind, term) for every identifier-shaped token in `text`, lowercased."""
    lowered = text.lower()
    for kind, pattern in SHAPES:
        for term in pattern.findall(lowered):
            yield kind, term
# ---- end of the verbatim copy ----


def kickoff_vocabularies(pkg):
    """{track: frozenset of terms} for one kickoff package; tracks without a list are skipped."""
    found = {}
    challenges = os.path.join(pkg, "challenges")
    if os.path.isdir(challenges):
        for track in sorted(os.listdir(challenges)):
            path = os.path.join(challenges, track, "vocabulary.json")
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as f:
                    found[track] = frozenset(json.load(f))
    module = os.path.join(pkg, "harness", "vocabulary.py")
    if os.path.isfile(module):
        with open(module, encoding="utf-8") as f:
            tree = ast.parse(f.read(), module)
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "TRACK_VOCABULARY" for t in node.targets):
                for track, terms in ast.literal_eval(node.value).items():
                    found.setdefault(track, frozenset(terms))
    return found


def mandate_files(folder):
    return sorted(n for n in os.listdir(folder) if n.endswith(".md") and os.path.isfile(os.path.join(folder, n)))


def scan(folder, vocabularies=None):
    """[(file, line number, kind, term, why)] in file and line order."""
    findings = []
    for name in mandate_files(folder):
        with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
        for number, line in enumerate(lines, 1):
            seen = set()
            for kind, term in terms_in(line):
                if (kind, term) in seen:
                    continue
                seen.add((kind, term))
                why = ["endpoint shape"] if kind == "endpoint" else []
                why += [f"{label} vocabulary" for label, terms in sorted((vocabularies or {}).items()) if term in terms]
                if why:
                    findings.append((name, number, kind, term, ", ".join(why)))
    return findings


def main(argv=None):
    ap = argparse.ArgumentParser(description="Offline copy of the organizers' gate-4 mandate scan.")
    ap.add_argument("mandates", nargs="?", default=os.path.join(ROOT, "mandates"))
    ap.add_argument("--kickoff", action="append", default=[], metavar="PKG",
                    help="kickoff package root; every track vocabulary in it is checked")
    a = ap.parse_args(argv)
    if not os.path.isdir(a.mandates):
        print(f"mandate_vocab: {a.mandates} is not a directory", file=sys.stderr)
        return 2
    vocabularies = {}
    for pkg in a.kickoff:
        if not os.path.isdir(pkg):
            print(f"mandate_vocab: kickoff package {pkg} not found", file=sys.stderr)
            return 2
        try:
            per_track = kickoff_vocabularies(pkg)
        except (OSError, ValueError, SyntaxError) as e:
            print(f"mandate_vocab: cannot read the vocabularies of {pkg}: {e}", file=sys.stderr)
            return 2
        label = os.path.basename(os.path.normpath(pkg))
        for track, terms in per_track.items():
            vocabularies[f"{label}:{track}"] = terms
    findings = scan(a.mandates, vocabularies)
    shown = os.path.basename(os.path.normpath(a.mandates))
    for name, number, kind, term, why in findings:
        print(f"{shown}/{name}:{number}: {kind} `{term}` ({why})")
    print(f"mandate_vocab: {len(mandate_files(a.mandates))} mandates, {len(vocabularies)} vocabularies, "
          f"{len(findings)} findings -> {'FAIL' if findings else 'PASS'}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
