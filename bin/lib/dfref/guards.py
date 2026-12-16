"""Reference guards used by bin/turn commit and gate.sh (contract §5.3, §9.2) — V1.2.1."""
import ast, io, re, tokenize

# ======================================================================================
# strengthen-only test guard (AST)
# ======================================================================================
SKIP_NAMES = {"skip", "skipif", "xfail", "importorskip"}
FORBIDDEN_HOOKS = {"pytest_collection_modifyitems", "pytest_collection", "pytest_ignore_collect", "pytest_deselected",
                   "pytest_runtest_setup", "pytest_runtest_call", "pytest_runtest_makereport", "pytest_runtest_protocol",
                   "pytest_pycollect_makeitem", "pytest_generate_tests", "pytest_itemcollected"}


def _name(node):
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ""


def _marks(decorators):
    """(reqs, skip) from a decorator list or a pytestmark value (single mark or list/tuple)."""
    reqs, skip = set(), False
    items = []
    for d in decorators:
        items.extend(d.elts if isinstance(d, (ast.List, ast.Tuple)) else [d])
    for d in items:
        n = _name(d)
        if n == "req" and isinstance(d, ast.Call):
            for a in d.args:                       # every argument, not only the first
                if isinstance(a, ast.Constant):
                    reqs.add(str(a.value))
        if n in SKIP_NAMES:
            skip = True
    return reqs, skip


def _pytestmark(body):
    vals = []
    for st in body:
        if isinstance(st, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in st.targets):
            vals.append(st.value)
    return _marks(vals)


def _is_assertion(node):
    """A check that can fail: a non-constant `assert`, a Playwright web-first assertion
    `expect(<x>).to_…()/not_to_…()`, or `pytest.raises(...)` used as a context manager or call
    (V1.2.2, re-audit M4). A bare `expect(x)` without an assertion method checks nothing."""
    if isinstance(node, ast.Assert):
        return not isinstance(node.test, ast.Constant)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
            and isinstance(node.func.value, ast.Call) and _name(node.func.value) == "expect" \
            and node.func.attr.startswith(("to_", "not_to_")) and node.func.value.args \
            and not isinstance(node.func.value.args[0], ast.Constant):
        return True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "assert_sla":
        return True
    if isinstance(node, ast.withitem):
        c = node.context_expr
        return isinstance(c, ast.Call) and _name(c) == "raises" and bool(c.args)
    return False


def _effective_asserts(fn):
    """checks that can fail, counted only before the first unconditional top-level
    return/raise/skip of the test body."""
    n = 0
    for st in fn.body:
        for sub in ast.walk(st):
            if _is_assertion(sub):
                n += 1
        if isinstance(st, (ast.Return, ast.Raise)):
            break
        if isinstance(st, ast.Expr) and isinstance(st.value, ast.Call) and _name(st.value) in SKIP_NAMES:
            break
    return n


def _body_skip(fn):
    return any(isinstance(c, ast.Call) and _name(c) in SKIP_NAMES for c in ast.walk(fn))


def test_inventory(sources):
    """({node_id: (reqs, n_effective_asserts, skipped)}, [errors]) for {path: source}."""
    inv, errs = {}, []
    for path, src in sources.items():
        try:
            tree = ast.parse(src)
        except SyntaxError as e:
            errs.append(f"{path}: syntax error line {e.lineno}")
            continue
        for st in tree.body:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)) and st.name in FORBIDDEN_HOOKS:
                errs.append(f"{path}: defines {st.name} (collection/run hooks are forbidden)")
        mod_reqs, mod_skip = _pytestmark(tree.body)

        def visit(body, prefix, inh_reqs, inh_skip):
            for st in body:
                if isinstance(st, ast.ClassDef) and st.name.startswith("Test"):
                    r, s = _marks(st.decorator_list)
                    r2, s2 = _pytestmark(st.body)
                    visit(st.body, f"{prefix}{st.name}::", inh_reqs | r | r2, inh_skip or s or s2)
                elif isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)) and st.name.startswith("test"):
                    r, s = _marks(st.decorator_list)
                    nid = f"{path}::{prefix}{st.name}"
                    if nid in inv:
                        errs.append(f"{nid}: duplicate test name")
                    inv[nid] = (frozenset(inh_reqs | r), _effective_asserts(st), inh_skip or s or _body_skip(st))
        visit(tree.body, "", set(mod_reqs), mod_skip)
    return inv, errs


