"""HTML 转义回归单测：报告里任何来自数据集/评分/网关的文本都必须被转义。

场景：样例 id、输出正文、评分人显示名、闸门明细里塞 <script>、属性截断、
&lt; 实体、emoji 与中文引号；渲染后不得出现可执行标签，属性插槽（class /
data-*）只允许白名单常量，越界一律回退为 unknown。
"""

import json
from pathlib import Path

import pytest

from ops.evals import report
from ops.evals.runner import RunOptions, execute

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "evals" / "templates" / "registry.json"

SCRIPT = "<script>alert(1)</script>"
ATTR_BREAK = '" onmouseover="alert(2)'
ENTITY_TRAP = "&lt;script&gt;"
EMOJI = "\U0001f600"
CJK_QUOTES = "\u201c\u53cc\u5f15\u53f7\u201d\u2018\u5355\u5f15\u53f7\u2019"


def _malicious_ctx():
    """构造一份全部文本槽位都带攻击载荷的报告上下文。"""
    dimension = "dim-" + SCRIPT
    diffs = []
    for index in range(1, 6):
        sample_id = "s" + str(index) + SCRIPT + EMOJI
        diffs.append({
            "sample_id": sample_id,
            "input_summary": ATTR_BREAK + " " + ENTITY_TRAP + " " + CJK_QUOTES,
            "points": ["差异点 " + SCRIPT + " " + ATTR_BREAK],
            "baseline_output": {"title": SCRIPT, "note": "</pre><script>alert(3)</script>"},
            "target_output": {"title": ATTR_BREAK, "note": ENTITY_TRAP + EMOJI},
            "diff_score": 0.5,
        })
    results = []
    for index in range(1, 6):
        results.append({
            "version": "v1",
            "sample_id": "s" + str(index) + SCRIPT,
            "schema_ok": True,
            "checker_errors": [SCRIPT],
            "reference_issues": [ATTR_BREAK],
            "scores": {"a": 4.0, "b": 3.0},
            "veto": False,
            "latency_ms": 12.5,
            "prompt_tokens": 10,
            "completion_tokens": 20,
        })
    return {
        "run": {
            "run_id": "run-" + SCRIPT,
            "function": "event_plan",
            "template_version": "v2",
            "baseline": "v1",
            "run_type": 'comparison" onmouseover="x',
            "gateway_mode": "stub",
            "feature_code": "fc-" + ATTR_BREAK,
            "model": "stub-model",
            "seed": 42,
            "sample_count": 5,
            "request_count": 10,
            "finished_at": "2026-01-01T00:00:00Z",
            "exit_code": 0,
        },
        "baseline": {
            "schema_pass_rate": 0.9,
            "checker_error_rate": 0.1,
            "reference_issue_count": 1,
            "latency_avg_ms": 10.0,
            "latency_p95_ms": 20.0,
            "tokens_avg": 100,
            "veto_count": 0,
            "disagreement_count": 0,
            "dimension_means": {dimension: 3.0},
            "dimension_counts": {dimension: 2},
        },
        "target": {
            "schema_pass_rate": 0.95,
            "checker_error_rate": 0.05,
            "reference_issue_count": 0,
            "latency_avg_ms": 9.0,
            "latency_p95_ms": 18.0,
            "tokens_avg": 90,
            "veto_count": 0,
            "disagreement_count": 0,
            "dimension_means": {dimension: 3.5},
            "dimension_counts": {dimension: 2},
        },
        "gate": {
            "status": 'pass" onload="alert(9)',
            "reasons": ["FAIL 原因 " + SCRIPT + " " + ATTR_BREAK],
            "checks": [
                {"rule": "veto", "count": SCRIPT, "status": "pass"},
                {"rule": "dimension_drop", "dimension": SCRIPT, "drop": 0.5, "status": "fail"},
                {"rule": "schema_rate", "rate": 0.5, "status": "fail"},
            ],
        },
        "diffs": diffs,
        "disagreements": [{
            "sample_id": SCRIPT,
            "dimension": dimension,
            "scores": {"a": 5.0, "b": 2.0},
            "delta": 3.0,
        }],
        "raters": {"a": SCRIPT + "A", "b": ATTR_BREAK + "B"},
        "results": results,
        "dimensions": [dimension],
        "request_sample": {"feature_code": "fc-" + ATTR_BREAK, "messages": ["<omitted>"]},
    }


