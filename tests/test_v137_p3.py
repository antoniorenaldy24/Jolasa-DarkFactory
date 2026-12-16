"""V1.3.7 P3: E2E preflight collect-report contract, stage-union active SLA, stub backlog,
Playwright page base_url & 4xx console tolerance, http timeout contract, forward-compatible
& assertion-placement TASK rules, guards .assert_sla() parity, and hermetic test isolation.
Zero mocks on subprocess, Docker, or container JSON outputs."""
import concurrent.futures
import http.client
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ET

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN_LIB = os.path.join(ROOT, "bin", "lib")
if BIN_LIB not in sys.path:
    sys.path.insert(0, BIN_LIB)


def _has_image(tag: str) -> bool:
    return bool(
        shutil.which("docker")
        and subprocess.run(["docker", "image", "inspect", tag], capture_output=True).returncode == 0
    )


def _load_preflight_mod(name: str):
    p = os.path.join(ROOT, "bin", "test-preflight")
    loader = importlib.machinery.SourceFileLoader(name, p)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _git(repo: str, *args: str) -> None:
    env = dict(
        os.environ,
        GIT_AUTHOR_NAME="operator",
        GIT_AUTHOR_EMAIL="operator@factory.local",
        GIT_COMMITTER_NAME="operator",
        GIT_COMMITTER_EMAIL="operator@factory.local",
    )
    subprocess.run(["git", "-C", repo, *args], check=True, env=env, capture_output=True, text=True)


def _write(repo: str, rel: str, text: str) -> str:
    full = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as f:
        f.write(text)
    return full


def _make_preflight_repo(tmp_path, *, stage: int = 1, s1_test_src: str | None = None, s2_test_src: str | None = None):
    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    os.makedirs(repo, exist_ok=True)
    for sub in ("preflight", "logs/events"):
        os.makedirs(os.path.join(state, sub), exist_ok=True)
    shutil.copytree(os.path.join(ROOT, "bin"), os.path.join(repo, "bin"))
    shutil.copytree(os.path.join(ROOT, "verification"), os.path.join(repo, "verification"))
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump(
            {
                "allow_skip_preflight": False,
                "preflight_budget_s": 55,
                "max_reqs_per_wo": 12,
                "turn_budget_s": 1200,
                "craft_review_enabled": False,
            },
            f,
        )
    _write(
        repo,
        "plan/stage-1/ledger.md",
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: 1.0\n"
        "CONCURRENCY_LIMIT: 10\n"
        "SLA_PROBE_PATHS: /records\n"
        'REQ-01 | NEW | Records return 200 | GET /records returns count >= 1 | "records return 200"\n',
    )
    _write(
        repo,
        "plan/stage-1/state.json",
        json.dumps(
            {
                "stage": 1,
                "status": "OPEN",
                "interface": "http",
                "health": "/health",
                "request_limit": 1.0,
                "concurrency_limit": 10,
                "sla_probe_paths": ["/records"],
                "ui_paths": [],
                "baseline_reqs": [],
                "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "PENDING"}},
            },
            indent=2,
        ) + "\n",
    )
    if s1_test_src is not None:
        _write(repo, "verification/stage-1/test_s1.py", s1_test_src)
    if stage >= 2:
        _write(
            repo,
            "plan/stage-2/ledger.md",
            "INTERFACE: http\n"
            "HEALTH: /health\n"
            "REQUEST_LIMIT: 1.0\n"
            "CONCURRENCY_LIMIT: 10\n"
            "SLA_PROBE_PATHS: /records\n"
            'REQ-01 | BASELINE | Records return 200 | GET /records returns count >= 1 | "records return 200"\n'
            'REQ-02 | NEW | Ping returns ok | GET /ping returns status ok | "ping returns ok"\n',
        )
        _write(
            repo,
            "plan/stage-2/state.json",
            json.dumps(
                {
                    "stage": 2,
                    "status": "OPEN",
                    "interface": "http",
                    "health": "/health",
                    "request_limit": 1.0,
                    "concurrency_limit": 10,
                    "sla_probe_paths": ["/records"],
                    "ui_paths": [],
                    "baseline_reqs": ["REQ-01"],
                    "wo": {"WO-01": {"reqs": ["REQ-02"], "status": "PENDING"}},
                },
                indent=2,
            ) + "\n",
        )
        if s2_test_src is not None:
            _write(repo, "verification/stage-2/test_s2.py", s2_test_src)

    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "OPERATOR: seed")
    return repo, state, cfg


_ACTIVE_SLA_S1 = (
    "import pytest\n\n"
    "@pytest.mark.req('REQ-01')\n"
    "@pytest.mark.sla\n"
    "def test_sla_active(http, base_url, concurrent):\n"
    "    r = http.get(base_url + '/records')\n"
    "    assert r.status_code == 200 and r.json().get('count', 0) >= 1\n"
    "    stats = concurrent(4, lambda i: http.get(base_url + '/records'), total=8)\n"
    "    stats.assert_sla()\n"
)

