"""差异排序/截断的单元证据（r17）。

对应预检 defect：v1-vs-v1 自检差值恒 0，差异卡从未在非零、量级互异的差异上被检验。
脚本 scripts/verify_diff_ranking.py 是可复跑的完整证据；这里把同一组合成数据钉进单测。
"""

from __future__ import annotations

from ops.evals.models import Dataset, Sample
from ops.evals.runner import DIFF_LIMIT, build_diffs

CASES = [
    ("ep-001", 1.0, 5.0),  # 4.0
    ("ep-002", 1.0, 4.5),  # 3.5
    ("ep-003", 2.0, 5.0),  # 3.0
    ("ep-004", 1.0, 3.0),  # 2.0
    ("ep-005", 5.0, 3.0),  # 2.0（与 ep-004 并列，按 id 升序）
    ("ep-006", 3.0, 3.5),  # 0.5（被 2.0 挤出前 5）
    ("ep-007", 3.0, 3.0),  # 0.0
    ("ep-008", 2.0, 2.0),  # 0.0
]


def _dataset() -> Dataset:
    return Dataset(
        function="event_plan",
        dataset_version="synthetic-ranking",
        dimensions=["relevance"],
        samples=[Sample(id=sample_id, input={"brief": sample_id}, expected_points=[], checks={})
                 for sample_id, _, _ in CASES],
    )


def _results(side: int) -> list:
    rows = []
    for sample_id, left, right in CASES:
        rows.append({
            "sample_id": sample_id,
            "scores": {"relevance": left if side == 0 else right},
            "schema_ok": True,
            "checker_errors": [],
            "reference_issues": [],
            "output": {},
        })
    return rows


def test_diffs_sorted_desc_limit_five_and_tie_by_sample_id():
    diffs = build_diffs(_dataset(), _results(0), _results(1), ["relevance"])
    assert len(diffs) == DIFF_LIMIT == 5
    assert [item["sample_id"] for item in diffs] == ["ep-001", "ep-002", "ep-003", "ep-004", "ep-005"]
    assert [item["diff_score"] for item in diffs] == [4.0, 3.5, 3.0, 2.0, 2.0]
    assert all(item["diff_score"] > 0 for item in diffs)
    # 并列规则：diff_score 相同按 sample_id 升序；截断点外的 0.5 不进卡片。
    assert diffs[3]["sample_id"] < diffs[4]["sample_id"]
    assert "ep-006" not in [item["sample_id"] for item in diffs]


def test_zero_delta_run_has_zero_scores_and_no_points():
    results = [dict(item, scores={"relevance": 3.0}) for item in _results(0)]
    diffs = build_diffs(_dataset(), results, [dict(item) for item in results], ["relevance"])
    assert len(diffs) == 5
    assert all(item["diff_score"] == 0.0 and item["points"] == [] for item in diffs)
