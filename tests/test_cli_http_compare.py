"""主 CLI 的非桩对比链（--gateway http）端到端用例。

与 test_real_gateway_pipeline.py 的区别：那边 import runner 并注入假 Transport，
本文件跑的是真正的子进程 CLI（python -m ops.evals run）打一个只监听回环的真实
HTTP 网关，覆盖 argparse 入口、http 模式校验、urllib 传输、重试/解析与退出码整条链路。

假模型只看请求 Prompt 里的模板文本判断 v1 / v2（不看 metadata），因此 v2 与 v1 有差异
来自模板本身，而不是桩网关的固定返回值。
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "verify_cli_http_compare.py"


def _load_script_module():
    spec = importlib.util.spec_from_file_location("verify_cli_http_compare", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


MODULE = _load_script_module()


@pytest.fixture()
def fake_gateway():
    server, url = MODULE.start_server()
    try:
        yield server, url
    finally:
        server.shutdown()
        server.server_close()


def _run_meta(run_dir: Path):
    return json.loads((run_dir / "run.json").read_text(encoding="utf-8"))


def _results_by_sample(run_dir: Path):
    grouped = {}
    for line in (run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        grouped.setdefault(item["sample_id"], {})[item["version"]] = item["output"]
    return grouped


def test_script_runs_real_cli_http_and_prints_result():
    """脚本本体：三次真 CLI 运行 + 100 次回环请求，末行固定。"""
    completed = MODULE.subprocess.run(
        [sys.executable, str(SCRIPT)], cwd=str(REPO_ROOT), capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=240,
    )
    tail = [line for line in completed.stdout.splitlines() if line.strip()]
    assert completed.returncode == 0, completed.stdout[-2000:] + completed.stderr[-2000:]
    assert tail[-1] == ("RESULT: PASS cli_runs=3 http_requests=100 "
                        "v1_vs_v1=zero-delta v2_vs_v1=delta>0 fail_demo=exit1")
    assert "[FAIL]" not in completed.stdout


def test_fake_model_derives_version_from_prompt_text():
    """假模型判定版本只看 system Prompt：v2 模板文本 -> v2，v1 文本 -> v1。"""
    registry = json.loads((REPO_ROOT / "evals" / "templates" / "registry.json").read_text(encoding="utf-8"))
    versions = registry["versions"]
    for version in ("v1", "v2"):
        spec = versions[version]["functions"]["event_plan"]
        prompt = spec["system"] + spec["instructions"]
        assert MODULE.FakeModel.detect_version(prompt) == version

    sample = {
        "id": "ep-001",
        "input": {"brief": "双十一拉新", "audience": "25-35 岁女性", "goal_hint": "新客拉新"},
        "checks": {"keywords": ["拉新", "限时", "联动"]},
    }
    v1 = MODULE.render_output("event_plan", sample, "v1")
    v2 = MODULE.render_output("event_plan", sample, "v2")
    assert len(v1["agenda"]) == 2 and len(v2["agenda"]) == 3
    assert len(v1["channels"]) == 1 and len(v2["channels"]) == 2
    v1_text = json.dumps(v1, ensure_ascii=False)
    v2_text = json.dumps(v2, ensure_ascii=False)
    assert "联动" not in v1_text and "联动" in v2_text
    assert v1_text != v2_text


def test_cli_http_v1_selfcheck_keeps_zero_delta(fake_gateway, tmp_path: Path):
    server, url = fake_gateway
    out_dir = tmp_path / "runs"
    completed = MODULE.run_cli(url, "cli-v1-vs-v1", out_dir, version="v1", baseline="v1")
    assert completed.returncode == 0, completed.stdout + completed.stderr

    run_dir = out_dir / "cli-v1-vs-v1"
    meta = _run_meta(run_dir)
    assert meta["gateway_mode"] == "http"
    assert meta["run_type"] == "self-check"
    assert meta["request_count"] == 20
    assert meta["gate"]["status"] == "PASS"
    assert meta["gate"]["reasons"] == []
    assert all(check.get("drop", 0.0) == 0.0 for check in meta["gate"]["checks"]
               if check.get("rule") == "dimension_drop")

    report = (run_dir / "report.md").read_text(encoding="utf-8")
    assert report.count("| 0.00 |") >= 3

    assert len(server.records) == 20
    assert all(record["feature_code"] == MODULE.FEATURE_CODE for record in server.records)
    assert all(record["metadata_version"] == "v1" for record in server.records)


def test_cli_http_v2_vs_v1_shows_real_template_difference(fake_gateway, tmp_path: Path):
    server, url = fake_gateway
    out_dir = tmp_path / "runs"
    completed = MODULE.run_cli(url, "cli-v2-vs-v1", out_dir)
    assert completed.returncode == 0, completed.stdout + completed.stderr

    run_dir = out_dir / "cli-v2-vs-v1"
    meta = _run_meta(run_dir)
    assert meta["gateway_mode"] == "http"
    assert meta["run_type"] == "comparison"
    assert meta["request_count"] == 40
    assert meta["gate"]["status"] == "PASS"

    deltas = {check["dimension"]: check["drop"] for check in meta["gate"]["checks"]
              if check.get("rule") == "dimension_drop"}
    assert set(deltas) == {"relevance", "completeness", "actionability"}
    assert all(value <= -0.3 for value in deltas.values()), deltas

    grouped = _results_by_sample(run_dir)
    assert len(grouped) == 20
    assert all(set(outputs) == {"v1", "v2"} for outputs in grouped.values())
    assert all(json.dumps(outputs["v1"], ensure_ascii=False)
               != json.dumps(outputs["v2"], ensure_ascii=False) for outputs in grouped.values())

    assert len(server.records) == 40
    assert {record["version"] for record in server.records} == {"v1", "v2"}
    assert all(record["billing_feature"] == MODULE.FEATURE_CODE for record in server.records)
    assert all(record["x_feature_code"] == MODULE.FEATURE_CODE for record in server.records)