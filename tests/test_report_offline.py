"""单文件 HTML 离线自证：报告页无外链、无脚本、样式内联（scripts/check_report_offline.py）。"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "evals" / "runs"
SCRIPT = ROOT / "scripts" / "check_report_offline.py"
FORBIDDEN = ("<script", "<link", "src=", "http://", "https://", "//cdn", "@import", "<iframe")


def run_checker(*paths):
    return subprocess.run([sys.executable, str(SCRIPT)] + [str(item) for item in paths],
                          cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def last_line(completed):
    lines = [item for item in completed.stdout.splitlines() if item.strip()]
    assert lines, completed.stdout + completed.stderr
    return lines[-1]


def test_all_sample_reports_are_offline_single_file():
    completed = run_checker()
    assert completed.returncode == 0, completed.stdout + completed.stderr
    tail = last_line(completed)
    assert tail.startswith("RESULT: PASS run_dirs="), tail
    assert "run_dirs=6" in tail and "files=6" in tail, tail
    assert "external_refs=0" in tail and "scripts=0" in tail, tail
    assert len(sorted(RUNS.glob("*/report.html"))) == 6


def test_each_report_has_one_inline_style_and_no_external_refs():
    for path in sorted(RUNS.glob("*/report.html")):
        html = path.read_text(encoding="utf-8").lower()
        assert html.count("<style") == 1, path.name
        assert html.count("</style>") == 1, path.name
        for token in FORBIDDEN:
            assert token not in html, (path.name, token)


def test_checker_flags_a_report_with_external_script(tmp_path):
    bad = tmp_path / "report.html"
    bad.write_text(
        "<!doctype html><html><head><style>body{}</style></head>"
        '<body><script src="https://example.com/a.js"></script></body></html>' + chr(10),
        encoding="utf-8", newline="\n")
    completed = run_checker(bad)
    assert completed.returncode == 1, completed.stdout
    tail = last_line(completed)
    assert tail.startswith("RESULT: FAIL "), tail
    assert "scripts=1" in tail, tail


def test_checker_flags_a_report_without_inline_style(tmp_path):
    bare = tmp_path / "report.html"
    bare.write_text("<!doctype html><html><body><p>无样式</p></body></html>" + chr(10),
                    encoding="utf-8", newline="\n")
    completed = run_checker(bare)
    assert completed.returncode == 1
    assert "styles_inline=0" in last_line(completed)
