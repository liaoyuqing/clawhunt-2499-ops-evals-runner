"""闸门边界单测：降幅恰 0.3 / 恰超 0.3、否决 1、Schema 恰 98% / 低于 98%。"""

from ops.evals.gate import DIMENSION_DROP_LIMIT, SCHEMA_PASS_FLOOR, evaluate


def metrics(means, veto=0, schema=1.0):
    return {
        "dimension_means": means,
        "veto_count": veto,
        "schema_pass_rate": schema,
    }


def drop_check(result, dimension):
    for item in result["checks"]:
        if item["rule"] == "dimension_drop" and item["dimension"] == dimension:
            return item
    raise AssertionError("缺少维度检查: " + dimension)


def test_identical_versions_pass_with_zero_drop():
    baseline = metrics({"relevance": 3.55, "completeness": 3.48})
    result = evaluate(baseline, baseline)
    assert result["passed"] is True
    assert result["status"] == "PASS"
    assert result["reasons"] == []
    assert drop_check(result, "relevance")["drop"] == 0.0


def test_drop_exactly_at_limit_passes():
    baseline = metrics({"relevance": 4.0})
    target = metrics({"relevance": 4.0 - DIMENSION_DROP_LIMIT})
    result = evaluate(target, baseline)
    assert result["passed"] is True, result["reasons"]
    assert drop_check(result, "relevance")["status"] == "pass"


def test_drop_just_over_limit_fails():
    baseline = metrics({"relevance": 4.0})
    target = metrics({"relevance": 4.0 - DIMENSION_DROP_LIMIT - 0.0001})
    result = evaluate(target, baseline)
    assert result["passed"] is False
    assert result["status"] == "FAIL"
    assert "relevance" in result["reasons"][0]


def test_every_dimension_is_checked_independently():
    baseline = metrics({"relevance": 4.0, "completeness": 3.0})
    target = metrics({"relevance": 3.9, "completeness": 2.6})
    result = evaluate(target, baseline)
    assert result["passed"] is False
    assert len(result["reasons"]) == 1
    assert "completeness" in result["reasons"][0]


def test_single_veto_fails():
    result = evaluate(metrics({"relevance": 4.0}, veto=1), metrics({"relevance": 4.0}))
    assert result["passed"] is False
    assert any("否决" in reason for reason in result["reasons"])


def test_schema_rate_exactly_at_floor_passes():
    result = evaluate(metrics({"relevance": 4.0}, schema=SCHEMA_PASS_FLOOR),
                      metrics({"relevance": 4.0}))
    assert result["passed"] is True, result["reasons"]


def test_schema_rate_below_floor_fails():
    result = evaluate(metrics({"relevance": 4.0}, schema=0.9799), metrics({"relevance": 4.0}))
    assert result["passed"] is False
    assert any("Schema" in reason for reason in result["reasons"])


def test_missing_baseline_dimension_is_skipped_not_failed():
    result = evaluate(metrics({"relevance": 4.0, "tone_fit": 4.0}), metrics({"relevance": 4.0}))
    assert result["passed"] is True
    skipped = [item for item in result["checks"] if item["status"] == "skip"]
    assert [item["dimension"] for item in skipped] == ["tone_fit"]


def test_improvements_never_fail():
    result = evaluate(metrics({"relevance": 4.6, "completeness": 4.2}, schema=1.0),
                      metrics({"relevance": 3.5, "completeness": 3.4}, schema=1.0))
    assert result["passed"] is True
    assert drop_check(result, "relevance")["drop"] < 0


def test_multiple_failure_reasons_accumulate():
    target = metrics({"relevance": 3.0}, veto=2, schema=0.5)
    result = evaluate(target, metrics({"relevance": 4.0}))
    assert len(result["reasons"]) == 3
    assert result["thresholds"]["dimension_drop_limit"] == DIMENSION_DROP_LIMIT
    assert result["thresholds"]["schema_pass_floor"] == SCHEMA_PASS_FLOOR
