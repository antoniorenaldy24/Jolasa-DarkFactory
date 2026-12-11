#!/usr/bin/env python3
"""V1.3.4 ADR-009: switch the repo's active multi-model profile atomically.

Updates:
  1. host/opencode/ACTIVE
  2. host/opencode/opencode-<seat>.json (copied verbatim from host/opencode/profiles/<name>/)
  3. mandates/<seat>.md lines 1-3 (Harness / Model / Effort)
  4. FREEZE.md SHA-256 hashes for the four mandates (keeping 24/24 entries intact)
"""
import argparse
import hashlib
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import profile_lib as pl  # noqa: E402


def _sha256_file(path: str) -> str:
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def switch_profile(repo: str, name: str, *, check_only: bool = False) -> list[str]:
    host_root = os.path.join(repo, "host")
    errs = pl.validate_profile(host_root, name)
    if errs:
        return errs

    pdir = pl.profile_dir(host_root, name)
    prof = pl.load_profile(host_root, name)
    freeze_path = os.path.join(repo, "FREEZE.md")
    try:
        ftext = open(freeze_path, encoding="utf-8").read()
    except OSError as exc:
        return [f"FREEZE.md: {exc}"]
    for seat in pl.SEATS:
        rel = f"mandates/{seat}.md"
        if not re.search(rf"^[0-9a-f]{{64}}  {re.escape(rel)}$", ftext, re.M):
            return [f"FREEZE.md missing entry for {rel}"]
    drifts: list[str] = []

    active_path = os.path.join(host_root, "opencode", "ACTIVE")
    if check_only:
        cur = open(active_path, encoding="utf-8").read().strip() if os.path.isfile(active_path) else ""
        if cur != name:
            drifts.append(f"ACTIVE is {cur!r}, expected {name!r}")
    else:
        with open(active_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(name + "\n")

    for seat in pl.SEATS:
        src = os.path.join(pdir, f"opencode-{seat}.json")
        dst = os.path.join(host_root, "opencode", f"opencode-{seat}.json")
        if check_only:
            if not os.path.isfile(dst) or open(src, "rb").read() != open(dst, "rb").read():
                drifts.append(f"host/opencode/opencode-{seat}.json differs from profile {name}")
        else:
            shutil.copyfile(src, dst)

        mpath = os.path.join(repo, "mandates", f"{seat}.md")
        raw = open(mpath, encoding="utf-8").read()
        lines = raw.splitlines()
        want_hdr = pl.expected_mandate_header(prof["seats"][seat])
        if lines[:3] != want_hdr:
            if check_only:
                drifts.append(f"mandates/{seat}.md header {lines[:3]} != {want_hdr}")
            else:
                new_text = "\n".join(want_hdr + lines[3:]) + ("\n" if raw.endswith("\n") else "")
                with open(mpath, "w", encoding="utf-8", newline="\n") as f:
                    f.write(new_text)

    updated = ftext
    for seat in pl.SEATS:
        rel = f"mandates/{seat}.md"
        digest = _sha256_file(os.path.join(repo, rel))
        pat = re.compile(rf"^[0-9a-f]{{64}}  {re.escape(rel)}$", re.M)
        if not pat.search(updated):
            return [f"FREEZE.md missing entry for {rel}"]
        updated = pat.sub(f"{digest}  {rel}", updated, count=1)

    if check_only:
        if updated != ftext:
            drifts.append("FREEZE.md mandate hashes out of sync")
        return drifts

    with open(freeze_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(updated)
    return []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Switch JOLASA active multi-model profile")
    ap.add_argument("profile", help="Profile directory name under host/opencode/profiles/")
    ap.add_argument("--repo", default=os.path.dirname(HERE))
    ap.add_argument("--check", action="store_true", help="Verify repo matches profile without writing")
    args = ap.parse_args(argv)
    errs = switch_profile(os.path.abspath(args.repo), args.profile, check_only=args.check)
    if errs:
        for e in errs:
            print(f"PROFILE_ERROR: {e}", file=sys.stderr)
        return 1
    print(f"PROFILE_{'OK' if args.check else 'SWITCHED'}: {args.profile}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
