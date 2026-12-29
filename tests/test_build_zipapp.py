"""Smoke tests for scripts/build-zipapp.sh (the lean zipapp build).

The real build needs pip and the network, so the test drives the script
through its AWC_ZIPAPP_STAGE seam: a pre-staged directory holding a
miniature adb_wifi_connect package plus every kind of junk the build must
strip (native binaries, __pycache__, *.pyc, bin/ entry scripts, dist-info
with its build-path PII). Runs
offline and finishes in milliseconds.
"""
import os
import subprocess
import sys
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "build-zipapp.sh"


def _stage_with_junk(tmp_path: Path) -> Path:
    stage = tmp_path / "stage"
    pkg = stage / "adb_wifi_connect"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "cli.py").write_text("def run():\n    print('lean zipapp ok')\n")
    # Every category of junk the lean build must strip.
    (stage / "bin").mkdir()
    (stage / "bin" / "awc").write_text("#!/usr/bin/env python3\n")
    (pkg / "_speedups.so").write_bytes(b"\x7fELF")
    (pkg / "_curses.pyd").write_bytes(b"MZ")
    (pkg / "_native.dll").write_bytes(b"MZ")
    (pkg / "loose.pyc").write_bytes(b"\x00")
    pycache = pkg / "__pycache__"
    pycache.mkdir()
    (pycache / "cli.cpython-315.pyc").write_bytes(b"\x00")
    # dist-info from pip --target: carries build metadata, including the
    # local source path in direct_url.json — PII that must never ship.
    dist_info = stage / "adb_wifi_connect-1.0.0.dist-info"
    dist_info.mkdir()
    (dist_info / "direct_url.json").write_text(
        '{"url": "file:///home/tsehla/projects/android/adb-wifi-connect"}'
    )
    (dist_info / "METADATA").write_text("Name: adb-wifi-connect\n")
    return stage


def _snapshot(root: Path) -> dict:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_build_zipapp_does_not_modify_supplied_stage(tmp_path):
    """The AWC_ZIPAPP_STAGE seam promises the directory left untouched —
    the strip may only ever run on a copy of it."""
    stage = _stage_with_junk(tmp_path)
    before = _snapshot(stage)
    out = tmp_path / "awc.pyz"
    res = subprocess.run(
        [str(SCRIPT), str(out)],
        env={**os.environ, "AWC_ZIPAPP_STAGE": str(stage)},
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, res.stderr
    assert out.is_file()

    # The fixture survives byte-for-byte, stripped files included.
    assert (stage / "bin" / "awc").is_file()
    assert (stage / "adb_wifi_connect" / "_speedups.so").is_file()
    assert (stage / "adb_wifi_connect" / "loose.pyc").is_file()
    assert (stage / "adb_wifi_connect" / "__pycache__" / "cli.cpython-315.pyc").is_file()
    assert _snapshot(stage) == before


def test_build_zipapp_strips_junk_and_prints_result(tmp_path):
    assert SCRIPT.is_file(), "scripts/build-zipapp.sh is missing"
    assert os.access(SCRIPT, os.X_OK), "scripts/build-zipapp.sh must be executable"

    stage = _stage_with_junk(tmp_path)
    out = tmp_path / "awc.pyz"
    res = subprocess.run(
        [str(SCRIPT), str(out)],
        env={**os.environ, "AWC_ZIPAPP_STAGE": str(stage)},
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, res.stderr

    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
    assert "__main__.py" in names
    assert "adb_wifi_connect/cli.py" in names
    junk = [
        n for n in names
        if n.startswith("bin/")
        or "/__pycache__/" in "/" + n
        or ".dist-info/" in n
        or n.endswith((".so", ".pyd", ".dll", ".dylib", ".pyc", ".pyo"))
    ]
    assert junk == [], junk

    # No build paths (PII) anywhere in the archive.
    with zipfile.ZipFile(out) as zf:
        for n in names:
            assert b"/home/" not in zf.read(n), n

    # The script prints the output path and its size.
    assert str(out) in res.stdout
    assert f"{out.stat().st_size} bytes" in res.stdout

    # The archive actually runs.
    run = subprocess.run(
        [sys.executable, str(out)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert run.returncode == 0, run.stderr
    assert "lean zipapp ok" in run.stdout
