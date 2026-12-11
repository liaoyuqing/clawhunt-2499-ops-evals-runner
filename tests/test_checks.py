"""检查器单测：Schema、期望要点、结构完整性与引用校验。"""

from ops.evals.checks import check_expectations, check_references, check_schema, evaluate
from ops.evals.models import Sample

EVENT_SCHEMA = {
    "title": "str", "goal": "str", "audience": "str",
    "agenda": "list[obj]", "channels": "list[str]", "kpis": "list[str]",
}


def sample(function_input=None, keywords=None, checks=None):
    payload = {"brief": "会员日活跃提升"}
    payload.update(function_input or {})
    config = {"required_keys": [], "keywords": keywords or []}
    config.update(checks or {})
    return Sample(id="s-001", input=payload, expected_points=[], checks=config)


def event_output(**overrides):
    output = {
        "title": "会员日方案",
        "goal": "提升复购",
        "audience": "存量会员",
        "agenda": [{"phase": "预热"}, {"phase": "爆发"}, {"phase": "收尾"}],
        "channels": ["私域社群", "门店海报"],
        "kpis": ["复购率", "客单价"],
    }
    output.update(overrides)
    return output


def test_valid_event_plan_passes_schema_and_checks():
    output = event_output()
    assert check_schema(output, EVENT_SCHEMA) == []
    assert check_expectations(output, sample(), "event_plan") == []


def test_missing_field_is_schema_error():
    output = event_output()
    del output["goal"]
    errors = check_schema(output, EVENT_SCHEMA)
    assert errors == ["缺少字段 goal"]


def test_empty_string_fails_str_type():
    errors = check_schema(event_output(audience="   "), EVENT_SCHEMA)
    assert errors == ["字段 audience 不满足 str"]


def test_non_object_output_fails_schema():
    assert check_schema(["not", "an", "object"], EVENT_SCHEMA) == ["输出不是 JSON 对象"]


def test_keyword_missing_is_checker_error():
    errors = check_expectations(event_output(), sample(keywords=["预算", "复购"]), "event_plan")
    assert any("预算" in item for item in errors)
    assert any("复购" in item for item in errors) is False


def test_event_plan_needs_three_agenda_phases():
    output = event_output(agenda=[{"phase": "预热"}, {"phase": "爆发"}])
    errors = check_expectations(output, sample(), "event_plan")
    assert errors == ["议程少于 3 个阶段"]


def test_event_plan_needs_two_channels():
    errors = check_expectations(event_output(channels=["私域社群"]), sample(), "event_plan")
    assert errors == ["渠道少于 2 个"]


def test_channel_copy_body_length_uses_sample_threshold():
    output = {"body": "短文案", "hashtags": ["a", "b"]}
    errors = check_expectations(output, sample(checks={"min_body_chars": 10}), "channel_copy")
    assert len(errors) == 1 and "正文短于 10 字" == errors[0]


def test_channel_copy_needs_two_hashtags():
    output = {"body": "这" * 80, "hashtags": ["会员日"]}
    errors = check_expectations(output, sample(), "channel_copy")
    assert errors == ["话题标签少于 2 个"]


def test_meeting_summary_reports_missing_owner_and_due():
    output = {
        "decisions": ["本周上线"],
        "action_items": [
            {"task": "改文案", "due": "周三"},
            {"owner": "运营组", "task": "排期"},
        ],
    }
    errors = check_expectations(output, sample(), "meeting_summary")
    assert errors == ["动作项缺少 owner", "动作项缺少 due"]


def test_meeting_summary_needs_two_action_items():
    output = {"decisions": ["上线"], "action_items": [{"owner": "A", "task": "B", "due": "C"}]}
    errors = check_expectations(output, sample(), "meeting_summary")
    assert errors == ["动作项少于 2 条"]


def test_valid_citations_pass_reference_check():
    body = sample({"sources": [{"id": "S-1"}, {"id": "S-2"}]})
    assert check_references({"citations": ["S-1", "S-2"]}, body) == []


def test_citation_quote_must_match_its_own_source_exactly():
    body = sample({"sources": [
        {"id": "S-1", "title": "预算材料", "excerpt": "总预算不超过 30 万元"},
        {"id": "S-2", "title": "排期材料", "excerpt": "10 月 20 日完成素材定稿"},
    ]})
    good = {"citations": ["S-1"], "citation_quotes": {"S-1": "总预算不超过 30 万元"}}
    assert check_references(good, body) == []
    wrong = {"citations": ["S-1"], "citation_quotes": {"S-1": "10 月 20 日完成素材定稿"}}
    assert check_references(wrong, body) == ["引用片段与来源不一致: S-1"]


def test_citation_quotes_require_every_citation_and_no_orphan():
    body = sample({"sources": [
        {"id": "S-1", "title": "预算材料", "excerpt": "总预算不超过 30 万元"},
        {"id": "S-2", "title": "排期材料", "excerpt": "10 月 20 日完成素材定稿"},
    ]})
    missing = {"citations": ["S-1", "S-2"], "citation_quotes": {"S-1": "总预算不超过 30 万元"}}
    assert check_references(missing, body) == ["引用缺少可核验片段: S-2"]
    orphan = {"citations": ["S-1"],
              "citation_quotes": {"S-1": "总预算不超过 30 万元", "S-2": "10 月 20 日完成素材定稿"}}
    assert check_references(orphan, body) == ["引用片段指向未引用来源: S-2"]


def test_citation_outside_sources_is_flagged():
    body = sample({"sources": [{"id": "S-1"}]})
    assert check_references({"citations": ["S-1", "S-999"]}, body) == ["引用不存在的来源: S-999"]


def test_duplicate_citation_is_flagged():
    body = sample({"sources": [{"id": "S-1"}]})
    assert check_references({"citations": ["S-1", "S-1"]}, body) == ["引用重复: S-1"]


def test_missing_citations_is_flagged():
    body = sample({"sources": [{"id": "S-1"}]})
    assert check_references({"citations": []}, body) == ["未给出引用"]
    assert check_references({}, body) == ["未给出引用"]


def test_reference_check_only_applies_to_meeting_summary():
    body = sample({"sources": [{"id": "S-1"}]})
    result = evaluate(event_output(), body, "event_plan", EVENT_SCHEMA)
    assert result.schema_ok is True
    assert result.reference_issues == []


def test_evaluate_keeps_schema_and_checker_counts_separate():
    output = event_output(channels=["私域社群"])
    result = evaluate(output, sample(keywords=["预算"]), "event_plan", EVENT_SCHEMA)
    assert result.schema_ok is True
    assert len(result.errors) == 2


def test_evaluate_counts_schema_errors():
    result = evaluate({"title": "只有标题"}, sample(), "event_plan", EVENT_SCHEMA)
    assert result.schema_ok is False
    assert len(result.schema_errors) == 5
