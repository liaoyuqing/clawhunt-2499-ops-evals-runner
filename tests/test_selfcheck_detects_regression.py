"""自检判别力（变异用例）：把运行器的某个环节改坏，自检必须变红，而不是恒过。

这些用例证明 v1-vs-v1 的零差值不是同义反复：
- 基线=目标时桩输出逐字节相同，零差值是「可判定的基线」；
- 一旦评分合并、闸门阈值、Schema 检查、veto 判定、差异计算或网关输出被改坏，
  同一条自检命令必须 FAIL（退出码 1）或按运行错误退出（退出码 2）。

对应预检 critic:correctness 的整改要求。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import ops.evals.runner as runner
from ops.evals.errors import EvalError
from ops.evals.gateway import StubGateway
from ops.evals.runner import RunOptions, execute

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "evals" / "datasets" / "event_plan.json"
TEMPLATES = ROOT / "evals" / "templates" / "registry.json"
RATINGS = ROOT / "evals" / "ratings" / "event_plan"


def make_options(tmp_path, **overrides):
    values = dict(
        function="event_plan",
        template_version="v1",
        baseline="v1",
        dataset_path=DATASET,
        templates_path=TEMPLATES,
        out_dir=tmp_path / "runs",
        ratings_a=RATINGS / "rater_a.csv",
        ratings_b=RATINGS / "rater_b.csv",
        run_id="selfcheck-mutation",
        quiet=True,
        seed=42,
    )
    values.update(overrides)
    return RunOptions(**values)


def baseline_selfcheck(tmp_path):
    """未变异的对照组：自检必须 PASS、退出码 0、各维度差值 0。"""
    outcome = execute(make_options(tmp_path, run_id="selfcheck-control"))
    meta = json.loads((outcome.run_dir / "run.json").read_text(encoding="utf-8"))
    assert outcome.exit_code == 0
    assert meta["gate"]["status"] == "PASS"
    for check in meta["gate"]["checks"]:
        if check.get("rule") == "dimension_drop":
            assert check["drop"] == 0.0
    return outcome, meta


def test_control_selfcheck_is_green(tmp_path):
    baseline_selfcheck(tmp_path)


def test_gate_threshold_mutation_turns_selfcheck_red(tmp_path, monkeypatch):
    """把闸门判定改成恒 FAIL：自检必须立刻变成 exit 1，而不是继续 README 里的 PASS。"""

    def forced_fail(target, baseline):
        return {"passed": False, "status": "FAIL", "reasons": ["injected gate failure"], "checks": []}

    monkeypatch.setattr("ops.evals.gate.evaluate", forced_fail)
    outcome = execute(make_options(tmp_path))
    assert outcome.exit_code == 1
    meta = json.loads((outcome.run_dir / "run.json").read_text(encoding="utf-8"))
    assert meta["gate"]["status"] == "FAIL"
    assert meta["exit_code"] == 1


def test_metrics_corruption_turns_selfcheck_red(tmp_path, monkeypatch):
    """把目标侧维度均分压低 0.5（模拟指标聚合被改坏）：闸门必须报 FAIL。"""
    original = runner.summarize
    state = {"calls": 0}

    def mutated(results, dimensions):
        data = original(results, dimensions)
        state["calls"] += 1
        if state["calls"] == 2:  # 第 1 次是基线，第 2 次是目标
            data = json.loads(json.dumps(data))
            means = data.get("dimension_means") or {}
            if "relevance" in means:
                means["relevance"] = float(means["relevance"]) - 0.5
        return data

    monkeypatch.setattr(runner, "summarize", mutated)
    outcome = execute(make_options(tmp_path))
    assert state["calls"] == 2
    assert outcome.exit_code == 1
    reasons = " ".join(outcome.gate["reasons"])
    assert "relevance" in reasons and "0.500" in reasons


def test_veto_injection_turns_selfcheck_red(tmp_path, monkeypatch):
    """评分合并后注入一票否决：veto 规则必须让自检 FAIL。"""
    original = runner._apply_ratings

    def mutated(results, merged, dimensions):
        original(results, merged, dimensions)
        results[0]["veto"] = True

    monkeypatch.setattr(runner, "_apply_ratings", mutated)
    outcome = execute(make_options(tmp_path))
    assert outcome.exit_code == 1
    assert outcome.target_metrics["veto_count"] == 1
    assert "一票否决" in " ".join(outcome.gate["reasons"])


def test_schema_checker_corruption_turns_selfcheck_red(tmp_path, monkeypatch):
    """把 Schema 检查器改成恒失败：Schema 合格率跌破 98% 地板，自检必须 FAIL。"""
    original = runner.evaluate_output

    def mutated(output, sample, function, schema):
        check = original(output, sample, function, schema)
        check.schema_errors = ["injected schema failure"]
        return check

    monkeypatch.setattr(runner, "evaluate_output", mutated)
    outcome = execute(make_options(tmp_path))
    assert outcome.exit_code == 1
    assert outcome.target_metrics["schema_pass_rate"] == 0.0


def test_corrupted_gateway_output_is_caught_by_schema_check(tmp_path, monkeypatch):
    """桩输出被改坏（缺必填字段）：检查器必须发现，自检以 exit 1 结束。"""
    original_build = runner._build_gateway

    def broken_gateway(options):
        gateway = original_build(options)
        original_generate = gateway.generate

        def generate(call):
            response = original_generate(call)
            response.output = {"title": "corrupted"}
            return response

        gateway.generate = generate
        return gateway

    monkeypatch.setattr(runner, "_build_gateway", broken_gateway)
    outcome = execute(make_options(tmp_path))
    assert outcome.exit_code == 1
    assert outcome.target_metrics["schema_pass_rate"] < 0.98


def test_nonzero_selfcheck_diff_fails_the_run(tmp_path, monkeypatch):
    """自检卡片出现非零差异 = 运行器逻辑异常，必须按运行错误退出（exit 2 路径）。"""
    original = runner.build_selfcheck_cards

    def mutated(dataset, results):
        cards = original(dataset, results)
        cards[0]["diff_score"] = 1.0
        cards[0]["points"] = ["injected 4.00 → 3.00"]
        return cards

    monkeypatch.setattr(runner, "build_selfcheck_cards", mutated)
    with pytest.raises(EvalError) as info:
        execute(make_options(tmp_path))
    assert "自检" in str(info.value)


def test_seed_change_produces_different_stub_output(tmp_path):
    """改 seed 必须改变桩输出：说明「同版本零差值」不是写死的常量。"""
    first, _ = baseline_selfcheck(tmp_path)
    second = execute(make_options(tmp_path, seed=7, run_id="selfcheck-seed-7"))
    first_rows = [json.loads(line) for line in
                  (first.run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    second_rows = [json.loads(line) for line in
                   (second.run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(first_rows) == len(second_rows) == 20
    changed = [a for a, b in zip(first_rows, second_rows) if a["output"] != b["output"]]
    assert changed, "改 seed 后桩输出完全相同，说明输出与 seed 无关"


def test_template_version_change_produces_nonzero_diff(tmp_path):
    """改 template_version（v2 vs v1）必须产生非零差异卡片。"""
    outcome = execute(make_options(tmp_path, template_version="v2", baseline="v1", run_id="cmp-v2-v1"))
    assert outcome.exit_code in (0, 1)
    html = (outcome.run_dir / "report.html").read_text(encoding="utf-8")
    assert html.count('data-diff-card="') == 5
    scores = [float(value) for value in re.findall(r"差异分 ([0-9]+\.[0-9]{2})", html)]
    assert len(scores) == 5
    assert any(score > 0.0 for score in scores), scores
