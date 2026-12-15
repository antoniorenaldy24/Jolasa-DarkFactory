"""V1.3.7 Batch 4 live Docker tests (T16-D1; T18-D1..D3 added in Commit T18a)."""
from __future__ import annotations

import os
import subprocess
import uuid

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _build_health_img(ctx_dir: str, tag: str, body_repr: str) -> None:
    os.makedirs(ctx_dir, exist_ok=True)
    server_py = (
        "import http.server, os\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def log_message(self, *a): pass\n"
        "    def do_GET(self):\n"
        f"        b = {body_repr}\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Length', str(len(b)))\n"
        "        self.end_headers()\n"
        "        self.wfile.write(b)\n"
        "http.server.HTTPServer(('0.0.0.0', int(os.environ.get('PORT', '8080'))), H).serve_forever()\n"
    )
    open(os.path.join(ctx_dir, "srv.py"), "w", encoding="utf-8").write(server_py)
    open(os.path.join(ctx_dir, "Dockerfile"), "w", encoding="utf-8").write(
        "FROM python:3.12-alpine\n"
        "COPY srv.py /srv.py\n"
        "USER 65532:65532\n"
        'CMD ["python3", "/srv.py"]\n'
    )
    subprocess.run(["docker", "build", "--pull=false", "-t", tag, ctx_dir], check=True, capture_output=True)


def test_t16_d1_live_phase_a_strict_vs_legacy_docker(tmp_path):
    """T16-D1 (R->G, Docker): image b'ok' fails strict and passes legacy; image {'status':'ok'} passes strict."""
    uid = uuid.uuid4().hex[:8]
    tag_ok = f"df-t16d1-ok:{uid}"
    tag_json = f"df-t16d1-json:{uid}"
    airgap = os.path.join(REPO_ROOT, "bin", "lib", "airgap.sh")
    run_ids = [f"t16d1-a-{uid}", f"t16d1-b-{uid}", f"t16d1-c-{uid}"]

    try:
        _build_health_img(str(tmp_path / "img_ok"), tag_ok, "b'ok'")
        _build_health_img(str(tmp_path / "img_json"), tag_json, "b'{\"status\":\"ok\"}'")

        env_strict = dict(os.environ, DF_HEALTH_REQUIRE_STATUS_OK="1")
        env_legacy = dict(os.environ)
        env_legacy.pop("DF_HEALTH_REQUIRE_STATUS_OK", None)

        # 1. b"ok" with strict=1 -> FAIL
        r1 = subprocess.run(
            [airgap, "phase-a", tag_ok, "http", "/health", run_ids[0], "5"],
            env=env_strict,
            capture_output=True,
            text=True,
        )
        assert r1.returncode != 0, f"expected strict failure on b'ok', got: {r1.stdout + r1.stderr}"
        assert 'http 200 without {"status": "ok"}' in r1.stderr

        # 2. b"ok" without strict -> PASS
        r2 = subprocess.run(
            [airgap, "phase-a", tag_ok, "http", "/health", run_ids[1], "10"],
            env=env_legacy,
            capture_output=True,
            text=True,
        )
        assert r2.returncode == 0, r2.stdout + r2.stderr

        # 3. {"status":"ok"} with strict=1 -> PASS
        r3 = subprocess.run(
            [airgap, "phase-a", tag_json, "http", "/health", run_ids[2], "10"],
            env=env_strict,
            capture_output=True,
            text=True,
        )
        assert r3.returncode == 0, r3.stdout + r3.stderr

        # 4. Zero labeled containers left behind
        for rid in run_ids:
            ps = subprocess.run(
                ["docker", "ps", "-aq", "--filter", f"label=darkfactory.run={rid}"],
                capture_output=True,
                text=True,
                check=True,
            )
            assert ps.stdout.strip() == "", f"stray containers for {rid}: {ps.stdout}"
    finally:
        for rid in run_ids:
            subprocess.run([airgap, "sweep", rid], capture_output=True)
        subprocess.run(["docker", "rmi", "-f", tag_ok, tag_json], capture_output=True)