def strengthen_only(old_sources, new_sources, retest=()):
    """Errors if any test of a REQ outside `retest` was removed, lost effective asserts, lost REQ
    marks or became skipped. In-place tightening of an assert expression is allowed."""
    old, _ = test_inventory(old_sources)
    new, errs = test_inventory(new_sources)
    retest = set(retest)
    for nid, (reqs, n, _) in old.items():
        if reqs and reqs <= retest:
            continue
        if nid not in new:
            errs.append(f"{nid}: test removed")
            continue
        nreqs, nn, nskip = new[nid]
        if nn < n:
            errs.append(f"{nid}: effective asserts {n} -> {nn}")
        if not reqs <= nreqs:
            errs.append(f"{nid}: REQ mark removed")
        if nskip:
            errs.append(f"{nid}: skipped")
    for nid, (reqs, n, skip) in new.items():
        if not reqs:
            errs.append(f"{nid}: missing @pytest.mark.req")
        if nid not in old:
            if skip:
                errs.append(f"{nid}: new test is skipped")
            if n == 0:
                errs.append(f"{nid}: new test has no effective assert")
    return errs


# ======================================================================================
# static scan: external hosts in served sources
# ======================================================================================
C_LIKE = {".css", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".vue", ".svelte", ".templ"}
HTML_LIKE = {".html", ".htm", ".vue", ".svelte", ".tmpl", ".gohtml", ".templ"}
SCAN_EXT = C_LIKE | HTML_LIKE | {".py"}
TEST_FILE_RX = re.compile(r"(^|/)(test_[^/]*\.py|[^/]*_test\.(py|go)|[^/]*\.(test|spec)\.(js|jsx|ts|tsx|mjs))$")
URL_RX = re.compile(r"(?:https?:)?//([a-zA-Z0-9.-]+\.[a-zA-Z]{2,}|localhost|127\.0\.0\.1|0\.0\.0\.0)(?::\d+)?")
ALLOW_HOSTS = {
    "localhost", "127.0.0.1", "0.0.0.0", "localhost.localdomain",
    "www.w3.org", "w3.org",
    "example.com", "www.example.com", "example.org", "www.example.org", "example.net", "www.example.net",
}
BAD_TOKENS = ("next/font/google",)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
_SCRIPT = re.compile(r"(<script\b[^>]*>)(.*?)(</script>)", re.S | re.I)
_STYLE = re.compile(r"(<style\b[^>]*>)(.*?)(</style>)", re.S | re.I)


def strip_c_comments(text, line_comments=True):
    """Single-pass, string-aware removal of /* */ and // comments (strings, template literals
    and escapes are respected; a '//' right after ':' is a URL scheme, not a comment)."""
    out, i, n, q = [], 0, len(text), None
    while i < n:
        ch = text[i]
        if q:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1]); i += 2; continue
            if ch == q or (ch == "\n" and q != "`"):
                q = None
            i += 1
            continue
        if ch in "\"'`":
            q = ch; out.append(ch); i += 1; continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append("\n" * text.count("\n", i, j)); i = j; continue
        if line_comments and text.startswith("//", i) and (i == 0 or text[i - 1] != ":"):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        out.append(ch); i += 1
    return "".join(out)


