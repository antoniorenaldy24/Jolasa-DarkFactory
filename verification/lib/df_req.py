import json
import os
import re
import time
import urllib.parse
import uuid

import pytest
import requests

STAGE_DIR_RX = re.compile(r"(?:^|/)stage-(\d+)(?:/|$)")


def pytest_addoption(parser):
    grp = parser.getgroup("df_req")
    grp.addoption("--df-req-scope", action="store", default="", help="Comma-separated REQ IDs in scope")
    grp.addoption("--df-req-changed", action="store", default="", help="Comma-separated CHANGED REQ IDs")
    grp.addoption("--df-req-report", action="store", default="", help="Path to write JSON collection report")




def _stage_num(item) -> int:
    path = str(getattr(item, "path", getattr(item, "fspath", ""))).replace("\\", "/")
    m = STAGE_DIR_RX.search(path)
    return int(m.group(1)) if m else 0


def _item_reqs(item) -> list[str]:
    reqs: list[str] = []
    for mark in item.iter_markers(name="req"):
        for arg in mark.args:
            if isinstance(arg, str) and arg.strip():
                reqs.append(arg.strip())
    return list(dict.fromkeys(reqs))


def pytest_collection_modifyitems(config, items):
    unmarked = [item.nodeid for item in items if not _item_reqs(item)]
    if unmarked:
        raise pytest.UsageError(f"Unmarked tests lacking @pytest.mark.req: {', '.join(unmarked[:10])}")

    scope_raw = (config.getoption("--df-req-scope") or "").strip()
    changed_raw = (config.getoption("--df-req-changed") or "").strip()
    scope = {r.strip() for r in scope_raw.split(",") if r.strip()} if scope_raw else set()

    last_changed_stage: dict[str, int] = {}
    bare_changed: set[str] = set()
    if changed_raw:
        for tok in changed_raw.split(","):
            tok = tok.strip()
            if not tok:
                continue
            if ":" in tok:
                rid_part, stg_part = tok.rsplit(":", 1)
                rid_clean = rid_part.strip()
                if rid_clean and stg_part.strip().isdigit():
                    stg_num = int(stg_part.strip())
                    last_changed_stage[rid_clean] = max(last_changed_stage.get(rid_clean, 0), stg_num)
                elif rid_clean:
                    bare_changed.add(rid_clean)
            else:
                bare_changed.add(tok)

    if bare_changed:
        for item in items:
            s = _stage_num(item)
            for r in _item_reqs(item):
                if r in bare_changed:
                    last_changed_stage[r] = max(last_changed_stage.get(r, 0), s)

    kept = []
    deselected = []
    req_counts: dict[str, int] = {}
    for item in items:
        reqs = _item_reqs(item)
        s = _stage_num(item)
        if last_changed_stage and any(r in last_changed_stage and s < last_changed_stage[r] for r in reqs):
            deselected.append(item)
            continue
        if scope and not any(r in scope for r in reqs):
            deselected.append(item)
            continue
        kept.append(item)
        for r in reqs:
            req_counts[r] = req_counts.get(r, 0) + 1

    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = kept

    report_path = (config.getoption("--df-req-report") or "").strip()
    if report_path:
        payload = {
            "req_counts": req_counts,
            "selected": [i.nodeid for i in items],
            "node_reqs": {i.nodeid: _item_reqs(i) for i in items},
            "unmarked": [],
        }
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)


_ACTIVE_TEST_ID: str | None = None
_ORIG_SESSION_REQUEST = getattr(requests.Session, "request", None)


