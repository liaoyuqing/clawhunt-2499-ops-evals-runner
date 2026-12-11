"""输入加固单测：外部文件统一走 safeload，恶意 / 越界 / 超限必须被拒绝。

覆盖三件事：
1. 结构攻击（重复键、__class__ / __proto__ / constructor 注入、超深嵌套、超多键、超大文件）
   全部抛 InputError，错误信息带字段路径且不回显危险键名；
2. 字段攻击（run.json 缺字段 / 类型错 / 枚举越界、评分 CSV 分数越界 / 坏表头 / 列数不符）
   在 schema 层挡住，退出码语义仍是 2；
3. 正常输入（三份数据集、模板注册表、全部 run.json）照常通过，报告侧 CSP 存在且注入串被转义。
"""

import json
from pathlib import Path

import pytest

from ops.evals import safeload
from ops.evals.errors import DatasetError, InputError
from ops.evals.ratings import load_rating_csv
from ops.evals.report import render_html

ROOT = Path(__file__).resolve().parents[1]
DATASETS = sorted((ROOT / "evals" / "datasets").glob("*.json"))
TEMPLATES = ROOT / "evals" / "templates" / "registry.json"
RUN_METAS = sorted((ROOT / "evals" / "runs").glob("*/run.json"))
SCRIPT = "<script>alert(1)</script>"
IMG = '<img src=x onerror=alert(2)>'


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _valid_run_meta(**overrides):
    data = {
        "schema_version": "1",
        "run_id": "run-selfcheck",
        "function": "event_plan",
        "template_version": "v1",
        "baseline": "v1",
        "run_type": "self-check",
        "gateway_mode": "stub",
        "feature_code": "ops.eval",
        "model": "stub-model",
        "seed": 7,
        "sample_count": 5,
        "request_count": 10,
        "dataset_path": "evals/datasets/event_plan.json",
        "dataset_sha256": "a" * 64,
        "dataset_version": "1.0",
        "commit": "0" * 40,
        "python": "3.11.9",
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:00:01Z",
        "duration_ms": 12.5,
        "exit_code": 0,
        "gate": {"status": "PASS", "passed": True, "reasons": [], "checks": []},
        "offline_only": True,
        "writeback": False,
        "reproduce": "python -m ops.evals run",
    }
    data.update(overrides)
    return data


def _run_file(tmp_path: Path, **overrides) -> Path:
    return _write(tmp_path, "run.json",
                  json.dumps(_valid_run_meta(**overrides), ensure_ascii=False))


def _safe_ctx():
    """一份最小但完整的报告上下文，用于 CSP / 转义断言。"""
    diffs = []
    for index in range(1, 6):
        diffs.append({
            "sample_id": "s" + str(index),
            "input_summary": "brief",
            "points": ["差异点"],
            "baseline_output": {"title": "A"},
            "target_output": {"title": "B"},
            "diff_score": 0.5,
        })
    results = []
    for index in range(1, 6):
        results.append({
            "version": "v1",
            "sample_id": "s" + str(index),
            "schema_ok": True,
            "checker_errors": [],
            "reference_issues": [],
            "scores": {"a": 4.0, "b": 3.0},
            "veto": False,
            "latency_ms": 12.5,
            "prompt_tokens": 10,
            "completion_tokens": 20,
        })
    metrics = {
        "schema_pass_rate": 0.9,
        "checker_error_rate": 0.1,
        "reference_issue_count": 1,
        "latency_avg_ms": 10.0,
        "latency_p95_ms": 20.0,
        "tokens_avg": 100,
        "veto_count": 0,
        "disagreement_count": 0,
        "dimension_means": {"d1": 3.0},
        "dimension_counts": {"d1": 2},
    }
    return {
        "run": {
            "run_id": "run-1",
            "function": "event_plan",
            "template_version": "v2",
            "baseline": "v1",
            "run_type": "comparison",
            "gateway_mode": "stub",
            "feature_code": "ops.eval",
            "model": "stub-model",
            "seed": 42,
            "sample_count": 5,
            "request_count": 10,
            "finished_at": "2026-01-01T00:00:00Z",
            "exit_code": 0,
        },
        "baseline": dict(metrics),
        "target": dict(metrics),
        "gate": {
            "status": "PASS",
            "reasons": [],
            "checks": [{"rule": "veto", "count": 0, "status": "pass"}],
        },
        "diffs": diffs,
        "disagreements": [{
            "sample_id": "s1",
            "dimension": "d1",
            "scores": {"a": 5.0, "b": 2.0},
            "delta": 3.0,
        }],
        "raters": {"a": "rater_a", "b": "rater_b"},
        "results": results,
        "dimensions": ["d1"],
        "request_sample": {"feature_code": "ops.eval", "messages": ["<omitted>"]},
    }


