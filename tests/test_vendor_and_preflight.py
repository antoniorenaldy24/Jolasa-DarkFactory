import importlib.machinery
import importlib.util
import os
import subprocess
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_script(name: str, rel_path: str):
    path = os.path.join(ROOT, rel_path)
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_vendor_fetch_pick_image_supports_tag_digest_and_registry():
    vf = _load_script("df_vendor_fetch_mod", "bin/vendor-fetch")
    imgs = [
        "pythonista:1.0",
        "python@sha256:c5ba3deef00c7758561a0f03c26f44f10589263d40e732b8748e0d1f38f6dd89",
        "docker.io/library/golang@sha256:383395b794dffa5b53012a212365d40c8e37109a626ca30d6151c8348d380b5f",
        "node:22-alpine",
    ]
    assert vf._pick_image(imgs, "python") == imgs[1]
    assert vf._pick_image(imgs, "python:") == imgs[1]
    assert vf._pick_image(imgs, "golang") == imgs[2]
    assert vf._pick_image(imgs, "node") == imgs[3]
    assert vf._pick_image(["pythonista:1.0", "my-node:22"], "python") is None
    assert vf._pick_image(["pythonista:1.0", "my-node:22"], "node") is None


def test_vendor_fetch_extract_pyproject_deps(tmp_path, monkeypatch):
    vf = _load_script("df_vendor_fetch_mod_pyp", "bin/vendor-fetch")
    p1 = tmp_path / "pyproject.toml"
    p1.write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\ndependencies = [\n'
        '  "itsdangerous==2.2.0", # inline comment\n'
        '  "click>=8.1",\n'
        ']\n',
        encoding="utf-8",
    )
    assert vf._extract_pyproject_deps(str(p1)) == ["itsdangerous==2.2.0", "click>=8.1"]
    monkeypatch.setattr(vf, "tomllib", None)
    assert vf._extract_pyproject_deps(str(p1)) == ["itsdangerous==2.2.0", "click>=8.1"]

    p2 = tmp_path / "empty.toml"
    p2.write_text('[project]\nname = "stdlib-only"\nversion = "0.1.0"\ndependencies = []\n', encoding="utf-8")
    assert vf._extract_pyproject_deps(str(p2)) == []


def test_preflight_normalizes_http_method_prefix_in_run_md(tmp_path):
    pf = _load_script("df_preflight_mod", "bin/preflight")
    repo = tmp_path / "repo"
    exported = tmp_path / "export"
    (repo / "plan" / "stage-1").mkdir(parents=True)
    exported.mkdir(parents=True)
    # V1.3.4 T4: the ledger replaces gate.env as the source; RUN.md still fills unspecified values
    (repo / "plan" / "stage-1" / "ledger.md").write_text("INTERFACE: unspecified\nHEALTH: unspecified\n", encoding="utf-8")
    (exported / "RUN.md").write_text("INTERFACE: http\nHEALTH: GET /healthz\n", encoding="utf-8")
    assert pf._resolve_interface_health(str(repo), 1, str(exported)) == ("http", "/healthz")


def test_vendor_fetch_live_digest_pinned_pyproject_and_offline_build(tmp_path):
    digest_img = "python@sha256:c5ba3deef00c7758561a0f03c26f44f10589263d40e732b8748e0d1f38f6dd89"
    repo = tmp_path / "repo"
    stage_dir = repo / "stage-1"
    stage_dir.mkdir(parents=True)
    (stage_dir / "Dockerfile").write_text(
        f"FROM {digest_img}\n"
        "WORKDIR /app\n"
        "COPY vendor/wheels /app/vendor/wheels\n"
        "RUN pip install --no-index --find-links=/app/vendor/wheels itsdangerous\n"
        'CMD ["python3", "-c", "import itsdangerous; print(itsdangerous.__version__)"]\n',
        encoding="utf-8",
    )
    (stage_dir / "pyproject.toml").write_text(
        '[project]\nname = "vf-smoke"\nversion = "0.1.0"\ndependencies = ["itsdangerous==2.2.0"]\n',
        encoding="utf-8",
    )

    env = dict(os.environ, DF_REPO=str(repo), DF_STAGE="1")
    r = subprocess.run([os.path.join(ROOT, "bin", "vendor-fetch")], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    wheels_dir = stage_dir / "vendor" / "wheels"
    wheels = [f for f in os.listdir(wheels_dir) if f.endswith(".whl")]
    assert any("itsdangerous" in w.lower() for w in wheels), wheels
    assert not (stage_dir / "vendor" / ".df-pyproject-reqs.txt").exists()

    tag = f"df-pre:vf-{uuid.uuid4().hex[:8]}"
    try:
        b = subprocess.run(
            ["docker", "build", "--no-cache", "--network", "none", "--pull=false", "-t", tag, str(stage_dir)],
            capture_output=True,
            text=True,
        )
        assert b.returncode == 0, b.stdout + b.stderr
        run_p = subprocess.run(["docker", "run", "--rm", "--network", "none", tag], capture_output=True, text=True)
        assert run_p.returncode == 0, run_p.stdout + run_p.stderr
        assert run_p.stdout.strip() == "2.2.0"
    finally:
        subprocess.run(["docker", "rmi", "-f", tag], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