def _default_request_timeout(default: float = 10.0) -> float:
    raw = os.environ.get("DF_REQUEST_LIMIT", "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return default


def _patched_session_request(self, method, url, **kwargs):
    tid = _ACTIVE_TEST_ID
    if tid:
        hdrs = kwargs.get("headers")
        has_self = any(k.lower() == "x-df-test-id" for k in self.headers.keys())
        has_kw = isinstance(hdrs, dict) and any(k.lower() == "x-df-test-id" for k in hdrs.keys())
        if not has_self and not has_kw:
            merged = dict(hdrs) if isinstance(hdrs, dict) else {}
            merged["X-DF-Test-Id"] = tid
            kwargs["headers"] = merged
    kwargs.setdefault("timeout", getattr(self, "_df_timeout", _default_request_timeout()))
    return _ORIG_SESSION_REQUEST(self, method, url, **kwargs)


def pytest_configure(config) -> None:
    config.addinivalue_line("markers", "req(*ids): associate test with one or more REQ-xx IDs")
    if _ORIG_SESSION_REQUEST is not None and getattr(requests.Session, "request", None) is not _patched_session_request:
        requests.Session.request = _patched_session_request


def pytest_unconfigure(config) -> None:
    if _ORIG_SESSION_REQUEST is not None and getattr(requests.Session, "request", None) is _patched_session_request:
        requests.Session.request = _ORIG_SESSION_REQUEST


@pytest.fixture(autouse=True)
def _df_track_active_test_id(request):
    global _ACTIVE_TEST_ID
    prev = _ACTIVE_TEST_ID
    _ACTIVE_TEST_ID = request.node.nodeid
    try:
        yield
    finally:
        _ACTIVE_TEST_ID = prev


class _TimedSession(requests.Session):
    def __init__(self, test_id: str, timeout: float = 10.0) -> None:
        super().__init__()
        self._df_timeout = _default_request_timeout(default=timeout)
        self.headers["X-DF-Test-Id"] = test_id

    def request(self, method, url, **kwargs):
        kwargs.setdefault("timeout", self._df_timeout)
        return super().request(method, url, **kwargs)


@pytest.fixture
def base_url() -> str:
    return os.environ.get("DF_BASE_URL", "http://sut:8080").rstrip("/")


@pytest.fixture
def df_restart():
    """Abruptly SIGKILL and restart the candidate container (same disk) and wait for /health.
    Uses atomic file IPC over DF_CONTROL_DIR matching official harness/control.py semantics."""
    ctrl_dir = os.environ.get("DF_CONTROL_DIR", "").strip()

    def _restart(timeout: float = 75.0) -> None:
        if not ctrl_dir or not os.path.isdir(ctrl_dir):
            pytest.skip("df_restart requires gate control channel (DF_CONTROL_DIR)")
        req_id = uuid.uuid4().hex[:12]
        req_tmp = os.path.join(ctrl_dir, f".req-{req_id}.tmp")
        req_path = os.path.join(ctrl_dir, f"req-{req_id}.json")
        ack_path = os.path.join(ctrl_dir, f"ack-{req_id}.json")
        with open(req_tmp, "w", encoding="utf-8") as f:
            json.dump({"id": req_id, "signal": "SIGKILL"}, f)
        os.chmod(req_tmp, 0o666)
        os.replace(req_tmp, req_path)
        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline:
            if os.path.isfile(ack_path):
                try:
                    data = json.loads(open(ack_path, encoding="utf-8").read())
                except (OSError, ValueError):
                    time.sleep(0.1)
                    continue
                try:
                    os.unlink(ack_path)
                except OSError:
                    pass
                if not data.get("ok"):
                    pytest.fail(f"df_restart failed: {data.get('error', 'unknown error')}")
                return
            time.sleep(0.15)
        pytest.fail(f"df_restart timed out after {timeout}s waiting for gate SIGKILL/restart ack")

    return _restart


@pytest.fixture
def http(request):
    sess = _TimedSession(request.node.nodeid, timeout=10.0)
    try:
        yield sess
    finally:
        sess.close()


@pytest.fixture
def run_cli(request, base_url):
    test_id = request.node.nodeid

    def _run(args, stdin=None, timeout=20):
        arg_list = [str(a) for a in args]
        resp = requests.post(
            f"{base_url}/__df_exec",
            json={"args": arg_list, "stdin": stdin or "", "timeout": int(timeout)},
            headers={"X-DF-Test-Id": test_id},
            timeout=max(25, int(timeout) + 5),
        )
        resp.raise_for_status()
        data = resp.json()
        return int(data["exit"]), str(data["stdout"]), str(data["stderr"])

    return _run


@pytest.fixture(scope="session")
def _df_browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def page(request, _df_browser, base_url):
    allowed_host = urllib.parse.urlparse(base_url).hostname or "sut"
    test_id = request.node.nodeid
    external_hits: list[str] = []
    console_errs: list[str] = []
    page_errs: list[str] = []

    context = _df_browser.new_context(extra_http_headers={"X-DF-Test-Id": test_id})
    pg = context.new_page()

    # Intercept ONLY non-allowed URLs in the Playwright server process so same-origin
    # http(s)/ws(s) requests to allowed_host never stall waiting on Python's sync
    # greenlet when a test polls the backend with time.sleep().
    external_rx = re.compile(
        r"^(?!(?:data|blob|about):|(?:https?|wss?)://"
        + re.escape(allowed_host)
        + r"(?:[:/?#]|$))",
        re.IGNORECASE,
    )

    def _route_handler(route):
        url = route.request.url
        external_hits.append(url)
        route.abort("blockedbyclient")

    def _on_request(req):
        url = req.url
        parsed = urllib.parse.urlparse(url)
        scheme = (parsed.scheme or "").lower()
        if scheme in ("data", "blob", "about"):
            return
        if scheme in ("http", "https", "ws", "wss") and (parsed.hostname or "").lower() == allowed_host.lower():
            return
        if url not in external_hits:
            external_hits.append(url)

    def _on_console(msg):
        if msg.type == "error":
            text = msg.text or ""
            loc_url = (msg.location or {}).get("url", "")
            if "/favicon.ico" in loc_url or ("favicon.ico" in text and "404" in text):
                return
            console_errs.append(text)

    def _on_pageerror(err):
        page_errs.append(str(err))

    pg.route(external_rx, _route_handler)
    pg.on("request", _on_request)
    pg.on("console", _on_console)
    pg.on("pageerror", _on_pageerror)

    try:
        yield pg
    finally:
        context.close()
        if external_hits:
            pytest.fail(f"EXTERNAL_REQUEST: {', '.join(external_hits[:5])}")
        if page_errs:
            pytest.fail(f"PAGE_ERROR: {', '.join(page_errs[:5])}")
        if console_errs:
            pytest.fail(f"CONSOLE_ERROR: {', '.join(console_errs[:5])}")
