"""逐版本指标汇总：Schema 合格率、检查器 error 率、引用问题、延迟、token、维度均分、一票否决。"""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional


def _mean(values: Iterable[float]) -> Optional[float]:
    items = [float(value) for value in values]
    if not items:
        return None
    return round(sum(items) / len(items), 6)


def percentile(values: Iterable[float], ratio: float) -> Optional[float]:
    items = sorted(float(value) for value in values)
    if not items:
        return None
    index = max(0, min(len(items) - 1, int(math.ceil(ratio * len(items))) - 1))
    return round(items[index], 3)


def summarize(results: List[Dict[str, Any]], dimensions: List[str]) -> Dict[str, Any]:
    """results 为同一版本的逐例结果列表，返回可直接进报告与闸门的指标字典。"""
    total = len(results)
    schema_passed = sum(1 for item in results if item.get("schema_ok"))
    checker_errors = sum(1 for item in results if item.get("checker_errors"))
    reference_issues = sum(len(item.get("reference_issues", [])) for item in results)
    veto_count = sum(1 for item in results if item.get("veto"))
    disagreement_count = sum(1 for item in results if item.get("disagreement"))
    latencies = [float(item.get("latency_ms", 0.0)) for item in results]
    prompt_tokens = sum(int(item.get("prompt_tokens", 0)) for item in results)
    completion_tokens = sum(int(item.get("completion_tokens", 0)) for item in results)

    dimension_means: Dict[str, Optional[float]] = {}
    dimension_counts: Dict[str, int] = {}
    for dimension in dimensions:
        values = [item["scores"][dimension] for item in results
                  if isinstance(item.get("scores"), dict) and item["scores"].get(dimension) is not None]
        dimension_means[dimension] = _mean(values)
        dimension_counts[dimension] = len(values)

    rated_samples = sum(1 for item in results
                        if isinstance(item.get("scores"), dict)
                        and any(value is not None for value in item["scores"].values()))

    return {
        "sample_count": total,
        "schema_pass_count": schema_passed,
        "schema_pass_rate": round(schema_passed / total, 6) if total else 0.0,
        "checker_error_count": checker_errors,
        "checker_error_rate": round(checker_errors / total, 6) if total else 0.0,
        "reference_issue_count": reference_issues,
        "latency_avg_ms": round(sum(latencies) / total, 3) if total else None,
        "latency_p95_ms": percentile(latencies, 0.95),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "tokens_avg": round((prompt_tokens + completion_tokens) / total, 1) if total else 0.0,
        "dimension_means": dimension_means,
        "dimension_counts": dimension_counts,
        "rated_sample_count": rated_samples,
        "veto_count": veto_count,
        "disagreement_count": disagreement_count,
    }
