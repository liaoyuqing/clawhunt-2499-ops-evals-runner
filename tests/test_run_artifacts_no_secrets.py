"""样例运行产物无凭据的可复跑扫描（预检 safety 意见）。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "check_run_artifacts_no_secrets.py"


def run_scan(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8",
    )


def last_line(text):
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def test_repo_sample_runs_have_no_secrets():
    proc = run_scan()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert last_line(proc.stdout).startswith("RESULT: PASS"), proc.stdout
    assert "hits=0" in last_line(proc.stdout)


def test_scanner_flags_injected_platform_key(tmp_path):
    (tmp_path / "bad-run").mkdir()
    (tmp_path / "bad-run" / "run.json").write_text(
        '{"note": "cph_0123456789abcdef", "Authorization": "Bearer abcdef0123456789"}',
        encoding="utf-8",
    )
    proc = run_scan("--root", str(tmp_path))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert last_line(proc.stdout).startswith("RESULT: FAIL"), proc.stdout
    assert "platform_key" in proc.stdout
    assert "authorization_header" in proc.stdout
