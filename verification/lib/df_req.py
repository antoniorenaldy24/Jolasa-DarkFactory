import inspect
import json
import math
import os
import re
import threading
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


def pytest_itemcollected(item):
    if "previous_base_url" in getattr(item, "fixturenames", ()):
        if not list(item.iter_markers("upgrade")):
            item.add_marker(pytest.mark.upgrade)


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
            "sla_items": [i.nodeid for i in items if list(i.iter_markers("sla"))],
            "previous_base_url_items": [
                i.nodeid for i in items
                if "previous_base_url" in (getattr(i, "fixturenames", ()) or ())
            ],
        }
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)


_ACTIVE_TEST_ID: str | None = None
_ORIG_SESSION_REQUEST = getattr(requests.Session, "request", None)
_THREAD_LOCAL = threading.local()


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
    tl_tmo = getattr(_THREAD_LOCAL, "request_timeout", None)
    kwargs.setdefault("timeout", tl_tmo if tl_tmo is not None else getattr(self, "_df_timeout", _default_request_timeout()))
    return _ORIG_SESSION_REQUEST(self, method, url, **kwargs)


def pytest_configure(config) -> None:
    config.addinivalue_line("markers", "req(*ids): associate test with one or more REQ-xx IDs")
    config.addinivalue_line("markers", "sla: latency/concurrency SLA test (excluded from mutant runs)")
    config.addinivalue_line("markers", "upgrade: cross-stage upgrade test using previous_base_url (excluded from mutant runs)")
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
        tl_tmo = getattr(_THREAD_LOCAL, "request_timeout", None)
        kwargs.setdefault("timeout", tl_tmo if tl_tmo is not None else self._df_timeout)
        return super().request(method, url, **kwargs)


@pytest.fixture
def base_url() -> str:
    return os.environ.get("DF_BASE_URL", "http://sut:8080").rstrip("/")


def _sla_pct(values: list[float], q: float) -> float:
    v = sorted(values)
    if not v:
        return 0.0
    return v[max(0, math.ceil(q * len(v)) - 1)]


def _sla_run_stats(latencies_s: list[float], errors: int, limit: float) -> dict:
    lat = list(latencies_s)
    return {
        "n": len(lat),
        "p50": _sla_pct(lat, 0.50),
        "p99": _sla_pct(lat, 0.99),
        "max": max(lat) if lat else 0.0,
        "over_limit": sum(1 for x in lat if x > limit),
        "errors": int(errors),
    }


def _sla_violates(stats: dict, limit: float) -> bool:
    return stats["over_limit"] >= 1 or stats["p99"] > 0.5 * limit or stats["errors"] >= 1


class _ConcurrentResult(dict):
    """Nearest-rank stats dict returned by concurrent(), with two-run assert_sla() (A2-7.4)."""

    def __init__(self, stats: dict, *, limit: float, rerun_fn):
        super().__init__(stats)
        self._limit = float(limit)
        self._rerun_fn = rerun_fn
        self.flaky_first = False
        self.runs = [dict(stats)]

    def assert_sla(self, limit: float | None = None):
        lim = float(limit) if limit is not None else self._limit
        s1 = _sla_run_stats(self.get("latencies_s") or [], int(self.get("errors") or 0), lim)
        self.runs = [s1]
        if not _sla_violates(s1, lim):
            self.flaky_first = False
            return self
        if self._rerun_fn is None:
            pytest.fail(
                f"SLA violated (limit={lim}s): p99={s1['p99']:.4f}s max={s1['max']:.4f}s "
                f"over_limit={s1['over_limit']} errors={s1['errors']}"
            )
        r2 = self._rerun_fn(lim)
        s2 = _sla_run_stats(r2.get("latencies_s") or [], int(r2.get("errors") or 0), lim)
        self.runs = [s1, s2]
        if not _sla_violates(s2, lim):
            self.flaky_first = True
            self.update(s2)
            self["latencies_s"] = r2.get("latencies_s") or []
            return self
        pytest.fail(
            f"SLA violated across 2 runs (limit={lim}s): "
            f"run1(p99={s1['p99']:.4f}s max={s1['max']:.4f}s over={s1['over_limit']} err={s1['errors']}), "
            f"run2(p99={s2['p99']:.4f}s max={s2['max']:.4f}s over={s2['over_limit']} err={s2['errors']})"
        )


@pytest.fixture
def request_limit() -> float | None:
    raw = os.environ.get("DF_SLA_LIMIT", "").strip()
    if not raw:
        return None
    try:
        val = float(raw)
        return val if val > 0 else None
    except ValueError:
        return None


@pytest.fixture
def previous_base_url() -> str:
    val = os.environ.get("DF_PREVIOUS_BASE_URL", "").strip().rstrip("/")
    if not val:
        pytest.skip("previous_base_url requires stage >= 2 with DF_PREVIOUS_BASE_URL")
    return val