# ---------------------------------------------------------------------------
# 结构攻击
# ---------------------------------------------------------------------------


def test_duplicate_top_level_keys_rejected(tmp_path):
    path = _write(tmp_path, "run.json", '{"run_id": "a", "run_id": "b"}')
    with pytest.raises(InputError) as excinfo:
        safeload.safe_json_load(path, schema=None)
    message = str(excinfo.value)
    assert "重复键" in message
    assert "run.json" in message  # 错误信息带来源
    assert "run_id" not in message  # 不回显外部键名


def test_duplicate_nested_keys_rejected():
    payload = '{"run_id": "a", "gate": {"status": "PASS", "status": "FAIL"}}'
    with pytest.raises(InputError, match="重复键"):
        safeload.safe_json_loads(payload, schema=safeload.RUN_META_SCHEMA, source="run.json")


def test_class_injection_rejected_without_echo(tmp_path):
    path = _write(tmp_path, "run.json", json.dumps({
        "run_id": "a",
        "__class__": {"__reduce__": "os.system"},
    }))
    with pytest.raises(InputError) as excinfo:
        safeload.safe_json_load(path, schema=None)
    message = str(excinfo.value)
    assert "位置 run.json" in message
    assert "__class__" not in message
    assert "__reduce__" not in message


@pytest.mark.parametrize("key", ["__proto__", "constructor", "prototype", "__dict__",
                                 "__globals__", "__builtins__", "__wrapped__"])
def test_prototype_and_dunder_keys_rejected(key):
    payload = json.dumps({"run_id": "a", "nested": [{key: 1}]})
    with pytest.raises(InputError) as excinfo:
        safeload.safe_json_loads(payload, schema=None, source="dataset.json")
    assert "位置 dataset.json" in str(excinfo.value)
    assert key not in str(excinfo.value)


def test_deep_nesting_rejected(tmp_path):
    node = {}
    cursor = node
    for _ in range(40):
        cursor["n"] = {}
        cursor = cursor["n"]
    path = _write(tmp_path, "dataset.json", json.dumps({"function": "event_plan", "root": node}))
    with pytest.raises(InputError) as excinfo:
        safeload.safe_json_load(path, schema=safeload.DATASET_SCHEMA)
    message = str(excinfo.value)
    assert "嵌套层级超过上限 32" in message
    assert "位置 dataset.json" in message


def test_too_many_keys_rejected():
    payload = {"k" + str(index): index for index in range(9)}
    with pytest.raises(InputError, match="键总数超过上限 8"):
        safeload.safe_json_loads(json.dumps(payload), schema=None, source="x.json", max_keys=8)


def test_oversized_file_rejected(tmp_path):
    path = _write(tmp_path, "huge.json", "{\"a\": \"" + ("x" * 4096) + "\"}")
    with pytest.raises(InputError) as excinfo:
        safeload.safe_json_load(path, schema=None, max_bytes=1024)
    message = str(excinfo.value)
    assert "大小上限 1024 B" in message
    assert "huge.json" in message


def test_dangerous_key_never_enters_stats_or_error(tmp_path):
    path = _write(tmp_path, "run.json", json.dumps({"run_id": "a", "__proto__": {"polluted": True}}))
    stats = safeload.GuardStats()
    with pytest.raises(InputError) as excinfo:
        safeload.safe_json_load(path, schema=None, stats=stats)
    assert "__proto__" not in str(excinfo.value)
    assert "__proto__" not in "".join(stats.dropped_paths)
    assert "polluted" not in str(excinfo.value)


# ---------------------------------------------------------------------------
# 字段级 schema
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("score", ["0", "6", "-1", "5.5"])
def test_score_out_of_range_rejected(tmp_path, score):
    path = _write(tmp_path, "rater_a.csv",
                  "sample_id,dimension,score\ns1,d1," + score + "\n")
    with pytest.raises(DatasetError) as excinfo:
        load_rating_csv(path)
    message = str(excinfo.value)
    assert "rater_a.csv" in message or "数值" in message


def test_unknown_fields_dropped_but_counted(tmp_path):
    payload = _valid_run_meta()
    payload["extra_note"] = "<script>"
    payload["payload"] = 1
    path = _write(tmp_path, "run.json", json.dumps(payload, ensure_ascii=False))
    stats = safeload.GuardStats()
    data = safeload.safe_json_load(path, schema=safeload.RUN_META_SCHEMA, stats=stats)
    assert "extra_note" not in data and "payload" not in data
    assert stats.dropped_fields == 2
    assert all(item.endswith("<extra>") for item in stats.dropped_paths)
    assert "extra_note" not in "".join(stats.dropped_paths)


