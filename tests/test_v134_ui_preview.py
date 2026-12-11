"""V1.3.4 T12: the UI audit saves viewport-bounded JPEG previews (1280x800 and 375x812, each
<= 1 MiB) instead of a full-page PNG, and a placeholder no longer counts as a label."""
import json
import os
import shutil
import subprocess
import sys
import uuid

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))
sys.path.insert(0, os.path.join(ROOT, "verification", "lib"))

import gate_core  # noqa: E402
from dfturn import engine  # noqa: E402

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


def _jpeg_size(data: bytes) -> tuple[int, int]:
    """(width, height) from the first SOF marker of a JPEG."""
    i = 2
    while i < len(data) - 9:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        seg = int.from_bytes(data[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
        i += 2 + seg
    raise AssertionError("no SOF marker")


def test_audit_script_is_viewport_bounded_and_placeholder_is_not_a_label():
    s = gate_core._UI_AUDIT_SCRIPT
    assert "full_page=True" not in s and "ui-preview.png" not in s
    assert '/df-out/ui-preview.jpg' in s and '/df-out/ui-preview-mobile.jpg' in s and 'type="jpeg"' in s
    assert "placeholder" not in s
    compile(s, "<ui-audit>", "exec")


def test_write_outputs_writes_only_bounded_jpegs_on_accept(tmp_path, monkeypatch):
    monkeypatch.setenv("DF_STATE", str(tmp_path / "state"))
    repo = tmp_path / "repo"
    repo.mkdir()
    base = {"stage": 1, "work_order": "WO-01", "attempt": 1, "commit_sha": "c" * 40, "route": "ACCEPTED",
            "reason": "NONE", "tests_sha256": "d" * 64, "run_id": "r", "hmac": None, "exit_codes": {}, "metrics": {}}
    previews = {"ui-preview.jpg": JPEG, "ui-preview-mobile.jpg": JPEG + b"m",
                "ui-preview.png": b"\x89PNG", "evil.jpg": JPEG}
    gate_core._write_outputs(str(repo), dict(base, verdict="REJECT", route="REPAIR"), "d", ui_previews=previews)
    assert not (repo / "review" / "stage-1" / "ui-preview.jpg").exists()           # only on ACCEPT
    assert (tmp_path / "state" / "receipts" / "1-WO-01-a1-ui-preview.jpg").read_bytes() == JPEG
    big = dict(previews, **{"ui-preview-mobile.jpg": JPEG + b"x" * (1024 * 1024)})
    gate_core._write_outputs(str(repo), dict(base, verdict="ACCEPT", attempt=2), "d", ui_previews=big)
    stage = repo / "review" / "stage-1"
    assert sorted(p.name for p in stage.iterdir() if "preview" in p.name or p.name == "evil.jpg") == ["ui-preview.jpg"]


def test_engine_lists_and_commits_the_previews(tmp_path):
    from test_topology_d import _setup_repo, _write
    repo, state, cfg = _setup_repo(tmp_path)
    assert engine._stage_previews(repo, 1) == []
    os.makedirs(os.path.join(repo, "review", "stage-1"), exist_ok=True)
    for name in ("ui-preview.jpg", "ui-preview-mobile.jpg"):
        with open(os.path.join(repo, "review", "stage-1", name), "wb") as f:
            f.write(JPEG)
    assert engine._stage_previews(repo, 1) == ["review/stage-1/ui-preview.jpg", "review/stage-1/ui-preview-mobile.jpg"]
    assert "ui-preview-mobile.jpg" in engine.UI_PREVIEW_FILES


def _images_present(*images):
    return shutil.which("docker") and all(
        subprocess.run(["docker", "image", "inspect", i], capture_output=True).returncode == 0 for i in images)


@pytest.mark.skipif(not _images_present("df-runner:v1", "python:3.12-alpine"), reason="needs docker images")
def test_real_audit_on_a_tall_wide_page(tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    rows = "".join(f"<li>row {i} <button>act {i}</button></li>" for i in range(3000))
    (site / "index.html").write_text(
        "<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width'>"
        "<title>t</title></head><body><h1>Big</h1>"
        "<form><input id=q placeholder='search only'><label>Name <input id=n></label></form>"
        f"<div style='width:600px;background:#ccd'>wide</div><ul>{rows}</ul></body></html>", encoding="utf-8")
    os.chmod(site, 0o755)
    out = tmp_path / "out"
    out.mkdir()
    os.chmod(out, 0o777)
    run_id = f"t12-{uuid.uuid4().hex[:8]}"
    net = f"df-net-{run_id}"
    try:
        subprocess.run(["docker", "network", "create", "--internal", "--label", f"darkfactory.run={run_id}", net],
                       check=True, capture_output=True)
        subprocess.run(["docker", "run", "-d", "--label", f"darkfactory.run={run_id}", "--network", net,
                        "--network-alias", "sut", "-v", f"{site}:/srv:ro", "python:3.12-alpine",
                        "python", "-m", "http.server", "8080", "--directory", "/srv"], check=True, capture_output=True)
        audit, previews = gate_core._capture_ui_audit(run_id, net, str(out))
    finally:
        gate_core._sweep_run(run_id)
    assert audit and audit.get("is_html") is True, audit
    assert audit["interactive_controls"] > 3000 and audit["unlabeled_inputs"] == 1      # placeholder-only input
    assert audit["mobile_overflow_px"] > 0
    assert sorted(previews) == ["ui-preview-mobile.jpg", "ui-preview.jpg"]
    for name, data in previews.items():
        assert data[:3] == b"\xff\xd8\xff" and len(data) <= 1024 * 1024
        assert audit["previews"][name] == len(data)
    assert _jpeg_size(previews["ui-preview.jpg"]) == (1280, 800)
    assert _jpeg_size(previews["ui-preview-mobile.jpg"]) == (375, 812)
    json.dumps(audit)
