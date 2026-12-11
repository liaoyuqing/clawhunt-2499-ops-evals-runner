"""版本闸门：任一维度均分降幅 > 0.3、一票否决 > 0、Schema 合格率 < 98% 判 FAIL。

边界口径（与验收一致）：
- 降幅恰好 0.3 -> PASS（严格大于才 FAIL，浮点比较只加 1e-12 容差，用于吸收浮点表示误差；
  0.3 + 1e-9 这类人为下调判 FAIL）；
- Schema 恰好 98% -> PASS（严格小于才 FAIL）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

DIMENSION_DROP_LIMIT = 0.3
SCHEMA_PASS_FLOOR = 0.98
EPS = 1e-12


def evaluate(target: Dict[str, Any], baseline: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """对比目标版本与基线版本的指标，返回闸门结论与逐条检查明细。"""
    baseline = baseline or {}
    checks: List[Dict[str, Any]] = []
    reasons: List[str] = []
    target_means = target.get("dimension_means") or {}
    baseline_means = baseline.get("dimension_means") or {}

    for dimension in sorted(target_means):
        target_mean = target_means.get(dimension)
        baseline_mean = baseline_means.get(dimension)
        if target_mean is None or baseline_mean is None:
            checks.append({
                "rule": "dimension_drop",
                "dimension": dimension,
                "status": "skip",
                "detail": "缺少基线或目标评分",
            })
            continue
        drop = float(baseline_mean) - float(target_mean)
        passed = drop <= DIMENSION_DROP_LIMIT + EPS
        checks.append({
            "rule": "dimension_drop",
            "dimension": dimension,
            "status": "pass" if passed else "fail",
            "drop": round(drop, 9),
            "limit": DIMENSION_DROP_LIMIT,
        })
        if not passed:
            reasons.append("维度 " + dimension + " 均分下降 " + format(drop, ".3f") + "，超过阈值 " + format(DIMENSION_DROP_LIMIT, ".2f"))

    veto_count = int(target.get("veto_count", 0))
    veto_passed = veto_count == 0
    checks.append({"rule": "veto", "status": "pass" if veto_passed else "fail", "count": veto_count})
    if not veto_passed:
        reasons.append("一票否决 " + str(veto_count) + " 例，要求为 0")

    schema_rate = float(target.get("schema_pass_rate", 0.0))
    schema_passed = schema_rate >= SCHEMA_PASS_FLOOR - EPS
    checks.append({
        "rule": "schema_pass_rate",
        "status": "pass" if schema_passed else "fail",
        "rate": round(schema_rate, 6),
        "floor": SCHEMA_PASS_FLOOR,
    })
    if not schema_passed:
        reasons.append("Schema 合格率 " + format(schema_rate * 100.0, ".2f") + "%，低于 98%")

    status = "PASS" if not reasons else "FAIL"
    return {
        "status": status,
        "passed": status == "PASS",
        "reasons": reasons,
        "checks": checks,
        "thresholds": {
            "dimension_drop_limit": DIMENSION_DROP_LIMIT,
            "schema_pass_floor": SCHEMA_PASS_FLOOR,
        },
    }
