#!/usr/bin/env python3
"""V1.3.4 T8: check a SPEC_FILE path exactly as bin/turn will, before posting the dispatch.

usage: tools/spec_file_check.py <path> [--roots DIR[:DIR...]]

Roots come from --roots, else DF_KICKOFF_ROOTS, else `kickoff_roots` in $DF_CONFIG
(default /opt/darkfactory/config.json). Prints the line to post, or why bin/turn would refuse.
exit: 0 readable, 1 refused, 2 usage error.
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))
from dfturn import specfile  # noqa: E402


def roots_from_env_or_config():
    env_v = os.environ.get("DF_KICKOFF_ROOTS")
    if env_v is not None:
        return [r for r in env_v.split(os.pathsep) if r.strip()]
    path = os.environ.get("DF_CONFIG", "/opt/darkfactory/config.json")
    try:
        with open(path, encoding="utf-8") as f:
            roots = json.load(f).get("kickoff_roots") or []
    except (OSError, ValueError):
        return []
    return [r for r in roots if isinstance(r, str)] if isinstance(roots, list) else []


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check a SPEC_FILE path the way bin/turn reads it.")
    ap.add_argument("path")
    ap.add_argument("--roots", help="os.pathsep-separated kickoff roots (overrides env and config)")
    a = ap.parse_args(argv)
    roots = [r for r in a.roots.split(os.pathsep) if r] if a.roots else roots_from_env_or_config()
    try:
        _, info = specfile.load(a.path, roots)
    except specfile.SpecFileError as exc:
        print(f"REFUSED: {exc}")
        return 1
    print(f"OK: {info['bytes']} B, sha256 {info['sha256']}")
    print(f"post to @lead-architect: SPEC_FILE: {a.path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
