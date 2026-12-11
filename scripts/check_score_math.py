#!/usr/bin/env python3
"""从已提交的评分 CSV 复算报告第 3 节的三个维度均分（不联网、不重跑评测）。

口径（与 ops/evals/ratings.merge_ratings 的文档字符串一致）：
  - 每条评分 = 一名评分人对一个 (样例, 维度) 的分数，刻度 0.5；
  - 合并均分的分母 = 评分条数 = 样例数 x 评分人数（20 x 2 = 40），
    分子 = 全部原始分之和，最小刻度 = 0.5 / 40 = 0.0125；
  - 展示值 = 合并均分 round 到 6 位后再格式化为 2 位小数。

本脚本复用 ops/evals/ratings.load_rating_csv / merge_ratings，不另写 CSV 解析；
断言每个维度合并人数 = 20 x 2 = 40，且 3 个展示值与 evals/runs/selfcheck-demo/report.md
第 3 节逐一相等。任一不等即非零退出并打印首个差异行。

末行固定：RESULT: PASS dimensions=3 samples=20 raters=2 scores=40 means=3.55,3.48,3.50 report=match
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ops.evals.ratings import load_rating_csv, merge_ratings  # noqa: E402

SCORERS = ROOT / "evals" / "scorers"
REPORT = ROOT / "evals" / "runs" / "selfcheck-demo" / "report.md"
DIMENSIONS = ("relevance", "completeness", "actionability")
VERSION = "v1"
FUNCTION = "event_plan"
ROW_RE = re.compile(r"^\|\s*(relevance|completeness|actionability)\s*\|([^|]+)\|([^|]+)\|")


def _report_means(path: Path) -> Dict[str, str]:
    """读 report.md 第 3 节：返回 维度 -> 目标列展示值（两列必须相同）。"""
    text = path.read_text(encoding="utf-8")
    found: Dict[str, str] = {}
    for line in text.splitlines():
        match = ROW_RE.match(line)
        if not match:
            continue
        dimension = match.group(1)
        baseline = match.group(2).strip()
        target = match.group(3).strip()
        if baseline != target:
            raise ValueError("report.md 第 3 节 " + dimension + " 两列不一致: "
                             + baseline + " vs " + target)
        found[dimension] = target
    return found


def main() -> int:
    failures: List[str] = []
    tables = [
        load_rating_csv(SCORERS / "rater_a.csv", "rater_a"),
        load_rating_csv(SCORERS / "rater_b.csv", "rater_b"),
    ]
    merged, _ = merge_ratings(tables, VERSION, FUNCTION)
    report_means = _report_means(REPORT)
    shown: List[str] = []
    sample_count = len({sample for (sample, dimension) in merged if dimension in DIMENSIONS})
    for dimension in DIMENSIONS:
        keys = sorted(key for key in merged if key[1] == dimension)
        scores = 0.0
        ratings = 0
        for key in keys:
            item = merged[key]
            scores += sum(item.rater_scores.values())
            ratings += item.rater_count
        if ratings != sample_count * 2:
            failures.append("维度 " + dimension + " 合并人数 " + str(ratings)
                            + " != 样例数 " + str(sample_count) + " x 2")
        mean = scores / ratings if ratings else 0.0
        text = format(round(mean, 6), ".2f")
        shown.append(text)
        actual = report_means.get(dimension)
        if actual is None:
            failures.append("report.md 第 3 节缺少维度 " + dimension)
        elif actual != text:
            failures.append("维度 " + dimension + " 复算 " + text + " != 报告 " + actual)
        print("DIM " + dimension + " samples=" + str(len(keys)) + " ratings=" + str(ratings)
              + " sum=" + format(scores, ".1f") + " mean=" + text + " report=" + str(actual))
    if sample_count != 20:
        failures.append("样例数 " + str(sample_count) + " != 20")
    expected_scores = sample_count * 2
    if expected_scores != 40:
        failures.append("每维度评分条数 " + str(expected_scores) + " != 40")
    if failures:
        for failure in failures:
            print("DIFF " + failure)
        print("RESULT: FAIL dimensions=" + str(len(DIMENSIONS)) + " samples=" + str(sample_count)
              + " raters=" + str(2) + " scores=" + str(expected_scores)
              + " means=" + ",".join(shown) + " report=" + ("mismatch" if report_means else "missing"))
        return 1
    print("RESULT: PASS dimensions=" + str(len(DIMENSIONS)) + " samples=" + str(sample_count)
          + " raters=" + str(2) + " scores=" + str(expected_scores)
          + " means=" + ",".join(shown) + " report=match")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