_NON_SLA_S1 = (
    "import pytest\n\n"
    "@pytest.mark.req('REQ-01')\n"
    "def test_records_plain(http, base_url):\n"
    "    r = http.get(base_url + '/records')\n"
    "    assert r.status_code == 200 and r.json().get('count', 0) >= 1\n"
)

_NON_SLA_S2 = (
    "import pytest\n\n"
    "@pytest.mark.req('REQ-02')\n"
    "def test_ping_s2(http, base_url):\n"
    "    r = http.get(base_url + '/ping')\n"
    "    assert r.status_code == 200 and r.json().get('ok') is True\n"
)


# ---------------------------------------------------------------------------
# T-P3-01 [D] R->G: S1 + numeric REQUEST_LIMIT + active @sla -> OK
# ---------------------------------------------------------------------------
def test_t_p3_01_docker_s1_numeric_limit_active_sla_ok(tmp_path, monkeypatch):
    if not _has_image("df-runner:v1"):
        pytest.skip("df-runner:v1 image not available")
    repo, state, cfg = _make_preflight_repo(tmp_path, stage=1, s1_test_src=_ACTIVE_SLA_S1)
    monkeypatch.delenv("DF_SEAT", raising=False)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    tp = _load_preflight_mod("tp_p3_01")
    doc, rc = tp.run_preflight(1, repo=repo, config_path=cfg)
    assert rc == 0 and doc["status"] == "OK", doc
    assert doc["reasons"] == [], doc
    assert doc["selected_count"] == 1 and doc["executed_a"] == 1 and doc["executed_b"] == 1, doc


# ---------------------------------------------------------------------------
# T-P3-02 [D] G->G: S1 + numeric REQUEST_LIMIT without @sla -> REFUSE
# ---------------------------------------------------------------------------
def test_t_p3_02_docker_s1_no_sla_refuse(tmp_path, monkeypatch):
    if not _has_image("df-runner:v1"):
        pytest.skip("df-runner:v1 image not available")
    repo, state, cfg = _make_preflight_repo(tmp_path, stage=1, s1_test_src=_NON_SLA_S1)
    monkeypatch.delenv("DF_SEAT", raising=False)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    tp = _load_preflight_mod("tp_p3_02")
    doc, rc = tp.run_preflight(1, repo=repo, config_path=cfg)
    assert rc == 1 and doc["status"] == "REFUSE", doc
    assert any(r.startswith("REQUEST_LIMIT declared") for r in doc["reasons"]), doc


# ---------------------------------------------------------------------------
# T-P3-03 [D] R->G: S1 indirect previous_base_url fixture -> exact REFUSE
# ---------------------------------------------------------------------------
def test_t_p3_03_docker_s1_indirect_previous_base_url_refuse(tmp_path, monkeypatch):
    if not _has_image("df-runner:v1"):
        pytest.skip("df-runner:v1 image not available")
    src = (
        _ACTIVE_SLA_S1
        + "\n@pytest.fixture\n"
        "def prev_wrap(previous_base_url):\n"
        "    return previous_base_url\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_indirect_prev(http, prev_wrap):\n"
        "    r = http.get(prev_wrap + '/records')\n"
        "    assert r.status_code == 200 and r.json().get('count', 0) >= 1\n"
    )
    repo, state, cfg = _make_preflight_repo(tmp_path, stage=1, s1_test_src=src)
    monkeypatch.delenv("DF_SEAT", raising=False)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    tp = _load_preflight_mod("tp_p3_03")
    doc, rc = tp.run_preflight(1, repo=repo, config_path=cfg)
    assert rc == 1 and doc["status"] == "REFUSE", doc
    assert "previous_base_url is only available from stage 2" in doc["reasons"], doc
    assert not any(r.startswith("REQUEST_LIMIT declared") for r in doc["reasons"]), doc


# ---------------------------------------------------------------------------
# T-P3-04 [D] G->G: S1 skipped @sla -> preflight REFUSE & engine False (consistency)
# ---------------------------------------------------------------------------
def test_t_p3_04_docker_s1_skipped_sla_consistent_refuse(tmp_path, monkeypatch):
    if not _has_image("df-runner:v1"):
        pytest.skip("df-runner:v1 image not available")
    from dfturn import engine

    src = (
        _NON_SLA_S1
        + "\n@pytest.mark.req('REQ-01')\n"
        "@pytest.mark.sla\n"
        "@pytest.mark.skip(reason='temporarily disabled')\n"
        "def test_sla_skipped(http, base_url, concurrent):\n"
        "    stats = concurrent(4, lambda i: http.get(base_url + '/records'), total=8)\n"
        "    stats.assert_sla()\n"
    )
    repo, state, cfg = _make_preflight_repo(tmp_path, stage=1, s1_test_src=src)
    monkeypatch.delenv("DF_SEAT", raising=False)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    tp = _load_preflight_mod("tp_p3_04")
    doc, rc = tp.run_preflight(1, repo=repo, config_path=cfg)
    assert rc == 1 and doc["status"] == "REFUSE", doc
    assert any(r.startswith("REQUEST_LIMIT declared") for r in doc["reasons"]), doc
    assert engine.has_active_sla_test({"verification/stage-1/test_s1.py": src}) is False


