#!/usr/bin/env python3
"""29-b5 oracle K20b.2: WRITE_TESTS commit rule SLA_TEST_MISSING (doc 29, T20b).

Unconditional (no host config key: D29-17 rejects `require_sla_test_on_numeric_limit`, because
bin/test-preflight already refuses a numeric REQUEST_LIMIT with zero collected sla items and a
switch would only be able to weaken that). The rule applies only when ALL hold:
state interface == "http", ledger REQUEST_LIMIT is numeric, and wo does not start with "TESTS.r".
It is satisfied when the union of
  * the worktree files verification/stage-N/*.py being committed, and
  * the HEAD files verification/stage-k/*.py for every k < N
contains at least one qualifying SLA test (has_active_sla_test), else the commit is refused
with a message that starts with the [EXACT] prefix REFUSAL_PREFIX.

A qualifying SLA test is a `def test_*` at module level or in a class named Test*, that
  * has a decorator whose dotted name is pytest.mark.sla (bare or called),
  * has no decorator pytest.mark.skip / skipif / xfail (bare or called),
  * contains, anywhere in its body, an `assert` statement or a call of an attribute `.assert_sla`.
Files that do not parse are ignored (the AST preflight refuses them separately).

Usage: sla_test_rule_oracle.py --selftest
"""
from __future__ import annotations

import ast
import sys

REFUSAL_PREFIX = "SLA_TEST_MISSING: REQUEST_LIMIT is numeric"


def _dotted(node) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _qualifies(fn: ast.FunctionDef) -> bool:
    if not fn.name.startswith("test_"):
        return False
    decs = [_dotted(d) for d in fn.decorator_list]
    if "pytest.mark.sla" not in decs:
        return False
    if any(d in ("pytest.mark.skip", "pytest.mark.skipif", "pytest.mark.xfail") for d in decs):
        return False
    for node in ast.walk(fn):
        if isinstance(node, ast.Assert):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "assert_sla":
            return True
    return False


def has_active_sla_test(files: dict[str, str]) -> bool:
    for _rel, src in sorted(files.items()):
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and _qualifies(node):
                return True
            if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                if any(isinstance(m, ast.FunctionDef) and _qualifies(m) for m in node.body):
                    return True
    return False


def applies(interface: str, request_limit, wo: str) -> bool:
    return interface == "http" and request_limit is not None and not wo.startswith("TESTS.r")


HDR = "import pytest\n\n"
SRC = {
    "ok_concurrent": HDR + "@pytest.mark.req('REQ-01')\n@pytest.mark.sla\ndef test_a(concurrent, http, base_url):\n    concurrent(4, lambda: http.get(base_url + '/x'), total=20).assert_sla()\n",
    "ok_called_marker": HDR + "@pytest.mark.sla()\n@pytest.mark.req('REQ-01')\ndef test_a(http, base_url):\n    r = http.get(base_url + '/x')\n    assert r.status_code == 200\n",
    "ok_class": HDR + "class TestLoad:\n    @pytest.mark.sla\n    @pytest.mark.req('REQ-01')\n    def test_a(self, http, base_url):\n        assert http.get(base_url + '/x').ok\n",
    "no_marker": HDR + "@pytest.mark.req('REQ-01')\ndef test_a(http, base_url):\n    assert http.get(base_url + '/x').ok\n",
    "skipped": HDR + "@pytest.mark.skip(reason='later')\n@pytest.mark.sla\n@pytest.mark.req('REQ-01')\ndef test_a():\n    assert True\n",
    "skipif": HDR + "@pytest.mark.sla\n@pytest.mark.skipif(True, reason='x')\n@pytest.mark.req('REQ-01')\ndef test_a():\n    assert True\n",
    "xfail": HDR + "@pytest.mark.sla\n@pytest.mark.xfail\n@pytest.mark.req('REQ-01')\ndef test_a():\n    assert True\n",
    "no_assert": HDR + "@pytest.mark.sla\n@pytest.mark.req('REQ-01')\ndef test_a(http, base_url):\n    http.get(base_url + '/x')\n",
    "helper_not_test": HDR + "@pytest.mark.sla\ndef helper():\n    assert True\n",
    "nested_assert": HDR + "@pytest.mark.sla\n@pytest.mark.req('REQ-01')\ndef test_a(http, base_url):\n    for _ in range(3):\n        if True:\n            assert http.get(base_url + '/x').ok\n",
    "syntax_error": "def test_a(:\n",
    "class_not_test": HDR + "class Load:\n    @pytest.mark.sla\n    def test_a(self):\n        assert True\n",
    "other_mark_name": HDR + "@pytest.mark.slow\n@pytest.mark.req('REQ-01')\ndef test_a():\n    assert True\n",
    "async_like_name": HDR + "@pytest.mark.sla\n@pytest.mark.req('REQ-01')\ndef check_a():\n    assert True\n",
}
HAS_VECTORS = [
    (["ok_concurrent"], True), (["ok_called_marker"], True), (["ok_class"], True), (["no_marker"], False),
    (["skipped"], False), (["skipif"], False), (["xfail"], False), (["no_assert"], False),
    (["helper_not_test"], False), (["nested_assert"], True), (["syntax_error"], False),
    (["syntax_error", "ok_concurrent"], True), (["class_not_test"], False), (["other_mark_name"], False),
    (["async_like_name"], False), ([], False), (["no_marker", "skipped", "no_assert"], False),
]
APPLIES_VECTORS = [
    (("http", 1.0, "TESTS"), True), (("http", 0.5, "TESTS.r1"), False), (("cli", 1.0, "TESTS"), False),
    (("http", None, "TESTS"), False), (("http", 0, "TESTS"), True), (("unspecified", 1.0, "TESTS"), False),
    (("", 1.0, "TESTS"), False), (("http", 2.5, "TESTS.r2b"), False), (("http", 1.0, "WO-01"), True),
]


def selftest() -> int:
    bad = 0
    for keys, exp in HAS_VECTORS:
        files = {f"verification/stage-1/test_{k}.py": SRC[k] for k in keys}
        if has_active_sla_test(files) != exp:
            print(f"FAIL has {keys}")
            bad += 1
    for args, exp in APPLIES_VECTORS:
        if applies(*args) != exp:
            print(f"FAIL applies {args}")
            bad += 1
    n = len(HAS_VECTORS) + len(APPLIES_VECTORS)
    print(f"sla_test_rule_oracle: {n} checks, {bad} failures")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    print(__doc__)
    sys.exit(2)
