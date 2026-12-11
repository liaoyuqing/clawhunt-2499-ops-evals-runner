"""AC2 点名单测：人为把某一维度（relevance）评分整体下调 0.5，闸门必须 FAIL、CLI 退出码必须是 1。

与 tests/test_gate.py 的分工：那边覆盖全部阈值边界；这里专门覆盖验收条款
「人为把某维度评分下调 0.5 后运行输出 FAIL」，既是可单独指名运行的单元测试
（pytest tests/test_downgrade_half_point.py::test_relevance_half_point_downgrade_fails_gate），
也走一遍完整 CLI（ops.evals.cli.main），确认不是只有纯函数判断对。
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

from ops.evals.cli import main as cli_main
from ops.evals.gate import DIMENSION_DROP_LIMIT, EPS, evaluate

REPO_ROOT = Path(__file__).resolve().parents[1]
RATINGS_DIR = REPO_ROOT / "evals" / "ratings" / "event_plan"
DIMENSION = "relevance"
DOWNGRADE = 0.5


def metrics(means, veto=0, schema=1.0):
    return {
        "dimension_means": means,
        "veto_count": veto,
        "schema_pass_rate": schema,
    }


def drop_checks(result):
    return [item for item in result["checks"] if item["rule"] == "dimension_drop"]


def drop_check(result, dimension):
    for item in drop_checks(result):
        if item["dimension"] == dimension:
            return item
    raise AssertionError("缺少维度检查: " + dimension)


def downgrade_csv(source: Path, target: Path, dimension: str = DIMENSION,
                  drop: float = DOWNGRADE) -> int:
    """把 v2 的目标维度分数改成「同一样例 v1 分数 - drop」，其余行原样保留。"""
    with source.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = list(reader.fieldnames or [])
        rows = list(reader)
    baseline = {}
    for row in rows:
        if row.get("template_version") == "v1" and row.get("dimension") == dimension:
            baseline[row["sample_id"]] = float(row["score"])
    changed = 0
    for row in rows:
        if row.get("template_version") == "v2" and row.get("dimension") == dimension:
            row["score"] = format(max(1.0, baseline[row["sample_id"]] - drop), ".1f")
            changed += 1
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator=chr(10))
        writer.writeheader()
        writer.writerows(rows)
    return changed


def test_relevance_half_point_downgrade_fails_gate():
    """relevance 均分 4.0 -> 3.5（下调 0.5）：passed=False、status=FAIL、理由含维度名、drop=0.5。"""
    baseline = metrics({"relevance": 4.0, "completeness": 3.5, "actionability": 3.2})
    target = metrics({"relevance": 3.5, "completeness": 3.5, "actionability": 3.2})
    result = evaluate(target, baseline)
    assert result["passed"] is False
    assert result["status"] == "FAIL"
    assert len(result["reasons"]) == 1, result["reasons"]
    assert DIMENSION in result["reasons"][0], result["reasons"][0]
    assert "0.500" in result["reasons"][0], result["reasons"][0]
    check = drop_check(result, DIMENSION)
    assert check["status"] == "fail"
    assert check["drop"] == 0.5
    assert check["limit"] == DIMENSION_DROP_LIMIT


def test_half_point_downgrade_fails_only_that_dimension():
    """下调 0.5 后只有 relevance 一条 dimension_drop 失败，其余维度仍 pass（不是「全都 FAIL」）。"""
    baseline = metrics({"relevance": 4.0, "completeness": 3.5, "actionability": 3.2})
    target = metrics({"relevance": 3.5, "completeness": 3.5, "actionability": 3.2})
    result = evaluate(target, baseline)
    failed = [item for item in drop_checks(result) if item["status"] == "fail"]
    passed = [item for item in drop_checks(result) if item["status"] == "pass"]
    assert [item["dimension"] for item in failed] == [DIMENSION]
    assert [item["dimension"] for item in passed] == ["actionability", "completeness"]


def test_half_point_downgrade_end_to_end_exit_code_one(tmp_path):
    """同一输入走完整 CLI：退出码 1（不是 0、不是 2），报告结论为 FAIL、理由含 relevance。"""
    ratings = tmp_path / "ratings"
    ratings.mkdir()
    changed = downgrade_csv(RATINGS_DIR / "rater_a.csv", ratings / "rater_a.csv")
    changed += downgrade_csv(RATINGS_DIR / "rater_b.csv", ratings / "rater_b.csv")
    assert changed > 0
    out_dir = tmp_path / "runs"
    exit_code = cli_main([
        "run", "--function", "event_plan",
        "--template-version", "v2", "--baseline", "v1",
        "--ratings-a", str(ratings / "rater_a.csv"),
        "--ratings-b", str(ratings / "rater_b.csv"),
        "--out", str(out_dir), "--run-id", "downgrade-half", "--quiet",
    ])
    assert exit_code == 1, exit_code
    run_dir = out_dir / "downgrade-half"
    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert meta["exit_code"] == 1
    assert meta["gate"]["status"] == "FAIL"
    assert any(DIMENSION in reason for reason in meta["gate"]["reasons"])
    report = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "结论：**FAIL**" in report
    checks = [item for item in meta["gate"]["checks"]
              if item.get("rule") == "dimension_drop" and item.get("dimension") == DIMENSION]
    assert len(checks) == 1 and checks[0]["status"] == "fail"
    assert checks[0]["drop"] == 0.5


def test_drop_exactly_at_limit_still_passes():
    """边界：下调 0.3（恰好等于阈值）仍 PASS。"""
    baseline = metrics({"relevance": 4.0})
    target = metrics({"relevance": 4.0 - DIMENSION_DROP_LIMIT})
    result = evaluate(target, baseline)
    assert result["passed"] is True, result["reasons"]
    check = drop_check(result, DIMENSION)
    assert check["status"] == "pass"
    assert abs(check["drop"] - 0.3) < 1e-6


def test_drop_limit_plus_one_nano_fails():
    """边界：下调 0.3 + 1e-9（超过容差）必须 FAIL。"""
    baseline = metrics({"relevance": 4.0})
    target = metrics({"relevance": 4.0 - (DIMENSION_DROP_LIMIT + 1e-9)})
    result = evaluate(target, baseline)
    assert result["passed"] is False, result["reasons"]
    assert result["status"] == "FAIL"
    check = drop_check(result, DIMENSION)
    assert check["drop"] > DIMENSION_DROP_LIMIT + EPS
