#!/usr/bin/env python
"""差异卡排序/截断的可复跑证据（r17）。

预检指出：AC1 的 v1-vs-v1 自检差值恒 0，桩网关下差异卡从未在「非零且量级互异」的
差异上被检验。本脚本不依赖外部模型，分两段：

1. 直接调用 ops.evals.runner.build_diffs，构造 8 个样例、6 个非零且量级互异的差异
   （4.0 / 3.5 / 3.0 / 2.0 / 2.0 / 0.5，另 2 个 0.0），断言：
   - 按差异分降序；
   - 恰取前 5（DIFF_LIMIT）；
   - 并列时按 sample_id 升序（ep-004 在 ep-005 前）；
   - 0 差异样例不进卡片。
2. 用同一批合成评分 CSV 真跑主 CLI（--gateway stub，--template-version v2 --baseline v1），
   从生成的 report.html 里数 data-diff-card 并读「差异分」，断言恰 5 张、分数不递增。

主对比路径仍是 python -m ops.evals run ... --gateway http
（scripts/verify_cli_http_compare.py 单独自证），本脚本只补「有非零差异时选前 5」的排序逻辑。
"""

from __future__ import annotations

import csv
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ops.evals.models import Dataset, Sample  # noqa: E402
from ops.evals.runner import DIFF_LIMIT, build_diffs  # noqa: E402

# 样例 → (v1 分, v2 分)。abs(delta) 依次 4.0 / 3.5 / 3.0 / 2.0 / 2.0 / 0.5 / 0 / 0。
CASES = [
    ("ep-001", 1.0, 5.0),
    ("ep-002", 1.0, 4.5),
    ("ep-003", 2.0, 5.0),
    ("ep-004", 1.0, 3.0),
    ("ep-005", 5.0, 3.0),
    ("ep-006", 3.0, 3.5),
    ("ep-007", 3.0, 3.0),
    ("ep-008", 2.0, 2.0),
]
EXPECTED_ORDER = ["ep-001", "ep-002", "ep-003", "ep-004", "ep-005"]
EXPECTED_SCORES = [4.0, 3.5, 3.0, 2.0, 2.0]


class Failure(Exception):
    pass


def check(condition: bool, label: str) -> None:
    if condition:
        print("[ok] " + label)
    else:
        print("[FAIL] " + label)
        raise Failure(label)


def build_dataset() -> Dataset:
    return Dataset(
        function="event_plan",
        dataset_version="synthetic-ranking",
        dimensions=["relevance"],
        samples=[Sample(id=sample_id, input={"brief": "样例 " + sample_id},
                        expected_points=[], checks={}) for sample_id, _, _ in CASES],
    )


def build_results(side: int) -> list:
    results = []
    for sample_id, left, right in CASES:
        results.append({
            "sample_id": sample_id,
            "scores": {"relevance": left if side == 0 else right},
            "schema_ok": True,
            "checker_errors": [],
            "reference_issues": [],
            "output": {"value": sample_id + "-" + str(side)},
        })
    return results


def write_ratings(path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["sample_id", "template_version", "dimension", "score", "veto", "comment"])
        for sample_id, left, right in CASES:
            writer.writerow([sample_id, "v1", "relevance", left, "0", "ok"])
            writer.writerow([sample_id, "v2", "relevance", right, "0", "ok"])


def run_cli(ratings: Path, out_dir: Path) -> subprocess.CompletedProcess:
    command = [
        sys.executable, "-m", "ops.evals", "run",
        "--function", "event_plan",
        "--template-version", "v2",
        "--baseline", "v1",
        "--gateway", "stub",
        "--seed", "42",
        "--ratings-a", str(ratings),
        "--out", str(out_dir),
        "--run-id", "diff-ranking-demo",
    ]
    return subprocess.run(command, cwd=str(REPO_ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=180)


def main() -> int:
    try:
        diffs = build_diffs(build_dataset(), build_results(0), build_results(1), ["relevance"])
        check(len(diffs) == DIFF_LIMIT, "恰取前 5（DIFF_LIMIT=" + str(DIFF_LIMIT) + "）")
        check([item["sample_id"] for item in diffs] == EXPECTED_ORDER,
              "按差异分降序，并列按 sample_id 升序: " + ", ".join(item["sample_id"] for item in diffs))
        check([item["diff_score"] for item in diffs] == EXPECTED_SCORES,
              "量级互异且截断点正确: " + ", ".join(format(item["diff_score"], ".2f") for item in diffs))
        check(all(item["diff_score"] > 0 for item in diffs), "5 张卡全部为非零差异")
        check(diffs[3]["sample_id"] < diffs[4]["sample_id"]
              and diffs[3]["diff_score"] == diffs[4]["diff_score"],
              "并列规则明确：同分按 sample_id 升序")
        check("ep-006" not in [item["sample_id"] for item in diffs], "0.5 差异被排除（第 5 名=2.0）")

        with tempfile.TemporaryDirectory(prefix="diff-ranking-") as temp:
            temp_path = Path(temp)
            ratings = temp_path / "ratings.csv"
            write_ratings(ratings)
            out_dir = temp_path / "runs"
            proc = run_cli(ratings, out_dir)
            check(proc.returncode == 0, "主 CLI 退出码 0（stderr 末行: "
                  + (proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "-") + "）")
            report = (out_dir / "diff-ranking-demo" / "report.html").read_text(encoding="utf-8")
            cards = re.findall(r'data-diff-card="([0-9]+)"', report)
            scores = [float(value) for value in re.findall(r"差异分 ([0-9]+\.[0-9]+)", report)]
            check(len(cards) == DIFF_LIMIT and cards == [str(i) for i in range(1, DIFF_LIMIT + 1)],
                  "report.html 恰 5 张 data-diff-card")
            check(len(scores) == DIFF_LIMIT
                  and all(scores[i] >= scores[i + 1] for i in range(len(scores) - 1)),
                  "report.html 差异分不递增: " + ", ".join(format(value, ".2f") for value in scores))
            check(scores[0] >= 4.0, "第一名至少 4.00（合成评分的最大量级）")

        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        check("--gateway http" in readme and "verify_cli_http_compare.py" in readme,
              "http 主对比路径仍在 README 登记")
    except Failure:
        print("RESULT: FAIL")
        return 1
    print("RESULT: PASS diff_cards=5 order=desc tie=sample_id "
          "magnitudes=4.0,3.5,3.0,2.0,2.0 cli_cards=5 cli_order=desc http_path=documented")
    return 0


if __name__ == "__main__":
    sys.exit(main())