def test_bad_run_json_missing_field(tmp_path):
    path = _write(tmp_path, "run.json", json.dumps({"run_id": "a"}))
    with pytest.raises(InputError) as excinfo:
        safeload.load_run_meta(path)
    # schema 按字段顺序校验，schema_version 是第一个必需字段
    assert "缺少必需字段 run.json.schema_version" in str(excinfo.value)


def test_bad_run_json_wrong_type(tmp_path):
    path = _run_file(tmp_path, exit_code="0")
    with pytest.raises(InputError) as excinfo:
        safeload.load_run_meta(path)
    message = str(excinfo.value)
    assert "字段类型不合法" in message
    assert "run.json.exit_code" in message


def test_bad_run_json_enum_and_length(tmp_path):
    path = _run_file(tmp_path, baseline="v9")
    with pytest.raises(InputError, match="白名单"):
        safeload.load_run_meta(path)
    short = _run_file(tmp_path, dataset_sha256="abc")
    with pytest.raises(InputError) as excinfo:
        safeload.load_run_meta(short)
    assert "run.json.dataset_sha256" in str(excinfo.value)


def test_bad_csv_header_and_ragged_rows(tmp_path):
    missing = _write(tmp_path, "rater_a.csv", "sample_id,score\ns1,4\n")
    with pytest.raises(DatasetError, match="列") :
        load_rating_csv(missing)
    ragged = _write(tmp_path, "rater_b.csv",
                    "sample_id,dimension,score\ns1,d1,4,extra\n")
    with pytest.raises(DatasetError):
        load_rating_csv(ragged)
    duplicated = _write(tmp_path, "rater_c.csv",
                        "sample_id,dimension,score,score\ns1,d1,4,5\n")
    with pytest.raises(DatasetError):
        load_rating_csv(duplicated)


@pytest.mark.parametrize("score", ["1e0", "+2", ".5", "3.", "nan", "inf"])
def test_rating_score_must_be_canonical_decimal(tmp_path, score):
    """shape 白名单：CSV 单元格是字符串，score 只收 [0-9]+(\.[0-9]+)?，再校验 1-5。"""
    path = _write(tmp_path, "rater_a.csv",
                  "sample_id,dimension,score\ns1,d1," + score + "\n")
    # 指数/正号/前导小数点/末尾小数点由十进制语法拦截；nan/inf 先被 1-5 区间拦截。
    with pytest.raises(DatasetError):
        load_rating_csv(path)


def test_unknown_rating_columns_ignored_and_recorded(tmp_path):
    path = _write(tmp_path, "rater_a.csv",
                  "sample_id,dimension,score,mystery\ns1,d1,3.0,x\n")
    table = load_rating_csv(path)
    assert table.dropped_columns == ("mystery",)
    assert len(table.rows) == 1 and table.rows[0].score == 3.0


# ---------------------------------------------------------------------------
# 正常输入与报告侧
# ---------------------------------------------------------------------------


def test_valid_datasets_and_templates_pass():
    assert len(DATASETS) == 3
    for path in DATASETS:
        data = safeload.load_dataset_json(path)
        assert data["function"] in safeload.FUNCTIONS
        assert data["samples"], path.name
    templates = safeload.load_templates_json(TEMPLATES)
    assert set(templates["versions"]) == {"v1", "v2"}
    assert set(templates["versions"]["v1"]["functions"]) == set(safeload.FUNCTIONS)


def test_valid_run_json_files_pass():
    assert len(RUN_METAS) >= 5
    for path in RUN_METAS:
        data = safeload.load_run_meta(path)
        assert data["exit_code"] in (0, 1, 2)
        assert isinstance(data["gate"], dict)


def test_report_has_csp_meta():
    rendered = render_html(_safe_ctx())
    assert 'http-equiv="Content-Security-Policy"' in rendered
    assert "default-src 'none'" in rendered
    assert "script-src 'none'" in rendered
    assert "object-src 'none'" in rendered


def test_injection_payloads_are_escaped():
    ctx = _safe_ctx()
    ctx["run"]["run_id"] = "run-" + SCRIPT
    ctx["diffs"][0]["sample_id"] = IMG
    ctx["results"][0]["sample_id"] = SCRIPT
    ctx["results"][0]["checker_errors"] = [IMG]
    ctx["gate"]["reasons"] = [SCRIPT + IMG]
    rendered = render_html(ctx)
    lowered = rendered.lower()
    assert "<script" not in lowered
    assert "<img" not in lowered
    # onerror 文本仍在，但已处于转义后的文本节点里（< 变成 &lt;，无法成标签）
    assert "&lt;script&gt;" in rendered
    assert "&lt;img" in rendered
