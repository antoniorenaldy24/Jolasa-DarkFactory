"""V1.3.6 B3 T9 (K9.1): Shared static AST preflight checker for verifier test suites.

Imported by both `bin/test-preflight` and `tools/ab_verifier.py` so offline A/B scoring
and live gate preflight share one exact AST oracle. Python 3.10.12 compatible.
"""
from __future__ import annotations

import ast
from typing import Iterable

from dfturn import engine


def ast_preflight(
    files: dict[str, str],
    stage: int,
    *,
    interface: str = "http",
    changed_reqs: Iterable[str] | None = None,
    baseline_reqs: Iterable[str] | None = None,
) -> list[str]:
    """Run all static AST checks (arity, undefined names, wait_for_function, Playwright void
    asserts, empty global HTTP len==0, CHANGED+BASELINE mix, and stage-1 previous_base_url)."""
    ch_set = set(changed_reqs) if changed_reqs else None
    bl_set = set(baseline_reqs) if baseline_reqs else None
    errs = list(
        engine._check_verifier_test_ast(
            files,
            interface=interface,
            changed_reqs=ch_set,
            baseline_reqs=bl_set,
        )
    )
    if int(stage) == 1:
        for rel, src in sorted(files.items()):
            try:
                tree = ast.parse(src, filename=rel)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
                    args = [a.arg for a in node.args.args + node.args.kwonlyargs]
                    if "previous_base_url" in args:
                        errs.append(
                            f"{rel}:{node.lineno}: previous_base_url is only available from stage 2"
                        )
    return errs
