#!/usr/bin/env python3
"""静态检查 evals/runs 下的样例运行目录是否自洽（不联网、不重跑）。

检查项：
  1. 每个运行目录都有 run.json / report.md / report.html / results.jsonl /
     gateway_requests.jsonl 五个文件，且都不为空；
  2. run.json 的 feature_code 是 ops.eval（归集码），exit_code 与 gate.status 自洽
     （0 → PASS，1 → FAIL，2 只允许是运行错误，样例里不应出现）；
  3. 每份 report.html 的 data-diff-card 数量一致且等于 5（5 个维度卡片）；
  4. 运行目录总数 == evals/runs 下 report.html 总数（没有游离在目录外的报告）。

末行固定：RESULT: PASS run_dirs=<n> html=<n> diff_cards=<n> exit_codes_ok=<n>
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ops.evals.safeload import load_run_meta  # noqa: E402

RUNS_DIR = ROOT / "evals" / "runs"
REQUIRED = ("run.json", "report.md", "report.html", "results.jsonl", "gateway_requests.jsonl")
EXPECTED_CARDS = 5


def main() -> int:
    problems: List[str] = []
    if not RUNS_DIR.is_dir():
        print("RESULT: FAIL run_dirs=0 html=0 diff_cards=0 exit_codes_ok=0")
        return 1
    run_dirs = sorted(p for p in RUNS_DIR.iterdir() if p.is_dir())
    html_files = sorted(RUNS_DIR.rglob("report.html"))
    card_counts = set()
    exit_ok = 0
    for path in run_dirs:
        for name in REQUIRED:
            target = path / name
            if not target.is_file():
                problems.append(path.name + ": 缺少 " + name)
            elif target.stat().st_size == 0:
                problems.append(path.name + ": " + name + " 为空")
        if not (path / "run.json").is_file():
            continue
        meta = load_run_meta(path / "run.json")
        if meta.get("run_id") != path.name:
            problems.append(path.name + ": run.json 的 run_id 与目录名不一致")
        if meta.get("feature_code") != "ops.eval":
            problems.append(path.name + ": feature_code 不是 ops.eval")
        gate = meta.get("gate") or {}
        status = str(gate.get("status", ""))
        code = int(meta.get("exit_code", -1))
        expected = 0 if status == "PASS" else 1
        if code != expected:
            problems.append(path.name + ": exit_code=" + str(code) + " 与 gate.status=" + status + " 不自洽")
        else:
            exit_ok += 1
        html_path = path / "report.html"
        if html_path.is_file():
            cards = html_path.read_text(encoding="utf-8").count("data-diff-card")
            card_counts.add(cards)
            if cards != EXPECTED_CARDS:
                problems.append(path.name + ": data-diff-card=" + str(cards) + "（期望 " + str(EXPECTED_CARDS) + "）")
    if len(html_files) != len(run_dirs):
        problems.append("report.html 总数 " + str(len(html_files)) + " 与运行目录数 " + str(len(run_dirs)) + " 不一致")
    cards_total = card_counts.pop() if len(card_counts) == 1 else 0
    run_count = len(run_dirs)
    for item in problems:
        print("  FAIL " + item)
    status = "PASS" if not problems else "FAIL"
    print("")
    print("RESULT: " + status + " run_dirs=" + str(run_count) + " html=" + str(len(html_files))
          + " diff_cards=" + str(cards_total) + " exit_codes_ok=" + str(exit_ok))
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