# ---------------------------------------------------------------------------
# T-P3-05 [D] R->G: S2 with active @sla only in stage-1 HEAD -> OK
# ---------------------------------------------------------------------------
def test_t_p3_05_docker_s2_sla_inherited_from_s1_head_ok(tmp_path, monkeypatch):
    if not _has_image("df-runner:v1"):
        pytest.skip("df-runner:v1 image not available")
    repo, state, cfg = _make_preflight_repo(
        tmp_path, stage=2, s1_test_src=_ACTIVE_SLA_S1, s2_test_src=_NON_SLA_S2
    )
    monkeypatch.delenv("DF_SEAT", raising=False)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    tp = _load_preflight_mod("tp_p3_05")
    doc, rc = tp.run_preflight(2, repo=repo, config_path=cfg)
    assert rc == 0 and doc["status"] == "OK", doc
    assert doc["reasons"] == [], doc


# ---------------------------------------------------------------------------
# T-P3-06 [D] G->G: S2 with no @sla anywhere -> REFUSE
# ---------------------------------------------------------------------------
def test_t_p3_06_docker_s2_no_sla_anywhere_refuse(tmp_path, monkeypatch):
    if not _has_image("df-runner:v1"):
        pytest.skip("df-runner:v1 image not available")
    repo, state, cfg = _make_preflight_repo(
        tmp_path, stage=2, s1_test_src=_NON_SLA_S1, s2_test_src=_NON_SLA_S2
    )
    monkeypatch.delenv("DF_SEAT", raising=False)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    tp = _load_preflight_mod("tp_p3_06")
    doc, rc = tp.run_preflight(2, repo=repo, config_path=cfg)
    assert rc == 1 and doc["status"] == "REFUSE", doc
    assert any(r.startswith("REQUEST_LIMIT declared") for r in doc["reasons"]), doc


# ---------------------------------------------------------------------------
# T-P3-07 [R] R->G: 50 threads x 300 reqs on start_stub_server(200) & _start_stub(200)
# ---------------------------------------------------------------------------
def test_t_p3_07_stub_backlog_50_threads_300_requests_fast():
    tp = _load_preflight_mod("tp_p3_07")

    drv_ns: dict = {"__name__": "_pf_drv_probe"}
    exec(compile(tp._CONTAINER_DRIVER_SRC, "<_CONTAINER_DRIVER_SRC>", "exec"), drv_ns)

    def _drive(port: int) -> tuple[float, int, int]:
        n_threads = 50
        total = 300
        barrier = threading.Barrier(n_threads)
        lats: list[float] = []
        errs = [0]
        lock = threading.Lock()

        def worker(k: int) -> None:
            barrier.wait(timeout=10.0)
            for _ in range(k, total, n_threads):
                t0 = time.monotonic()
                try:
                    con = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
                    con.request("GET", "/records", headers={"Connection": "close"})
                    resp = con.getresponse()
                    resp.read()
                    code = resp.status
                    con.close()
                    dt = time.monotonic() - t0
                    with lock:
                        if code != 200:
                            errs[0] += 1
                        else:
                            lats.append(dt)
                except Exception:
                    with lock:
                        errs[0] += 1

        with concurrent.futures.ThreadPoolExecutor(max_workers=n_threads) as pool:
            futs = [pool.submit(worker, k) for k in range(n_threads)]
            for f in futs:
                f.result()
        return max(lats) if lats else 99.0, sum(1 for x in lats if x > 1.0), errs[0]

    srv_h, _ = tp.start_stub_server(200)
    try:
        assert srv_h.request_queue_size >= 128
        max_h, over_h, err_h = _drive(srv_h.server_address[1])
    finally:
        srv_h.shutdown()
        srv_h.server_close()
    assert err_h == 0 and over_h == 0 and max_h < 0.5, (max_h, over_h, err_h)

    srv_c, port_c = drv_ns["_start_stub"](200)
    try:
        assert srv_c.request_queue_size >= 128
        max_c, over_c, err_c = _drive(port_c)
    finally:
        srv_c.shutdown()
        srv_c.server_close()
    assert err_c == 0 and over_c == 0 and max_c < 0.5, (max_c, over_c, err_c)


