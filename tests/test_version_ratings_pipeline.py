"""r20：评分 CSV 按版本分别读取 + 逐样本配对 + 版本独立 veto。"""

import csv
import json
from pathlib import Path

from ops.evals import runner
from ops.evals.runner import RunOptions, execute

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "evals" / "templates" / "registry.json"
HEADER = ("sample_id", "template_version", "dimension", "score", "veto", "note")


def write_dataset(tmp_path):
    payload = {
        "function": "event_plan",
        "dataset_version": "1.0",
        "dimensions": ["relevance"],
        "samples": [
            {"id": "a-1", "input": {"brief": "新客拉新 A"}, "checks": {"keywords": []}},
            {"id": "a-2", "input": {"brief": "老客复购 B"}, "checks": {"keywords": []}},
        ],
    }
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def write_ratings(path, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADER)
        for row in rows:
            writer.writerow(row)
    return path


def make_ratings(tmp_path):
    # 只有 a-1/relevance 在 v2 被下调 1.0；a-2 两版同分。
    a = write_ratings(tmp_path / "rater_a.csv", [
        ("a-1", "v1", "relevance", "4.0", "0", ""),
        ("a-1", "v2", "relevance", "3.0", "1", "事实错误"),
        ("a-2", "v1", "relevance", "2.0", "0", ""),
        ("a-2", "v2", "relevance", "2.0", "0", ""),
    ])
    b = write_ratings(tmp_path / "rater_b.csv", [
        ("a-1", "v1", "relevance", "4.0", "0", ""),
        ("a-1", "v2", "relevance", "3.0", "0", ""),
        ("a-2", "v1", "relevance", "2.0", "0", ""),
        ("a-2", "v2", "relevance", "2.0", "0", ""),
    ])
    return a, b


def run_pair(tmp_path, template_version="v2", baseline="v1", run_id="paired"):
    a, b = make_ratings(tmp_path)
    options = RunOptions(
        function="event_plan",
        template_version=template_version,
        baseline=baseline,
        dataset_path=write_dataset(tmp_path),
        templates_path=TEMPLATES,
        out_dir=tmp_path / "runs",
        ratings_a=a,
        ratings_b=b,
        run_id=run_id,
        quiet=True,
    )
    return execute(options)


def test_ratings_csv_is_loaded_and_merged_once_per_version(tmp_path, monkeypatch):
    loads = []
    merges = []
    real_load = runner.load_rating_csv
    real_merge = runner.merge_ratings

    def spy_load(path, rater="rater_a"):
        loads.append(Path(path).name)
        return real_load(path, rater)

    def spy_merge(tables, version, function=None):
        merges.append((version, len(tables)))
        return real_merge(tables, version, function)

    monkeypatch.setattr(runner, "load_rating_csv", spy_load)
    monkeypatch.setattr(runner, "merge_ratings", spy_merge)
    run_pair(tmp_path)

    assert loads.count("rater_a.csv") == 2
    assert loads.count("rater_b.csv") == 2
    assert merges == [("v1", 2), ("v2", 2)]


def test_only_one_sample_dimension_contributes_delta_and_veto_is_per_version(tmp_path):
    outcome = run_pair(tmp_path, run_id="paired-v2-v1")
    results = [json.loads(line) for line in
               (outcome.run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    by_key = {(item["version"], item["sample_id"]): item for item in results}

    assert outcome.baseline_metrics["dimension_means"]["relevance"] == 3.0
    assert outcome.target_metrics["dimension_means"]["relevance"] == 2.5
    assert outcome.baseline_metrics["veto_count"] == 0
    assert outcome.target_metrics["veto_count"] == 1

    assert by_key[("v1", "a-1")]["scores"]["relevance"] == 4.0
    assert by_key[("v2", "a-1")]["scores"]["relevance"] == 3.0
    assert by_key[("v1", "a-1")]["veto"] is False
    assert by_key[("v2", "a-1")]["veto"] is True
    # 未下调的样本两版完全同分，均分差只能由 a-1 贡献。
    assert by_key[("v1", "a-2")]["scores"]["relevance"] == 2.0
    assert by_key[("v2", "a-2")]["scores"]["relevance"] == 2.0
    assert outcome.target_metrics["dimension_means"]["relevance"] - \
        outcome.baseline_metrics["dimension_means"]["relevance"] == -0.5

    report = (outcome.run_dir / "report.md").read_text(encoding="utf-8")
    assert "relevance 4.00 → 3.00（-1.00）" in report
    assert report.index("· a-1 ·") < report.index("· a-2 ·")


def test_v1_vs_v1_with_same_csv_stays_zero_delta(tmp_path):
    outcome = run_pair(tmp_path, template_version="v1", baseline="v1", run_id="paired-v1-v1")
    assert outcome.exit_code == 0
    assert outcome.baseline_metrics["dimension_means"]["relevance"] == 3.0
    assert outcome.target_metrics["dimension_means"]["relevance"] == 3.0
    assert outcome.baseline_metrics["veto_count"] == 0
    assert outcome.target_metrics["veto_count"] == 0
    report = (outcome.run_dir / "report.md").read_text(encoding="utf-8")
    assert "同版本，无差异点" in report
