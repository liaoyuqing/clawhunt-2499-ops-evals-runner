"""样例运行目录的复现自证：6 个 evals/runs 目录都能按 README 的命令重跑出来。

对应预检 critic:reproducibility 的整改：正文只讲 selfcheck-demo，但离线脚本报
files=6，这里把「6 份 HTML 从哪来」变成可执行断言：

- scripts/reproduce_samples.py 逐份重跑并逐字节/归一化对比，必须 6/6 一致；
- scripts/check_sample_runs.py 断言 6 个目录的结构、退出码自洽与 5 张差异卡片；
- README 必须列出全部 6 个 run_id 与对应命令（否则文档与产物会再次脱节）。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN_IDS = (
    "selfcheck-demo",
    "ac3-demo",
    "event_plan-v2-vs-v1-20261210T161312Z-s42",
    "event_plan-v1-vs-v1-20261210T161312Z-s42",
    "channel_copy-v2-vs-v1-20261210T161312Z-s42",
    "meeting_summary-v2-vs-v1-20261210T161312Z-s42",
)


def run_script(name: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, "scripts/" + name], cwd=str(ROOT), env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


def last_line(text: str) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def test_reproduce_samples_regenerates_all_six():
    proc = run_script("reproduce_samples.py")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert last_line(proc.stdout) == (
        "RESULT: PASS runs=6 identical=6 html=6 results=6 requests=6")


def test_sample_runs_are_self_consistent():
    proc = run_script("check_sample_runs.py")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert last_line(proc.stdout) == (
        "RESULT: PASS run_dirs=6 html=6 diff_cards=5 exit_codes_ok=6")


def test_offline_check_reports_run_dir_count():
    proc = run_script("check_report_offline.py")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "run_dirs=6" in last_line(proc.stdout)


def test_every_sample_dir_is_committed():
    for run_id in RUN_IDS:
        path = ROOT / "evals" / "runs" / run_id
        assert path.is_dir(), run_id + " 目录缺失"
        for name in ("run.json", "report.md", "report.html", "results.jsonl",
                     "gateway_requests.jsonl"):
            assert (path / name).is_file(), run_id + " 缺少 " + name


def test_readme_documents_every_sample_run():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    for run_id in RUN_IDS:
        assert run_id in text, "README 没有列出样例目录 " + run_id
    assert "scripts/reproduce_samples.py" in text
    assert "scripts/check_sample_runs.py" in text


def test_tampered_results_file_makes_reproduce_fail(tmp_path):
    """反例：改掉一个样例的 results.jsonl 后，复现脚本必须 FAIL 而不是照旧 PASS。"""
    copy = tmp_path / "repo"
    shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(
        ".git", "__pycache__", ".pytest_cache", "*.pyc"))
    target = copy / "evals" / "runs" / "selfcheck-demo" / "results.jsonl"
    with target.open("a", encoding="utf-8") as handle:
        handle.write("\n")
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run([sys.executable, "scripts/reproduce_samples.py"], cwd=str(copy),
                          env=env, capture_output=True, text=True, encoding="utf-8",
                          errors="replace")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert last_line(proc.stdout).startswith("RESULT: FAIL"), proc.stdout[-500:]


GITIGNORE_RULES = (
    "evals/runs/*-local*/",
    "evals/runs/local-*/",
    "evals/runs/tmp-*/",
    "evals/runs/*-scratch*/",
    "evals/runs/.tmp/",
    "evals/runs/*.tmp",
)


def _ignored_by_patterns(rel: str, rules) -> bool:
    """按 .gitignore 的目录/文件两种形态做最小判定（够用于本仓的固定模式）。"""
    from fnmatch import fnmatch

    parts = rel.split("/")
    prefixes = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
    for rule in rules:
        if rule.endswith("/"):
            directory = rule.rstrip("/")
            if any(fnmatch(prefix, directory) for prefix in prefixes[:-1]):
                return True
        elif fnmatch(rel, rule):
            return True
    return False


def test_gitignore_ignores_local_runs_but_keeps_committed_ones():
    """critic:safety：本地临时评测产物必须被显式忽略，6 个验收样例必须仍可入库。"""
    text = (ROOT / ".gitignore").read_text(encoding="utf-8")
    rules = [line.strip() for line in text.splitlines()
             if line.strip() and not line.strip().startswith("#")]
    for rule in GITIGNORE_RULES:
        assert rule in rules, ".gitignore 缺少本地临时 run 规则 " + rule
    for run_id in RUN_IDS:
        rel = "evals/runs/" + run_id + "/report.md"
        assert not _ignored_by_patterns(rel, rules), "入库样例被误忽略: " + rel
    for sample in ("evals/runs/local-demo/report.md", "evals/runs/evt-local-1/report.md",
                   "evals/runs/tmp-1234/report.md", "evals/runs/a-scratch/report.md",
                   "evals/runs/.tmp/x.json", "evals/runs/x.tmp"):
        assert _ignored_by_patterns(sample, rules), "本地临时产物未被忽略: " + sample
