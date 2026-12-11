"""真实网关主链端到端：HttpGateway.generate + 注入假 Transport + 完整 runner。

与 stub 自检的分工（用例名前缀可直接筛）：

- ``test_stub_selfcheck_*``：走 StubGateway，证明离线确定性与「同输入差值恒 0」；
- ``test_http_gateway_pipeline_*``：走 HttpGateway，真实客户端代码（请求体、_parse、重试）被调用，
  Transport 只替换 socket 层；假 Transport 的响应体是合法网关 JSON（output 对象 + usage）。

这样 v1 对 v1 差值为 0 不再只由桩证明：同一套评分合并 / 指标 / 闸门 / 差异逻辑在 HttpGateway 上
同样可复现，而 v1 对 v2 在输入受控不同时差值必然大于 0。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ops.evals.gateway import FEATURE_CODE
from ops.evals.runner import RunOptions, execute
from ops.evals.test_support import FakeTransport, downgrade_ratings, keywords_by_sample

REPO_ROOT = Path(__file__).resolve().parents[1]
DATASET = REPO_ROOT / "evals" / "datasets" / "event_plan.json"
RATINGS = REPO_ROOT / "evals" / "ratings" / "event_plan"
GATEWAY_URL = "https://gateway.example.invalid"
CREDENTIAL = "unit-test-credential"


def _run_http(tmp_path: Path, ratings_dir: Path, target: str, baseline: str,
              run_id: str, transport: FakeTransport):
    options = RunOptions(
        function="event_plan",
        template_version=target,
        baseline=baseline,
        dataset_path=DATASET,
        out_dir=tmp_path / "runs",
        gateway_mode="http",
        gateway_url=GATEWAY_URL,
        gateway_key=CREDENTIAL,
        ratings_a=ratings_dir / "rater_a.csv",
        ratings_b=ratings_dir / "rater_b.csv",
        run_id=run_id,
        quiet=True,
        seed=42,
        retries=0,
        transport=transport,
    )
    return execute(options)


def _read_results(run_dir: Path):
    records = [json.loads(line) for line in (run_dir / "results.jsonl").read_text(
        encoding="utf-8").splitlines() if line.strip()]
    by_version = {}
    for item in records:
        by_version.setdefault(item["version"], {})[item["sample_id"]] = item
    return by_version


@pytest.fixture()
def downgraded_ratings(tmp_path: Path) -> Path:
    target = tmp_path / "ratings"
    changed = downgrade_ratings(RATINGS, target)
    assert changed == 40, "event_plan 两份评分各 20 条 relevance，合计应改 40 行"
    return target


def test_http_gateway_pipeline_gate_fails_after_half_point_downgrade(tmp_path: Path,
                                                                     downgraded_ratings: Path):
    transport = FakeTransport(keywords_by_sample(DATASET))
    outcome = _run_http(tmp_path, downgraded_ratings, "v2", "v1", "http-v2-vs-v1", transport)

    assert outcome.exit_code == 1
    assert outcome.gate["status"] == "FAIL"
    reasons = " | ".join(outcome.gate["reasons"])
    assert "relevance" in reasons and "0.500" in reasons
    relevance = [check for check in outcome.gate["checks"]
                 if check.get("rule") == "dimension_drop" and check.get("dimension") == "relevance"][0]
    assert relevance["status"] == "fail"
    assert relevance["drop"] == 0.5

    # 假网关输出合法 -> Schema 100%、无否决；FAIL 只来自 relevance 降分。
    assert outcome.target_metrics["schema_pass_rate"] == 1.0
    assert outcome.target_metrics["veto_count"] == 0
    baseline_relevance = outcome.baseline_metrics["dimension_means"]["relevance"]
    target_relevance = outcome.target_metrics["dimension_means"]["relevance"]
    assert abs((baseline_relevance - target_relevance) - 0.5) < 1e-9

    # 差异列表最多 5 条：两个版本各跑 20 例，报告只取前 5 张并排卡片。
    html = (outcome.run_dir / "report.html").read_text(encoding="utf-8")
    assert html.count("data-diff-card") == 5
    markdown = (outcome.run_dir / "report.md").read_text(encoding="utf-8")
    assert "差异最大的 5 个样例" in markdown

    # 真实 HttpGateway 被调用：40 次请求，请求体归集码固定 ops.eval。
    assert len(transport.requests) == 40
    for request in transport.requests:
        payload = request["payload"]
        assert payload["feature_code"] == FEATURE_CODE
        assert payload["metadata"]["billing_feature"] == FEATURE_CODE
        assert payload["tags"][0] == FEATURE_CODE
        assert request["headers"]["X-Feature-Code"] == FEATURE_CODE
        assert request["headers"]["Authorization"] == "Bearer " + CREDENTIAL
        assert CREDENTIAL not in json.dumps(payload, ensure_ascii=False)
    for raw in transport.responses:
        assert isinstance(raw["output"], dict)
        assert isinstance(raw["usage"], dict)

    # 评分汇总取两名评分人均值：ep-001 v1 relevance = (3.0 + 5.0) / 2。
    by_version = _read_results(outcome.run_dir)
    assert by_version["v1"]["ep-001"]["scores"]["relevance"] == 4.0
    # 假 Transport 对 v1 / v2 返回不同内容。
    assert by_version["v1"]["ep-001"]["output"] != by_version["v2"]["ep-001"]["output"]


def test_http_gateway_pipeline_v1_vs_v1_has_zero_delta_and_identical_output(tmp_path: Path):
    transport = FakeTransport(keywords_by_sample(DATASET))
    outcome = _run_http(tmp_path, RATINGS, "v1", "v1", "http-v1-selfcheck", transport)

    assert outcome.exit_code == 0
    assert outcome.gate["status"] == "PASS"
    assert outcome.gate["reasons"] == []
    for dimension, baseline_mean in outcome.baseline_metrics["dimension_means"].items():
        target_mean = outcome.target_metrics["dimension_means"][dimension]
        assert target_mean == baseline_mean

    # 自检只跑一遍 v1，同一份输出左右并排 -> 差值恒 0。
    assert len(transport.requests) == 20
    by_version = _read_results(outcome.run_dir)
    assert list(by_version) == ["v1"]
    html = (outcome.run_dir / "report.html").read_text(encoding="utf-8")
    assert html.count("data-diff-card") == 5


def test_http_gateway_pipeline_transport_sees_credential_header_only(tmp_path: Path):
    transport = FakeTransport(keywords_by_sample(DATASET))
    _run_http(tmp_path, RATINGS, "v2", "v1", "http-credential-check", transport)
    assert len(transport.requests) == 40
    for request in transport.requests:
        assert "Authorization" not in request["payload"]
        assert CREDENTIAL not in json.dumps(request["payload"], ensure_ascii=False)
        assert request["headers"]["Authorization"].startswith("Bearer ")


def test_http_gateway_pipeline_fake_transport_returns_gateway_json():
    transport = FakeTransport({"ep-001": ["要点一", "要点二"]})
    body = json.dumps({
        "feature_code": FEATURE_CODE,
        "metadata": {"function": "event_plan", "sample_id": "ep-001", "template_version": "v2"},
    }).encode("utf-8")
    raw = transport.post(GATEWAY_URL + "/v1/generate", body, {}, 5.0)
    data = json.loads(raw.body.decode("utf-8"))
    assert raw.status == 200
    assert {"request_id", "model", "output", "usage"} <= set(data)
    assert isinstance(data["output"], dict) and data["output"]["title"]
    assert data["output"]["notes"] == "要点一；要点二"
    assert data["usage"]["prompt_tokens"] == 160


def test_stub_selfcheck_keeps_zero_delta(tmp_path: Path):
    """桩路径不因新增真实网关用例被拆掉：AC1 的 v1 对 v1 自检仍走 StubGateway。"""
    options = RunOptions(
        function="event_plan",
        template_version="v1",
        baseline="v1",
        dataset_path=DATASET,
        out_dir=tmp_path / "runs",
        gateway_mode="stub",
        ratings_a=RATINGS / "rater_a.csv",
        ratings_b=RATINGS / "rater_b.csv",
        run_id="stub-v1-selfcheck",
        quiet=True,
        seed=42,
    )
    outcome = execute(options)
    assert outcome.exit_code == 0
    assert outcome.gate["status"] == "PASS"
    for dimension, baseline_mean in outcome.baseline_metrics["dimension_means"].items():
        assert outcome.target_metrics["dimension_means"][dimension] == baseline_mean
    run_meta = json.loads((outcome.run_dir / "run.json").read_text(encoding="utf-8"))
    assert run_meta["gateway_mode"] == "stub"
    html = (outcome.run_dir / "report.html").read_text(encoding="utf-8")
    assert html.count("data-diff-card") == 5

