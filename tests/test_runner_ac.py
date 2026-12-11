"""端到端验收单测：AC1 自检零差值、AC2 维度下调判 FAIL、AC3 并排 5 例、AC4 归集码。"""

import csv
import json
import re
from pathlib import Path

import pytest

from ops.evals.cli import main
from ops.evals.errors import DatasetError
from ops.evals.runner import RunOptions, execute

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "evals" / "datasets" / "event_plan.json"
TEMPLATES = ROOT / "evals" / "templates" / "registry.json"
RATINGS = ROOT / "evals" / "ratings" / "event_plan"


def run(tmp_path, template_version="v2", baseline="v1", ratings=RATINGS, run_id=None):
    options = RunOptions(
        function="event_plan",
        template_version=template_version,
        baseline=baseline,
        dataset_path=DATASET,
        templates_path=TEMPLATES,
        out_dir=tmp_path / "runs",
        ratings_a=ratings / "rater_a.csv",
        ratings_b=ratings / "rater_b.csv",
        run_id=run_id,
        quiet=True,
    )
    return execute(options)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_jsonl(path):
    text = Path(path).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def paired_card_outputs(html):
    """抽出每张差异卡左右两栏的 <pre> 文本，用于判断同版/异版。"""
    cards = html.split('<article class="diff-card"')[1:]
    pairs = []
    for card in cards:
        base = re.search(r'<div class="col baseline"><h4>[^<]*</h4><pre>(.*?)</pre>', card, re.S)
        target = re.search(r'<div class="col target"><h4>[^<]*</h4><pre>(.*?)</pre>', card, re.S)
        assert base and target, card[:200]
        pairs.append((base.group(1), target.group(1)))
    return pairs


