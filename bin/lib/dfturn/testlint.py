"""V1.3.6 B3 T9 (K9.1) + V1.3.7 P4 (K-P4-9): Shared static AST preflight checker for verifier test suites.

Imported by `bin/test-preflight`, `dfturn.engine`, `dfturn.handoff`, and `tools/ab_verifier.py`
so offline scoring, preflight, and live commits share one exact AST oracle. Python 3.10.12 compatible.
"""
from __future__ import annotations

import ast
from typing import Iterable

from dfturn import engine


def _is_pure_literal(node: ast.AST, local_literals: set[str]) -> bool:
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)) and isinstance(node.operand, ast.Constant):
        return True
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_is_pure_literal(e, local_literals) for e in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            (k is not None and _is_pure_literal(k, local_literals))
            and _is_pure_literal(v, local_literals)
            for k, v in zip(node.keys, node.values)
        )
    if isinstance(node, ast.Name) and node.id in local_literals:
        return True
    return False


def _is_record_literal(node: ast.AST) -> bool:
    """True for a non-empty dict literal, or a list/tuple literal containing a non-empty dict literal."""
    if isinstance(node, ast.Dict):
        return len(node.keys) > 0
    if isinstance(node, (ast.List, ast.Tuple)):
        return any(_is_record_literal(e) for e in node.elts)
    return False


def _contains_data_access(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, (ast.Subscript, ast.Attribute)):
            return True
    return False


def _is_projection_expr(node: ast.AST) -> bool:
    """Allow explicit per-field projections: comprehensions, sorted(comp), or manual dict projections."""
    if isinstance(node, (ast.DictComp, ast.ListComp, ast.SetComp, ast.GeneratorExp)):
        return True
    if isinstance(node, ast.Call):
        fn = node.func
        fname = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
        if fname in ("sorted", "list", "tuple", "set") and node.args:
            if _is_projection_expr(node.args[0]):
                return True
    if isinstance(node, ast.Dict) and node.keys:
        if any(_contains_data_access(v) for v in node.values):
            return True
    return False


def _collect_local_literals(fn: ast.AST) -> set[str]:
    lits: set[str] = set()
    assigned: dict[str, list[ast.AST]] = {}
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    assigned.setdefault(t.id, []).append(node.value)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            assigned.setdefault(node.target.id, []).append(node.value)
    changed = True
    while changed:
        changed = False
        for name, vals in assigned.items():
            if name in lits:
                continue
            if vals and all(_is_pure_literal(v, lits) for v in vals):
                lits.add(name)
                changed = True
    return lits


def _req_marks(fn: ast.FunctionDef) -> list[str]:
    reqs: list[str] = []
    for dec in fn.decorator_list:
        if isinstance(dec, ast.Call):
            f = dec.func
            if isinstance(f, ast.Attribute) and f.attr == "req":
                for arg in dec.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        reqs.append(arg.value)
    return reqs


def find_whole_record_equality_hits(files: dict[str, str]) -> list[dict]:
    """V1.3.7 P4 (K-P4-9): detect whole-record == / != assertions against response data."""
    hits: list[dict] = []
    for rel, src in sorted(files.items()):
        try:
            tree = ast.parse(src, filename=rel)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef) or not node.name.startswith("test_"):
                continue
            lits = _collect_local_literals(node)
            reqs = _req_marks(node)
            for sub in ast.walk(node):
                if not isinstance(sub, ast.Assert):
                    continue
                for cmp in ast.walk(sub.test):
                    if not isinstance(cmp, ast.Compare):
                        continue
                    left = cmp.left
                    for op, right in zip(cmp.ops, cmp.comparators):
                        if isinstance(op, (ast.Eq, ast.NotEq)):
                            for lit_side, data_side in ((right, left), (left, right)):
                                if _is_record_literal(lit_side) and not _is_projection_expr(lit_side):
                                    if _is_pure_literal(data_side, lits):
                                        continue
                                    if _is_projection_expr(data_side):
                                        continue
                                    hits.append({
                                        "file": rel,
                                        "lineno": cmp.lineno,
                                        "func": node.name,
                                        "reqs": list(reqs),
                                    })
                                    break
                        left = right
    return hits


def find_whole_record_equality_errors(files: dict[str, str]) -> list[str]:
    errs: list[str] = []
    for h in find_whole_record_equality_hits(files):
        errs.append(
            f"{h['file']}:{h['lineno']}: whole-object equality assert against response data is fragile across stages; "
            "project explicit fields (e.g. comprehension or per-field checks) instead"
        )
    return errs


def fragile_record_reqs(files: dict[str, str]) -> list[str]:
    """Sorted unique REQ ids from prior-stage tests containing whole-object equality asserts."""
    reqs = {r for h in find_whole_record_equality_hits(files) for r in h["reqs"]}
    return sorted(reqs)


def ast_preflight(
    files: dict[str, str],
    stage: int,
    *,
    interface: str = "http",
    changed_reqs: Iterable[str] | None = None,
    baseline_reqs: Iterable[str] | None = None,
) -> list[str]:
    """Run all static AST checks (arity, undefined names, wait_for_function, Playwright void
    asserts, empty global HTTP len==0, whole-object equality, CHANGED+BASELINE mix, and stage-1 previous_base_url)."""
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
    errs.extend(find_whole_record_equality_errors(files))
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