@pytest.fixture
def concurrent(request_limit):
    """Barrier-synchronized concurrent load helper with nearest-rank stats and 2-run assert_sla() (A2-7.4)."""

    def _accepts_index(fn) -> bool:
        try:
            sig = inspect.signature(fn)
            params = [
                p for p in sig.parameters.values()
                if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            ]
            return len(params) >= 1 or any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
        except (TypeError, ValueError):
            return False

    def _exec(n: int, fn, total: int | None, lim: float) -> dict:
        conc = max(1, int(n))
        tot = int(total) if total is not None else (max(50, 4 * conc) if conc > 1 else 20)
        per_req_tmo = min(3.0 * lim, 30.0)
        takes_idx = _accepts_index(fn)
        barrier = threading.Barrier(conc)
        lat: list[float] = []
        errs = [0]
        lock = threading.Lock()

        def _worker(k: int) -> None:
            prev_tmo = getattr(_THREAD_LOCAL, "request_timeout", None)
            _THREAD_LOCAL.request_timeout = per_req_tmo
            try:
                try:
                    barrier.wait(timeout=15.0)
                except threading.BrokenBarrierError:
                    return
                for i in range(k, tot, conc):
                    t0 = time.monotonic()
                    try:
                        res = fn(i) if takes_idx else fn()
                        dt = time.monotonic() - t0
                        code = getattr(res, "status_code", None)
                        if isinstance(code, int) and code >= 500:
                            with lock:
                                errs[0] += 1
                        else:
                            with lock:
                                lat.append(dt)
                    except Exception:
                        with lock:
                            errs[0] += 1
            finally:
                _THREAD_LOCAL.request_timeout = prev_tmo

        threads = [threading.Thread(target=_worker, args=(k,)) for k in range(conc)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        st = _sla_run_stats(lat, errs[0], lim)
        st["latencies_s"] = lat
        return st

    def _run(n: int, fn, total: int | None = None, *, limit: float | None = None) -> _ConcurrentResult:
        lim = float(limit) if limit is not None else (float(request_limit) if request_limit is not None else 10.0)
        st = _exec(n, fn, total, lim)
        return _ConcurrentResult(st, limit=lim, rerun_fn=lambda l2: _exec(n, fn, total, l2))

    def _from_samples(latencies_s: list[float], errors: int = 0, limit: float | None = None, rerun_samples=None) -> _ConcurrentResult:
        lim = float(limit) if limit is not None else (float(request_limit) if request_limit is not None else 10.0)
        st = _sla_run_stats(list(latencies_s), int(errors), lim)
        st["latencies_s"] = list(latencies_s)
        rerun = None
        if rerun_samples is not None:
            def _rr(l2):
                r_lat, r_err = rerun_samples()
                s2 = _sla_run_stats(list(r_lat), int(r_err), l2)
                s2["latencies_s"] = list(r_lat)
                return s2
            rerun = _rr
        return _ConcurrentResult(st, limit=lim, rerun_fn=rerun)

    _run.stats = lambda latencies_s, errors=0, limit=None: _sla_run_stats(
        list(latencies_s), int(errors), float(limit) if limit is not None else (float(request_limit) if request_limit is not None else 10.0)
    )
    _run.from_samples = _from_samples
    return _run


_UI_STATE_MAX = 6
_UI_STATE_SLUG_RX = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_UI_STATE_PATH_RX = re.compile(r"^/[A-Za-z0-9._~/%?=&+:,;@!$'()*\[\]-]{0,199}$")
_UI_STATE_LOCK = threading.Lock()

_UI_DOM_JS = """() => {
  const overflow = Math.max(0, Math.round((document.documentElement.scrollWidth || 0) - window.innerWidth));
  const interactive = document.querySelectorAll('a,button,input,select,textarea,[role="button"]').length;
  let unlabeled = 0;
  for (const el of document.querySelectorAll('input:not([type=hidden]):not([type=submit]):not([type=button]),select,textarea')) {
    const id = el.getAttribute('id');
    const hasFor = id ? !!document.querySelector('label[for="' + CSS.escape(id) + '"]') : false;
    const hasWrap = !!el.closest('label');
    const hasAria = !!(el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') || el.getAttribute('placeholder'));
    if (!hasFor && !hasWrap && !hasAria) unlabeled += 1;
  }
  return {overflow, interactive, unlabeled};
}"""


def _ui_state_slug(name) -> str | None:
    if not isinstance(name, str):
        return None
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32].strip("-")
    return s if _UI_STATE_SLUG_RX.fullmatch(s) else None


def _ui_int_or_none(v):
    return v if (isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 100000) else None


def _measure_ui_dom(pg):
    if not hasattr(pg, "evaluate"):
        return None, None, None, None
    try:
        res = pg.evaluate(_UI_DOM_JS)
        if isinstance(res, dict):
            return (
                _ui_int_or_none(res.get("overflow")),
                _ui_int_or_none(res.get("interactive")),
                _ui_int_or_none(res.get("unlabeled")),
                None,
            )
    except Exception:
        return None, None, None, "dom_failed"
    return None, None, None, None