def _strip_py_docstrings(text):
    """Replace Python module/class/function docstrings with blank lines while preserving code strings."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    spans = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
                and hasattr(first, "lineno")
                and hasattr(first, "end_lineno")
                and first.end_lineno is not None
            ):
                spans.append((first.lineno, first.col_offset, first.end_lineno, first.end_col_offset))
    if not spans:
        return text
    lines = text.splitlines(keepends=True)
    offsets = []
    pos = 0
    for ln in lines:
        offsets.append(pos)
        pos += len(ln)
    offsets.append(pos)
    char_spans = []
    for l1, c1, l2, c2 in spans:
        if 1 <= l1 <= len(lines) and 1 <= l2 <= len(lines) and c2 is not None:
            s = offsets[l1 - 1] + c1
            e = offsets[l2 - 1] + c2
            if 0 <= s < e <= len(text):
                char_spans.append((s, e))
    char_spans.sort()
    out = []
    cur = 0
    for s, e in char_spans:
        if s < cur:
            continue
        out.append(text[cur:s])
        out.append("\n" * text[s:e].count("\n"))
        cur = e
    out.append(text[cur:])
    return "".join(out)


def strip_py_comments(text):
    text = _strip_py_docstrings(text)
    try:
        toks = [t for t in tokenize.generate_tokens(io.StringIO(text).readline) if t.type != tokenize.COMMENT]
        return tokenize.untokenize(toks)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))


def _strip(text, ext):
    if ext in HTML_LIKE:
        text = _HTML_COMMENT.sub("", text)
        text = _SCRIPT.sub(lambda m: m.group(1) + strip_c_comments(m.group(2)) + m.group(3), text)
        text = _STYLE.sub(lambda m: m.group(1) + strip_c_comments(m.group(2), line_comments=False) + m.group(3), text)
        if ext in C_LIKE:                         # .vue/.svelte/.templ also carry code outside tags
            text = strip_c_comments(text)
    elif ext == ".css":
        text = strip_c_comments(text, line_comments=False)
    elif ext in C_LIKE:
        text = strip_c_comments(text)
    elif ext == ".py":
        text = strip_py_comments(text)
    return text


def static_scan(files, extra_allow_hosts=None):
    """files: {path: text}. Returns list of (path, finding). Unit-test files and vendor/ are skipped."""
    allow = ALLOW_HOSTS | {h.lower() for h in (extra_allow_hosts or ()) if h}
    hits = []
    for path, text in files.items():
        ext = "." + path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
        if ext not in SCAN_EXT or "/vendor/" in "/" + path or TEST_FILE_RX.search(path):
            continue
        body = _strip(text, ext)
        for m in URL_RX.finditer(body):
            host = m.group(1).lower()
            if host in allow or "xmlns" in body[max(0, m.start() - 12):m.start()]:
                continue
            hits.append((path, m.group(0)))
        hits.extend((path, t) for t in BAD_TOKENS if t in body)
    return hits


# ======================================================================================
# diff_audit: hard-coded repro literals
# ======================================================================================
ALL_STR_RX = re.compile(r'"((?:\\.|[^"\\\n])*)"|\'((?:\\.|[^\'\\\n])*)\'')
STD_WEB_LITERALS = {s.lower() for s in (
    "content-type", "content-length", "content-encoding", "content-disposition", "content-security-policy",
    "authorization", "cache-control", "accept-encoding", "accept-language", "access-control-allow-origin",
    "access-control-allow-methods", "access-control-allow-headers", "x-content-type-options", "x-forwarded-for",
    "set-cookie", "if-none-match", "last-modified", "user-agent", "transfer-encoding", "x-request-id",
    "application/json", "application/xml", "application/octet-stream", "application/x-www-form-urlencoded",
    "multipart/form-data", "text/html; charset=utf-8", "text/plain; charset=utf-8", "application/javascript",
    "text/event-stream", "image/svg+xml", "application/problem+json")}


def quoted(text):
    return [a if a or not b else b for a, b in ALL_STR_RX.findall(text)]


def repro_literal_hits(source_files, defects_text, spec_text):
    """Literals (>=12 chars) quoted in earlier DEFECTS that the builder's source compares against,
    minus literals present in the ledger/dispatch and standard protocol literals."""
    spec_lits = set(quoted(spec_text))
    lits = {l for l in quoted(defects_text) if len(l) >= 12 and l not in spec_lits and l not in spec_text
            and l.lower() not in STD_WEB_LITERALS}
    hits = []
    for path, src in source_files.items():
        for line in src.splitlines():
            if any(f'"{l}"' in line or f"'{l}'" in line or f"`{l}`" in line for l in lits) and \
                    re.search(r"==|!=|\bcase\b|\bif\b|\bswitch\b|\bmatch\b|===|!==", line):
                hits.append((path, line.strip()[:120]))
    return hits
