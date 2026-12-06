"""Reference guards used by bin/turn commit and gate.sh (contract §5.3, §9.2)."""
import ast, re

# ---------- strengthen-only test guard (AST, not line diff) ----------
SKIP_NAMES = {"skip", "skipif", "xfail"}


def _req_marks(fn):
    reqs, skips = set(), False
    for d in fn.decorator_list:
        call = d if isinstance(d, ast.Call) else None
        target = call.func if call else d
        name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
        if name == "req" and call and call.args and isinstance(call.args[0], ast.Constant):
            reqs.add(str(call.args[0].value))
        if name in SKIP_NAMES:
            skips = True
    return reqs, skips


def test_inventory(sources):
    """{node_id: (reqs, n_asserts, has_skip)} for every test function in {path: source}."""
    inv = {}
    for path, src in sources.items():
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                reqs, skip = _req_marks(node)
                body_skip = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                                and n.func.attr in SKIP_NAMES for n in ast.walk(node))
                n_assert = sum(isinstance(n, ast.Assert) for n in ast.walk(node))
                inv[f"{path}::{node.name}"] = (frozenset(reqs), n_assert, skip or body_skip)
    return inv


def strengthen_only(old_sources, new_sources, retest=()):
    """Errors if any test of a REQ outside `retest` was removed, lost asserts, lost REQ marks or
    gained a skip/xfail. In-place rewrites of an assert expression are allowed."""
    old, new, errs = test_inventory(old_sources), test_inventory(new_sources), []
    retest = set(retest)
    for nid, (reqs, n, _) in old.items():
        if reqs and reqs <= retest:
            continue
        if nid not in new:
            errs.append(f"{nid}: test removed")
            continue
        nreqs, nn, nskip = new[nid]
        if nn < n:
            errs.append(f"{nid}: asserts {n} -> {nn}")
        if not reqs <= nreqs:
            errs.append(f"{nid}: REQ mark removed")
        if nskip:
            errs.append(f"{nid}: skip/xfail added")
    for nid, (reqs, _, skip) in new.items():
        if not reqs:
            errs.append(f"{nid}: missing @pytest.mark.req")
        if skip and nid not in old:
            errs.append(f"{nid}: new test is skipped")
    return errs


# ---------- static scan: external hosts in served sources ----------
SCAN_EXT = {".html", ".htm", ".css", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte", ".tmpl",
            ".gohtml", ".templ", ".go", ".py"}
URL_RX = re.compile(r"(?:https?:)?//([a-zA-Z0-9.-]+\.[a-zA-Z]{2,}|localhost|127\.0\.0\.1|0\.0\.0\.0)(?::\d+)?")
ALLOW_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "www.w3.org", "w3.org"}
BAD_TOKENS = ("next/font/google",)
_C_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)


def _strip_line_comments(line):
    q = None
    for i, ch in enumerate(line):
        if q:
            if ch == q and line[i - 1] != "\\":
                q = None
        elif ch in "\"'`":
            q = ch
        elif line.startswith("//", i) and (i == 0 or line[i - 1] != ":"):
            return line[:i]
    return line


def _strip_comments(text, ext):
    if ext in (".html", ".htm", ".vue", ".svelte", ".tmpl", ".gohtml", ".templ"):
        text = _HTML_COMMENT.sub("", text)
    if ext in (".css", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".go", ".vue", ".svelte", ".templ"):
        text = _C_COMMENT.sub("", text)
        if ext != ".css":
            text = "\n".join(_strip_line_comments(l) for l in text.splitlines())
    if ext == ".py":
        text = "\n".join(l.split("#", 1)[0] if l.lstrip().startswith("#") else l for l in text.splitlines())
    return text


def static_scan(files):
    """files: {path: text}. Returns list of (path, finding)."""
    hits = []
    for path, text in files.items():
        ext = "." + path.rsplit(".", 1)[-1].lower() if "." in path else ""
        if ext not in SCAN_EXT or "/vendor/" in "/" + path:
            continue
        body = _strip_comments(text, ext)
        for m in URL_RX.finditer(body):
            host = m.group(1).lower()
            ctx = body[max(0, m.start() - 12):m.start()]
            if host in ALLOW_HOSTS or "xmlns" in ctx:
                continue
            hits.append((path, m.group(0)))
        for t in BAD_TOKENS:
            if t in body:
                hits.append((path, t))
    return hits


# ---------- diff_audit: hard-coded repro literals ----------
STR_RX = re.compile(r"\"([^\"\\]{12,})\"|'([^'\\]{12,})'")


def repro_literal_hits(source_files, defects_text, spec_text):
    """Literals (>=12 chars) quoted in earlier DEFECTS that the builder's source compares against,
    minus every literal that also appears in the ledger/dispatch (spec literals are legitimate)."""
    lits = {a or b for a, b in STR_RX.findall(defects_text)} - {a or b for a, b in STR_RX.findall(spec_text)}
    lits = {l for l in lits if l not in spec_text}
    hits = []
    for path, src in source_files.items():
        for line in src.splitlines():
            if any(l in line for l in lits) and re.search(r"==|!=|\bcase\b|\bif\b|switch|match", line):
                hits.append((path, line.strip()[:120]))
    return hits
