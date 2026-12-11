"""AC2 分离口径：闸门只吃合并后的固定分数，不读任何评分 CSV。

预检意见：此前的 0.5 降分用例都是「先改 CSV 再跑」，评审无法区分
「指标合并」与「闸门判定」；这里直接构造 dimension_means，证明 0.5 的
实际降幅会被独立判 FAIL，且判定过程不触碰文件系统。
"""

from __future__ import annotations

import builtins

import pytest

from ops.evals import gate, ratings


def fixed_scores(means):
    return {
        "dimension_means": dict(means),
        "veto_count": 0,
        "schema_pass_rate": 1.0,
    }


def drop_check(result, dimension):
    for item in result["checks"]:
        if item.get("rule") == "dimension_drop" and item.get("dimension") == dimension:
            return item
    raise AssertionError("缺少维度检查: " + dimension)


def test_gate_fails_half_point_drop_on_fixed_scores(monkeypatch):
    """固定分数 relevance 4.0 -> 3.5：FAIL，drop=0.5，且全程没有文件/CSV 读取。"""
    touched = []

    def forbidden(*args, **kwargs):
        touched.append(args)
        raise AssertionError("闸门判定不得读取文件或评分 CSV")

    monkeypatch.setattr(builtins, "open", forbidden)
    monkeypatch.setattr(ratings, "load_rating_csv", forbidden)

    baseline = fixed_scores({"relevance": 4.0, "completeness": 3.5, "actionability": 3.2})
    target = fixed_scores({"relevance": 3.5, "completeness": 3.5, "actionability": 3.2})
    result = gate.evaluate(target, baseline)

    assert touched == []
    assert result["passed"] is False
    assert result["status"] == "FAIL"
    assert len(result["reasons"]) == 1, result["reasons"]
    assert "relevance" in result["reasons"][0]
    assert "0.500" in result["reasons"][0]
    check = drop_check(result, "relevance")
    assert check["status"] == "fail"
    assert check["drop"] == 0.5


def test_gate_passes_identical_fixed_scores_without_file_io(monkeypatch):
    """同一组固定分数（无降幅）：PASS，同样不读文件。"""
    def forbidden(*args, **kwargs):
        raise AssertionError("闸门判定不得读取文件或评分 CSV")

    monkeypatch.setattr(builtins, "open", forbidden)
    monkeypatch.setattr(ratings, "load_rating_csv", forbidden)

    scores = fixed_scores({"relevance": 4.0, "completeness": 3.5, "actionability": 3.2})
    result = gate.evaluate(scores, scores)
    assert result["status"] == "PASS"
    assert result["passed"] is True
    assert result["reasons"] == []