def downgrade_dimension(source_dir, target_dir, dimension, drop=0.5):
    """把目标版本某一维度的分数整体下调，制造可复现的维度回退。"""
    target_dir.mkdir(parents=True, exist_ok=True)
    for name in ("rater_a.csv", "rater_b.csv"):
        with (source_dir / name).open("r", encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        fields = list(rows[0].keys())
        baseline = {(row["sample_id"], row["dimension"]): float(row["score"])
                    for row in rows if row["template_version"] == "v1"}
        for row in rows:
            if row["template_version"] == "v2" and row["dimension"] == dimension:
                base = baseline[(row["sample_id"], row["dimension"])]
                row["score"] = str(max(1.0, round(base - drop, 4)))
        with (target_dir / name).open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
    return target_dir


# ---- AC1：v1 vs v1 自检，各维度差值必须为 0 ----


def test_ac1_self_check_passes_with_zero_delta(tmp_path):
    outcome = run(tmp_path, "v1", "v1")
    meta = read_json(outcome.run_dir / "run.json")
    assert outcome.exit_code == 0
    assert meta["gate"]["status"] == "PASS"
    assert meta["exit_code"] == 0
    assert meta["request_count"] == 20
    for check in meta["gate"]["checks"]:
        if check["rule"] == "dimension_drop":
            assert abs(check["drop"]) < 1e-9, check
    report = (outcome.run_dir / "report.md").read_text(encoding="utf-8")
    for dimension in ("relevance", "completeness", "actionability"):
        row = [line for line in report.splitlines() if line.startswith("| " + dimension + " |")][0]
        assert "| 0.00 |" in row and "持平" in row, row
    assert meta["run_type"] == "self-check"
    assert "运行类型：自检（基线=目标，v1）" in report
    assert "## 4. 自检并排样例（前 5 个，基线=目标）" in report
    assert report.count("### 样例 ") == 5
    assert report.count("自检 · 基线=目标 · 差异分 0.00") == 5
    assert report.count("- （同版本，无差异点）") == 5
    html = (outcome.run_dir / "report.html").read_text(encoding="utf-8")
    assert 'data-run-type="self-check"' in html
    assert html.count('class="diff-card"') == 5
    assert html.count('data-diff-card="') == 5
    assert html.count("自检 · 基线=目标 · 差异分 0.00") == 5
    assert html.count("<li>（同版本，无差异点）</li>") == 5
    pairs = paired_card_outputs(html)
    assert len(pairs) == 5
    assert all(left == right for left, right in pairs), "自检左右必须是同一份输出"
    assert len(read_jsonl(outcome.run_dir / "results.jsonl")) == 20


def test_ac1_self_check_results_are_byte_identical(tmp_path):
    first = run(tmp_path, "v1", "v1", run_id="self-a")
    second = run(tmp_path, "v1", "v1", run_id="self-b")
    left = read_jsonl(first.run_dir / "results.jsonl")
    right = read_jsonl(second.run_dir / "results.jsonl")
    assert [item["output"] for item in left] == [item["output"] for item in right]
    assert [item["scores"] for item in left] == [item["scores"] for item in right]


# ---- AC2：某维度下调 0.5 后判 FAIL，退出码 1 ----


def test_ac2_dimension_downgrade_fails_gate(tmp_path):
    ratings = downgrade_dimension(RATINGS, tmp_path / "ratings", "relevance")
    outcome = run(tmp_path, "v2", "v1", ratings=ratings)
    meta = read_json(outcome.run_dir / "run.json")
    assert outcome.exit_code == 1
    assert meta["gate"]["status"] == "FAIL"
    assert meta["exit_code"] == 1
    assert abs(outcome.baseline_metrics["dimension_means"]["relevance"]
               - outcome.target_metrics["dimension_means"]["relevance"] - 0.5) < 1e-6
    assert any("relevance" in reason for reason in meta["gate"]["reasons"])
    report = (outcome.run_dir / "report.md").read_text(encoding="utf-8")
    assert "FAIL" in report
    assert "relevance" in report


def test_ac2_cli_exit_code_is_one_on_failure(tmp_path):
    ratings = downgrade_dimension(RATINGS, tmp_path / "ratings", "completeness")
    code = main(["run", "--function", "event_plan",
                 "--template-version", "v2", "--baseline", "v1",
                 "--dataset", str(DATASET), "--templates", str(TEMPLATES),
                 "--out", str(tmp_path / "cli"),
                 "--ratings-a", str(ratings / "rater_a.csv"),
                 "--ratings-b", str(ratings / "rater_b.csv"),
                 "--quiet"])
    assert code == 1


# ---- AC3：报告展示差异最大的 5 个样例并排 ----


def test_ac3_report_shows_five_paired_diffs(tmp_path):
    outcome = run(tmp_path)
    html = (outcome.run_dir / "report.html").read_text(encoding="utf-8")
    markdown = (outcome.run_dir / "report.md").read_text(encoding="utf-8")
    meta = read_json(outcome.run_dir / "run.json")
    assert meta["run_type"] == "comparison"
    assert 'data-run-type="comparison"' in html
    assert "运行类型：对比（v1 → v2）" in markdown
    assert html.count('class="diff-card"') == 5
    assert 'data-diff-card="5"' in html
    assert 'data-diff-card="6"' not in html
    assert markdown.count("### 样例 ") == 5
    assert "基线 v1 输出" in markdown and "目标 v2 输出" in markdown
    assert "差异最大的 5 个样例" in markdown
    pairs = paired_card_outputs(html)
    assert len(pairs) == 5
    assert all(left != right for left, right in pairs), "对比报告左右必须不同"


def test_ac3_html_is_single_file_with_inline_css(tmp_path):
    outcome = run(tmp_path)
    html = (outcome.run_dir / "report.html").read_text(encoding="utf-8")
    assert "<style>" in html
    assert "<script" not in html.lower()
    assert "https://" not in html and "http://" not in html
    assert "<link" not in html.lower()
    assert html.count("<article") == 5


# ---- AC4：请求体归集码 ops.eval，用量可归类 ----


def test_ac4_every_request_uses_ops_eval_feature_code(tmp_path):
    outcome = run(tmp_path)
    log = read_jsonl(outcome.run_dir / "gateway_requests.jsonl")
    assert len(log) == 40
    for entry in log:
        assert entry["feature_code"] == "ops.eval"
        assert entry["request"]["feature_code"] == "ops.eval"
        assert entry["request"]["metadata"]["billing_feature"] == "ops.eval"
        assert entry["request"]["tags"][0] == "ops.eval"
        assert entry["request"]["metadata"]["sample_id"] == entry["sample_id"]
    meta = read_json(outcome.run_dir / "run.json")
    assert meta["feature_code"] == "ops.eval"
    assert meta["offline_only"] is True
    assert meta["writeback"] is False


def test_ac4_usage_is_grouped_per_function_and_version(tmp_path):
    outcome = run(tmp_path)
    meta = read_json(outcome.run_dir / "run.json")
    target = outcome.target_metrics
    baseline = outcome.baseline_metrics
    assert target["total_tokens"] > 0 and baseline["total_tokens"] > 0
    assert target["rated_sample_count"] == 20
    assert meta["gateway_mode"] == "stub"
    assert "ops.eval" in (outcome.run_dir / "report.md").read_text(encoding="utf-8")


# ---- 运行错误统一返回 2 ----


def test_missing_dataset_exits_with_two(tmp_path):
    code = main(["run", "--function", "event_plan",
                 "--dataset", str(tmp_path / "missing.json"),
                 "--out", str(tmp_path / "out"), "--quiet"])
    assert code == 2


def test_unknown_template_version_exits_with_two(tmp_path):
    code = main(["run", "--function", "event_plan", "--template-version", "v9",
                 "--dataset", str(DATASET), "--templates", str(TEMPLATES),
                 "--out", str(tmp_path / "out"), "--quiet"])
    assert code == 2


def test_http_mode_without_url_exits_with_two(tmp_path, monkeypatch):
    monkeypatch.delenv("OPS_EVAL_GATEWAY_URL", raising=False)
    code = main(["run", "--function", "event_plan", "--gateway", "http",
                 "--dataset", str(DATASET), "--templates", str(TEMPLATES),
                 "--out", str(tmp_path / "out"), "--quiet"])
    assert code == 2


def test_dataset_function_mismatch_exits_with_two(tmp_path, monkeypatch):
    monkeypatch.delenv("OPS_EVAL_GATEWAY_MODE", raising=False)
    options = RunOptions(function="channel_copy", dataset_path=DATASET,
                         templates_path=TEMPLATES, out_dir=tmp_path / "out", quiet=True)
    with pytest.raises(Exception) as info:
        execute(options)
    assert info.value.__class__.__name__ == "ConfigError"
    assert getattr(info.value, "exit_code", None) == 2


def test_run_id_collision_gets_unique_suffix(tmp_path):
    first = run(tmp_path, run_id="fixed")
    second = run(tmp_path, run_id="fixed")
    assert first.run_id == "fixed"
    assert second.run_id == "fixed-2"
    assert first.run_dir != second.run_dir


def test_artifacts_use_lf_line_endings(tmp_path):
    """产物统一 LF：评分 CSV 钉了哈希、报告按字节比对，CRLF 会让不同平台生成的文件不一致。"""
    outcome = run(tmp_path, run_id="lf-check")
    for name in ("results.jsonl", "report.md", "report.html", "run.json", "gateway_requests.jsonl"):
        data = (outcome.run_dir / name).read_bytes()
        assert b"\r\n" not in data, name