def test_malicious_text_never_renders_as_markup():
    rendered = report.render_html(_malicious_ctx())
    lowered = rendered.lower()
    assert "<script" not in lowered
    assert "</pre><script" not in lowered
    assert '" onmouseover=' not in lowered
    assert '" onload=' not in lowered
    assert "onerror=" not in lowered
    # 转义后的实体形态必须仍在，证明文本没有被丢弃而是按文本渲染
    assert "&lt;script&gt;" in rendered
    assert "&lt;/pre&gt;" in rendered
    assert EMOJI in rendered
    assert CJK_QUOTES in rendered


def test_attribute_slots_fall_back_to_constant():
    rendered = report.render_html(_malicious_ctx())
    assert 'class="hero unknown"' in rendered
    assert 'class="verdict unknown"' in rendered
    assert 'data-run-type="comparison"' in rendered
    # 白名单内的正常取值不受影响
    assert report._attr("comparison", report._RUN_TYPE_VALUES) == "comparison"
    assert report._attr("up", report._DIRECTION_CLASSES) == "up"
    assert report._attr('up" onmouseover="x', report._DIRECTION_CLASSES) == "unknown"
    assert report._int_text(SCRIPT) == "0"
    assert report._int_text("12") == "12"


def test_diff_card_count_stays_five():
    rendered = report.render_html(_malicious_ctx())
    assert rendered.count('data-diff-card="') == 5
    for index in range(1, 6):
        assert 'data-diff-card="' + str(index) + '"' in rendered


def test_esc_is_single_escape_entry():
    assert report._esc(None) == ""
    assert report._esc("&") == "&amp;"
    assert report._esc("<") == "&lt;"
    assert report._esc(">") == "&gt;"
    assert report._esc('"') == "&quot;"
    assert report._esc("'") == "&#x27;"


def _write_malicious_dataset(path: Path) -> None:
    samples = []
    for index in range(1, 6):
        samples.append({
            "id": "x" + str(index) + SCRIPT + EMOJI,
            "input": {
                "brief": ATTR_BREAK + " " + ENTITY_TRAP + " " + CJK_QUOTES,
                "audience": SCRIPT,
                "budget": "8 \u4e07\u5143",
                "duration": "7 \u5929",
                "goal_hint": "\u62c9\u65b0",
                "constraints": [SCRIPT],
            },
            "expected_points": [ENTITY_TRAP + " " + CJK_QUOTES],
            "checks": {
                "required_keys": ["title", "goal"],
                "keywords": [SCRIPT],
                "forbidden": [],
            },
        })
    payload = {
        "function": "event_plan",
        "dataset_version": "1.0",
        "dimensions": ["relevance", "completeness", "actionability"],
        "samples": samples,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def test_end_to_end_malicious_dataset_report_is_escaped(tmp_path):
    dataset = tmp_path / "malicious.json"
    _write_malicious_dataset(dataset)
    empty_a = tmp_path / "rater_a.csv"
    empty_b = tmp_path / "rater_b.csv"
    header = "sample_id,dimension,score\n"
    empty_a.write_text(header, encoding="utf-8")
    empty_b.write_text(header, encoding="utf-8")
    outcome = execute(RunOptions(
        function="event_plan",
        template_version="v2",
        baseline="v2",
        dataset_path=dataset,
        templates_path=TEMPLATES,
        out_dir=tmp_path / "runs",
        ratings_a=empty_a,
        ratings_b=empty_b,
        run_id="escape-demo",
        quiet=True,
    ))
    rendered = (outcome.run_dir / "report.html").read_text(encoding="utf-8")
    lowered = rendered.lower()
    assert "<script" not in lowered
    assert '" onmouseover=' not in lowered
    assert "onerror=" not in lowered
    assert rendered.count('data-diff-card="') == 5
    assert "&lt;script&gt;" in rendered
    assert EMOJI in rendered


def test_committed_sample_reports_have_no_script_tag():
    for name in ("ac3-demo", "selfcheck-demo"):
        path = ROOT / "evals" / "runs" / name / "report.html"
        if not path.exists():
            pytest.skip("missing committed run: " + name)
        rendered = path.read_text(encoding="utf-8")
        assert "<script" not in rendered.lower()
        assert rendered.count('data-diff-card="') == 5