def _capture_ui_state_impl(pg, name: str):
    ui_dir = os.environ.get("DF_UI_STATE_DIR", "").strip()
    if not ui_dir:
        return None
    s = _ui_state_slug(name)
    if s is None:
        return None
    with _UI_STATE_LOCK:
        man_path = os.path.join(ui_dir, "ui-states.json")
        existing: list[dict] = []
        if os.path.isfile(man_path) and not os.path.islink(man_path):
            try:
                doc = json.loads(open(man_path, encoding="utf-8").read())
                if isinstance(doc, dict) and doc.get("schema") == "df.ui_states/1" and isinstance(doc.get("states"), list):
                    existing = [e for e in doc["states"] if isinstance(e, dict)]
            except (OSError, ValueError):
                existing = []
        seen = {
            e["name"]: e["slot"]
            for e in existing
            if isinstance(e.get("name"), str)
            and isinstance(e.get("slot"), int)
            and not isinstance(e.get("slot"), bool)
            and 1 <= e["slot"] <= _UI_STATE_MAX
        }
        if s in seen:
            slot = seen[s]
        elif len(seen) < _UI_STATE_MAX:
            used = set(seen.values())
            slot = next(k for k in range(1, _UI_STATE_MAX + 1) if k not in used)
        else:
            return None

        os.makedirs(ui_dir, exist_ok=True)
        d_path = os.path.join(ui_dir, f"ui-state-{slot}.jpg")
        m_path = os.path.join(ui_dir, f"ui-state-{slot}-mobile.jpg")

        orig_vp = getattr(pg, "viewport_size", None)
        raw_url = str(getattr(pg, "url", "") or "")
        parsed_u = urllib.parse.urlparse(raw_url)
        raw_path = (parsed_u.path or "/") + (f"?{parsed_u.query}" if parsed_u.query else "")
        path_val = raw_path if _UI_STATE_PATH_RX.fullmatch(raw_path) else None

        d_ov = m_ov = ic = ul = None
        err_code = None
        try:
            if hasattr(pg, "set_viewport_size"):
                pg.set_viewport_size({"width": 1280, "height": 720})
            d_ov, ic, ul, dom_err = _measure_ui_dom(pg)
            if dom_err:
                err_code = dom_err
            try:
                pg.screenshot(path=d_path, type="jpeg", quality=75, full_page=False)
                try:
                    os.chmod(d_path, 0o644)
                except OSError:
                    pass
            except Exception:
                err_code = "screenshot_failed"
            if hasattr(pg, "set_viewport_size"):
                pg.set_viewport_size({"width": 375, "height": 812})
            m_ov_val, _, _, m_dom_err = _measure_ui_dom(pg)
            m_ov = m_ov_val
            if m_dom_err and err_code is None:
                err_code = m_dom_err
            try:
                pg.screenshot(path=m_path, type="jpeg", quality=75, full_page=False)
                try:
                    os.chmod(m_path, 0o644)
                except OSError:
                    pass
            except Exception:
                if err_code is None:
                    err_code = "mobile_failed"
        finally:
            if isinstance(orig_vp, dict) and hasattr(pg, "set_viewport_size"):
                try:
                    pg.set_viewport_size(orig_vp)
                except Exception:
                    pass

        entry = {
            "slot": slot,
            "name": s,
            "path": path_val,
            "desktop_overflow_px": d_ov,
            "mobile_overflow_px": m_ov,
            "interactive_controls": ic,
            "unlabeled_inputs": ul,
            "error": err_code,
        }
        by_slot = {
            e["slot"]: e
            for e in existing
            if isinstance(e.get("slot"), int) and not isinstance(e.get("slot"), bool) and 1 <= e["slot"] <= _UI_STATE_MAX
        }
        by_slot[slot] = entry
        out_doc = {"schema": "df.ui_states/1", "states": [by_slot[k] for k in sorted(by_slot)]}
        tmp_man = os.path.join(ui_dir, f".ui-states.{os.getpid()}.tmp")
        with open(tmp_man, "w", encoding="utf-8") as f:
            json.dump(out_doc, f, indent=2)
        try:
            os.chmod(tmp_man, 0o644)
        except OSError:
            pass
        os.replace(tmp_man, man_path)
        return slot


def _capture_ui_state_fixture():
    """Capture desktop (1280x720) & mobile (375x812) JPEG into a fixed slot 1..6 under DF_UI_STATE_DIR (no-op if unset)."""
    def _capture(pg, name: str):
        return _capture_ui_state_impl(pg, name)

    return _capture


capture_ui_state = pytest.fixture(name="capture_ui_state")(_capture_ui_state_fixture)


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

    context = _df_browser.new_context(base_url=base_url, extra_http_headers={"X-DF-Test-Id": test_id})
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
            if text.startswith("Failed to load resource: the server responded with a status of 4"):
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