# ---------------------------------------------------------------------------
# T-P3-08 [R] R->G: real pytest --collect-only -p df_req emits sla_items & previous_base_url_items
# ---------------------------------------------------------------------------
def test_t_p3_08_df_req_collect_report_emits_sla_and_previous_base_url(tmp_path):
    tdir = tmp_path / "t"
    tdir.mkdir()
    (tdir / "test_collect.py").write_text(
        "import pytest\n\n"
        "@pytest.fixture\n"
        "def prev_alias(previous_base_url):\n"
        "    return previous_base_url\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "@pytest.mark.sla\n"
        "def test_marked_sla():\n"
        "    assert 1 == 1\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_uses_prev(prev_alias):\n"
        "    assert prev_alias\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_plain():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    rep = tmp_path / "collect-report.json"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    vlib = os.path.join(ROOT, "verification", "lib")
    py_parts = [vlib]
    if env.get("PYTHONPATH"):
        py_parts.append(env["PYTHONPATH"])
    if importlib.util.find_spec("requests") is None:
        stub_dir = tmp_path / "stubs"
        stub_dir.mkdir()
        (stub_dir / "requests.py").write_text(
            "class Session:\n"
            "    def __init__(self):\n"
            "        self.headers = {}\n"
            "    def request(self, method, url, **kwargs):\n"
            "        return None\n"
            "    def close(self):\n"
            "        pass\n",
            encoding="utf-8",
        )
        py_parts.append(str(stub_dir))
    env["PYTHONPATH"] = os.pathsep.join(py_parts)
    r = subprocess.run(
        [
            sys.executable, "-B", "-m", "pytest",
            str(tdir),
            "--collect-only",
            "--import-mode=importlib",
            "-p", "df_req",
            "-p", "no:cacheprovider",
            f"--df-req-report={rep}",
            "-q",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    doc = json.loads(rep.read_text(encoding="utf-8"))
    assert "sla_items" in doc and "previous_base_url_items" in doc, doc
    assert [n.split("::")[-1] for n in doc["sla_items"]] == ["test_marked_sla"], doc
    assert [n.split("::")[-1] for n in doc["previous_base_url_items"]] == ["test_uses_prev"], doc


# ---------------------------------------------------------------------------
# T-P3-09 [D] R->G: Docker df-runner:v1 page fixture base_url & 4xx vs 5xx / JS error
# ---------------------------------------------------------------------------
def test_t_p3_09_docker_page_base_url_and_console_4xx_vs_5xx_js_error(tmp_path):
    if not (_has_image("df-runner:v1") and _has_image("python:3.12-alpine")):
        pytest.skip("df-runner:v1 or python:3.12-alpine image not available")
    tag = f"p3t09-{uuid.uuid4().hex[:8]}"
    net = f"df-net-{tag}"
    sut = f"df-sut-{tag}"
    srv_dir = tmp_path / "srv"
    tdir = tmp_path / "tests"
    odir = tmp_path / "out"
    srv_dir.mkdir()
    tdir.mkdir()
    odir.mkdir()
    os.chmod(odir, 0o777)

    (srv_dir / "app.py").write_text(
        "import http.server, json\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def log_message(self, *a): pass\n"
        "    def _send(self, code, ct, body):\n"
        "        b = body.encode('utf-8')\n"
        "        self.send_response(code)\n"
        "        self.send_header('Content-Type', ct)\n"
        "        self.send_header('Content-Length', str(len(b)))\n"
        "        self.end_headers()\n"
        "        self.wfile.write(b)\n"
        "    def do_GET(self):\n"
        "        if self.path == '/p':\n"
        "            self._send(200, 'text/html', '<!doctype html><html><body><div data-testid=\"ok\">ready</div></body></html>')\n"
        "        elif self.path == '/err401':\n"
        "            html = (\n"
        "                '<!doctype html><html><body><div data-testid=\"msg\"></div><script>'\n"
        "                'fetch(\"/api401\").then(r=>{document.querySelector(\"[data-testid=msg]\").textContent=\"status-\"+r.status;});'\n"
        "                '</script></body></html>'\n"
        "            )\n"
        "            self._send(200, 'text/html', html)\n"
        "        elif self.path == '/api401':\n"
        "            self._send(401, 'application/json', '{\"error\":\"unauthorized\"}')\n"
        "        elif self.path == '/jserr':\n"
        "            self._send(200, 'text/html', '<!doctype html><html><body><script>throw new Error(\"boom_js\");</script></body></html>')\n"
        "        elif self.path == '/err500':\n"
        "            html = (\n"
        "                '<!doctype html><html><body><div data-testid=\"m5\"></div><script>'\n"
        "                'fetch(\"/api500\").then(r=>{document.querySelector(\"[data-testid=m5]\").textContent=\"s\"+r.status;});'\n"
        "                '</script></body></html>'\n"
        "            )\n"
        "            self._send(200, 'text/html', html)\n"
        "        elif self.path == '/api500':\n"
        "            self._send(500, 'application/json', '{\"error\":\"internal\"}')\n"
        "        else:\n"
        "            self._send(404, 'application/json', '{}')\n"
        "http.server.ThreadingHTTPServer(('0.0.0.0', 8080), H).serve_forever()\n",
        encoding="utf-8",
    )
    (tdir / "test_ui.py").write_text(
        "import pytest\n"
        "from playwright.sync_api import expect\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_relative_goto(page):\n"
        "    page.goto('/p')\n"
        "    expect(page.locator('[data-testid=\"ok\"]')).to_have_text('ready')\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_401_allowed(page):\n"
        "    page.goto('/err401')\n"
        "    expect(page.locator('[data-testid=\"msg\"]')).to_have_text('status-401')\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_js_error_fails(page):\n"
        "    page.goto('/jserr')\n"
        "    assert page.url.endswith('/jserr')\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_500_console_fails(page):\n"
        "    page.goto('/err500')\n"
        "    expect(page.locator('[data-testid=\"m5\"]')).to_have_text('s500')\n",
        encoding="utf-8",
    )

    try:
        subprocess.run(["docker", "network", "create", "--internal", net], check=True, capture_output=True)
        subprocess.run(
            [
                "docker", "run", "-d", "--name", sut, "--label", f"darkfactory.run={tag}",
                "--network", net, "--network-alias", "sut",
                "-v", f"{srv_dir}:/app:ro",
                "python:3.12-alpine", "python3", "-B", "/app/app.py",
            ],
            check=True,
            capture_output=True,
        )
        time.sleep(0.5)
        r = subprocess.run(
            [
                "docker", "run", "--rm", "--label", f"darkfactory.run={tag}",
                "--network", net,
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "-v", f"{tdir}:/work/verification/stage-1:ro",
                "-v", f"{os.path.join(ROOT, 'verification', 'lib', 'df_req.py')}:/df-plugins/df_req.py:ro",
                "-v", f"{odir}:/df-out",
                "-e", "DF_BASE_URL=http://sut:8080",
                "-e", "PYTHONPATH=/df-plugins",
                "-e", "PYTHONDONTWRITEBYTECODE=1",
                "df-runner:v1",
                "/work/verification/stage-1",
                "-p", "df_req", "-p", "no:cacheprovider",
                "--junitxml=/df-out/junit.xml", "-q",
            ],
            capture_output=True,
            text=True,
            timeout=90,
        )
        xml_p = odir / "junit.xml"
        assert xml_p.is_file(), r.stdout + r.stderr
        root = ET.fromstring(xml_p.read_text(encoding="utf-8"))
        by_name: dict[str, tuple[str, str]] = {}
        for tc in root.iter("testcase"):
            name = tc.attrib["name"]
            fail = tc.find("failure")
            err = tc.find("error")
            if fail is not None:
                by_name[name] = ("failed", (fail.attrib.get("message") or "") + " " + (fail.text or ""))
            elif err is not None:
                by_name[name] = ("error", (err.attrib.get("message") or "") + " " + (err.text or ""))
            else:
                by_name[name] = ("passed", "")
        assert by_name["test_relative_goto"][0] == "passed", by_name
        assert by_name["test_401_allowed"][0] == "passed", by_name
        assert by_name["test_js_error_fails"][0] in ("failed", "error") and "PAGE_ERROR" in by_name["test_js_error_fails"][1], by_name
        assert by_name["test_500_console_fails"][0] in ("failed", "error") and "CONSOLE_ERROR" in by_name["test_500_console_fails"][1], by_name
    finally:
        subprocess.run(["docker", "rm", "-f", sut], capture_output=True)
        subprocess.run(["docker", "network", "rm", net], capture_output=True)


# ---------------------------------------------------------------------------
# T-P3-10 [D] R->G: DF_REQUEST_LIMIT=1.0 timeout behavior + TASK explicit timeout text
# ---------------------------------------------------------------------------
def test_t_p3_10_docker_http_timeout_behavior_and_fixture_contract_text(tmp_path):
    if not (_has_image("df-runner:v1") and _has_image("python:3.12-alpine")):
        pytest.skip("df-runner:v1 or python:3.12-alpine image not available")
    from dfturn import engine

    assert "Pass timeout=<seconds> explicitly" in engine.FIXTURE_CONTRACT

    tag = f"p3t10-{uuid.uuid4().hex[:8]}"
    net = f"df-net-{tag}"
    sut = f"df-sut-{tag}"
    srv_dir = tmp_path / "srv"
    tdir = tmp_path / "tests"
    srv_dir.mkdir()
    tdir.mkdir()

    (srv_dir / "app.py").write_text(
        "import http.server, time\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def log_message(self, *a): pass\n"
        "    def do_POST(self):\n"
        "        cl = int(self.headers.get('Content-Length') or '0')\n"
        "        if cl: self.rfile.read(cl)\n"
        "        time.sleep(1.5)\n"
        "        b = b'{\"ok\":true}'\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Type', 'application/json')\n"
        "        self.send_header('Content-Length', str(len(b)))\n"
        "        self.end_headers()\n"
        "        self.wfile.write(b)\n"
        "http.server.ThreadingHTTPServer(('0.0.0.0', 8080), H).serve_forever()\n",
        encoding="utf-8",
    )
    (tdir / "test_tmo.py").write_text(
        "import pytest, requests\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_default_times_out_at_1s(http, base_url):\n"
        "    with pytest.raises(requests.exceptions.ReadTimeout):\n"
        "        http.post(base_url + '/slow', json={'a': 1})\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_explicit_timeout_10_passes(http, base_url):\n"
        "    r = http.post(base_url + '/slow', json={'a': 1}, timeout=10)\n"
        "    assert r.status_code == 200 and r.json()['ok'] is True\n",
        encoding="utf-8",
    )

    try:
        subprocess.run(["docker", "network", "create", "--internal", net], check=True, capture_output=True)
        subprocess.run(
            [
                "docker", "run", "-d", "--name", sut, "--label", f"darkfactory.run={tag}",
                "--network", net, "--network-alias", "sut",
                "-v", f"{srv_dir}:/app:ro",
                "python:3.12-alpine", "python3", "-B", "/app/app.py",
            ],
            check=True,
            capture_output=True,
        )
        time.sleep(0.5)
        r = subprocess.run(
            [
                "docker", "run", "--rm", "--label", f"darkfactory.run={tag}",
                "--network", net,
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "-v", f"{tdir}:/work/verification/stage-1:ro",
                "-v", f"{os.path.join(ROOT, 'verification', 'lib', 'df_req.py')}:/df-plugins/df_req.py:ro",
                "-e", "DF_BASE_URL=http://sut:8080",
                "-e", "DF_REQUEST_LIMIT=1.0",
                "-e", "DF_SLA_LIMIT=1.0",
                "-e", "PYTHONPATH=/df-plugins",
                "-e", "PYTHONDONTWRITEBYTECODE=1",
                "df-runner:v1",
                "/work/verification/stage-1",
                "-p", "df_req", "-p", "no:cacheprovider",
                "-q",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        assert "2 passed" in r.stdout, r.stdout
    finally:
        subprocess.run(["docker", "rm", "-f", sut], capture_output=True)
        subprocess.run(["docker", "network", "rm", net], capture_output=True)


# ---------------------------------------------------------------------------
# T-P3-11 [U] R->G: 70-REQ WRITE_TESTS & TESTS.r1 WORK block keeps rules & Exempt REQs visible
# ---------------------------------------------------------------------------
def test_t_p3_11_write_tests_70_req_work_block_rules_and_exempt_visible(tmp_path, monkeypatch):
    from dfturn import engine

    repo = str(tmp_path / "repo")
    os.makedirs(repo)
    req_lines = [
        f'REQ-{i:02d} | NEW | Observable rule number {i:02d} describing exact status code, payload fields, and error handling behavior across boundaries | Exercise endpoint {i:02d} with valid and malformed inputs and verify response fields | "Normative quote {i:02d} requiring strict contract behavior."'
        for i in range(1, 71)
    ]
    _write(
        repo,
        "plan/stage-1/ledger.md",
        "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: 1.0\nCONCURRENCY_LIMIT: 50\nSLA_PROBE_PATHS: /records\n"
        + "\n".join(req_lines) + "\n",
    )
    _write(repo, "review/VERDICT.md", "V" * 1500 + "\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "OPERATOR: seed")

    st = {
        "stage": 1, "status": "OPEN", "interface": "http", "health": "/health",
        "request_limit": 1.0, "concurrency_limit": 50, "sla_probe_paths": ["/records"],
        "ui_paths": [], "baseline_reqs": [], "retest_reqs": [],
        "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "PENDING"}},
    }
    task1, next1 = engine._build_task_block(repo, "WRITE_TESTS", 1, st, "TESTS", 1, {})
    work1 = engine._format_work("WRITE_TESTS", 1, "TESTS", 1, task1, next1)
    assert "Forward-compatible assertion rule" in work1, work1
    assert "Assertion placement rule" in work1, work1
    assert "Exempt REQs (rewrite allowed)" in work1, work1

    st_r1 = dict(st, retest_reqs=["REQ-19"])
    task_r1, next_r1 = engine._build_task_block(repo, "WRITE_TESTS", 1, st_r1, "TESTS.r1", 1, {})
    work_r1 = engine._format_work("WRITE_TESTS", 1, "TESTS.r1", 1, task_r1, next_r1)
    assert "Exempt REQs (rewrite allowed): REQ-19" in work_r1, work_r1

    # Also verify DISPATCH with 320-line spec still fits read plan cleanly with K-2e WO-01 rule
    big_spec = "\n".join(f"## Section {k}\n" + "\n".join(f"Line {k}.{j} rule text." for j in range(25)) for k in range(1, 13))
    _write(repo, "plan/stage-1/dispatch.md", big_spec + "\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "OPERATOR: big spec")
    t_disp, next_d = engine._build_task_block(repo, "DISPATCH", 1, None, "PLAN", 1, {"dispatch_body": big_spec})
    assert "WO-01 rule:" in t_disp and len(t_disp) <= 3400, len(t_disp)
    assert "offset=1 limit=" in t_disp and "[truncated" not in engine._format_work("DISPATCH", 1, "PLAN", 1, t_disp, next_d)


# ---------------------------------------------------------------------------
# T-P3-11b [U] R->G (at 8fcf50d): realistic S2 (9 prior test files, 2+ assumptions, 70 REQs, 1500-char VERDICT)
# keeps Exempt REQs, Retest context, review/VERDICT.md, and K-2c/d rules visible in S2 TESTS & TESTS.r1 (WEAK_TESTS)
# ---------------------------------------------------------------------------
def test_t_p3_11b_stage2_realistic_size_exempt_and_verdict_visible(tmp_path):
    from dfturn import engine

    repo = str(tmp_path / "repo_s2")
    os.makedirs(repo)
    for k in range(1, 9):
        _write(repo, f"verification/stage-1/test_wo{k:02d}.py", f"import pytest\n@pytest.mark.req('REQ-{k:02d}')\ndef test_w{k}():\n    assert 1 == 1\n")
    _write(repo, "verification/stage-1/test_sla.py", "import pytest\n@pytest.mark.req('REQ-70')\n@pytest.mark.sla\ndef test_sla():\n    assert 1 == 1\n")
    assumps = [
        "ASSUMPTION-01: Error message strings are human-readable text; callers assert status code and code key rather than exact phrasing.",
        "ASSUMPTION-02: Rotation endpoints echo the caller selector and day without repeating secret values in any response field.",
        "ASSUMPTION-UI-01: Primary status container renders plain integer counters and hides detail rows before initial load succeeds.",
    ]
    req_lines = [
        f'REQ-{i:02d} | {"CHANGED" if i in (10, 19) else "NEW"} | Observable rule number {i:02d} describing exact status code, payload fields, pagination order, and error handling behavior across boundaries | Exercise endpoint {i:02d} with valid and malformed inputs and verify response fields | "Normative quote {i:02d} requiring strict contract behavior."'
        for i in range(1, 71)
    ]
    _write(
        repo,
        "plan/stage-2/ledger.md",
        "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: 1.0\nCONCURRENCY_LIMIT: 50\nSLA_PROBE_PATHS: /records\n"
        + "\n".join(assumps) + "\n"
        + "\n".join(req_lines) + "\n",
    )
    verdict_body = (
        "---\naction: WEAK_TESTS\n---\n\n## DEFECTS\n\n"
        "1. WEAK_TESTS_MARKER_M2: mutant M2 survived on WO-02; strengthen assertions on response fields.\n"
        + ("Detail line explaining mutant behavior and missing assertions. " * 24)
    )
    assert len(verdict_body) >= 1500
    _write(repo, "review/VERDICT.md", verdict_body + "\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "OPERATOR: seed s2 realistic")

    st_s2 = {
        "stage": 2, "status": "OPEN", "interface": "http", "health": "/health",
        "request_limit": 1.0, "concurrency_limit": 50, "sla_probe_paths": ["/records"],
        "ui_paths": [], "baseline_reqs": ["REQ-01"], "changed_reqs": ["REQ-10", "REQ-19"],
        "retest_reqs": [],
        "wo": {"WO-01": {"reqs": ["REQ-10", "REQ-19"], "status": "PENDING"}},
    }
    task_s2, next_s2 = engine._build_task_block(repo, "WRITE_TESTS", 2, st_s2, "TESTS", 1, {})
    work_s2 = engine._format_work("WRITE_TESTS", 2, "TESTS", 1, task_s2, next_s2)
    assert "Exempt REQs (rewrite allowed): REQ-10, REQ-19" in work_s2, work_s2
    assert "Forward-compatible assertion rule" in work_s2, work_s2
    assert "Assertion placement rule" in work_s2, work_s2

    # S2 TESTS.r1 (WEAK_TESTS retest: no test_defect_pending_verify, context lives in review/VERDICT.md)
    st_r1 = dict(st_s2, retest_reqs=["REQ-19"])
    task_r1, next_r1 = engine._build_task_block(repo, "WRITE_TESTS", 2, st_r1, "TESTS.r1", 1, {})
    work_r1 = engine._format_work("WRITE_TESTS", 2, "TESTS.r1", 1, task_r1, next_r1)
    assert "Exempt REQs (rewrite allowed): REQ-10, REQ-19" in work_r1, work_r1
    assert "Retest context: read review/VERDICT.md in full before editing tests." in work_r1, work_r1
    assert "WEAK_TESTS_MARKER_M2" in work_r1, work_r1
    assert "Forward-compatible assertion rule" in work_r1, work_r1
    assert "Assertion placement rule" in work_r1, work_r1


# ---------------------------------------------------------------------------
# T-P3-12 [U] G->G: engine.sla_union_sources exact union & S2 cmd_commit inherits S1 SLA
# ---------------------------------------------------------------------------
def test_t_p3_12_sla_union_sources_and_s2_commit_inherits_s1_sla(tmp_path, monkeypatch):
    from dfturn import engine

    repo, state, cfg = _make_preflight_repo(
        tmp_path, stage=2, s1_test_src=_ACTIVE_SLA_S1, s2_test_src=_NON_SLA_S2
    )
    wt_py = {"verification/stage-2/test_s2.py": _NON_SLA_S2}
    union = engine.sla_union_sources(repo, 2, wt_py)
    assert set(union.keys()) == {
        "verification/stage-1/test_s1.py",
        "verification/stage-2/test_s2.py",
    }, union.keys()
    assert union["verification/stage-1/test_s1.py"] == _ACTIVE_SLA_S1
    assert union["verification/stage-2/test_s2.py"] == _NON_SLA_S2
    assert engine.has_active_sla_test(union) is True

    # Verify cmd_commit for Stage 2 WRITE_TESTS passes SLA rule when @sla lives only in stage-1 HEAD
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_SEAT", "gate-verifier")
    monkeypatch.setattr(engine, "HOST_CONFIG_PATH", cfg)

    wt_files = engine._read_worktree_files(repo, "verification/stage-2/")
    from dfturn import protocol
    tests_sha = protocol.hash_file_map(wt_files)
    pf_dir = os.path.join(state, "preflight")
    os.makedirs(pf_dir, exist_ok=True)
    with open(os.path.join(pf_dir, "stage-2-tests.json"), "w", encoding="utf-8") as f:
        json.dump({"stage": 2, "status": "OK", "tests_sha": tests_sha}, f)
    turn_dir = os.path.join(state, "turn")
    os.makedirs(turn_dir, exist_ok=True)
    with open(os.path.join(turn_dir, "gate-verifier.json"), "w", encoding="utf-8") as f:
        json.dump(
            {
                "mode": "WORK",
                "case": "WRITE_TESTS",
                "key": "S2/TESTS/A1/WRITE_TESTS",
                "stage": 2,
                "wo": "TESTS",
                "attempt": 1,
                "in_tag": "L",
            },
            f,
        )
    out, rc = engine.cmd_commit([])
    assert rc == 0 and "OUTCOME: SEND" in out and "SLA_TEST_MISSING" not in out, (rc, out)


# ---------------------------------------------------------------------------
# T-P3-13 [U] R->G: guards.test_inventory counts .assert_sla() as 1 effective assert; helper-only = 0
# ---------------------------------------------------------------------------
def test_t_p3_13_guards_assert_sla_counted_and_helper_only_zero():
    g_path = os.path.join(ROOT, "bin", "lib", "dfref", "guards.py")
    g_spec = importlib.util.spec_from_file_location("bin_dfref_guards_p3_13", g_path)
    guards = importlib.util.module_from_spec(g_spec)
    g_spec.loader.exec_module(guards)

    src = (
        "import pytest\n\n"
        "def _check(v):\n"
        "    assert v == 200\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "@pytest.mark.sla\n"
        "def test_pure_assert_sla(concurrent, http, base_url):\n"
        "    res = concurrent(4, lambda i: http.get(base_url + '/records'), total=8)\n"
        "    res.assert_sla()\n\n"
        "@pytest.mark.req('REQ-02')\n"
        "def test_helper_only(http, base_url):\n"
        "    _check(http.get(base_url + '/records').status_code)\n"
    )
    inv, errs = guards.test_inventory({"verification/stage-1/test_x.py": src})
    assert errs == [], errs
    assert inv["verification/stage-1/test_x.py::test_pure_assert_sla"][1] == 1, inv
    assert inv["verification/stage-1/test_x.py::test_helper_only"][1] == 0, inv


# ---------------------------------------------------------------------------
# T-P3-14 [R] R->G (on host with auth.json): factory-ctl budget-check is hermetic (key_source=none)
# ---------------------------------------------------------------------------
def test_t_p3_14_budget_check_subprocess_hermetic_no_host_auth(tmp_path):
    host_dir = tmp_path / "host"
    state_dir = tmp_path / "state"
    host_dir.mkdir()
    state_dir.mkdir()
    (host_dir / "seats.env").write_text("# empty seats env\n", encoding="utf-8")
    (host_dir / "config.json").write_text(json.dumps({"min_budget_usd": 30}) + "\n", encoding="utf-8")

    env = dict(os.environ)
    env.pop("OPENROUTER_API_KEY", None)
    env.pop("DF_SEAT", None)
    env["DF_HOST_DIR"] = str(host_dir)
    env["DF_STATE"] = str(state_dir)

    r = subprocess.run(
        [os.path.join(ROOT, "host", "factory-ctl"), "budget-check"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    combined = r.stdout + r.stderr
    assert r.returncode != 0, combined
    assert "key_source=none" in combined, combined
    assert "WARN" in combined, combined
