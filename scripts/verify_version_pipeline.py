#!/usr/bin/env python
"""r20 自证：评分 CSV 按版本分别读取、逐样本配对、veto 分版本，引用片段精确匹配。

不联网、不依赖外部模型；只构造临时 CSV/评测集并走真实 runner 与 checks。
末行固定为 RESULT: PASS/FAIL，供 evidence 日志与复核脚本 grep。
"""

from __future__ import annotations

import csv
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ops.evals import runner  # noqa: E402
from ops.evals.checks import check_references  # noqa: E402
from ops.evals.models import Sample  # noqa: E402
from ops.evals.runner import RunOptions, execute  # noqa: E402
from ops.evals.safeload import safe_jsonl_load  # noqa: E402

HEADER = ("sample_id", "template_version", "dimension", "score", "veto", "note")


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADER)
        writer.writerows(rows)


def build_case(root):
    dataset = {
        "function": "event_plan",
        "dataset_version": "1.0",
        "dimensions": ["relevance"],
        "samples": [
            {"id": "a-1", "input": {"brief": "新客拉新 A"}, "checks": {"keywords": []}},
            {"id": "a-2", "input": {"brief": "老客复购 B"}, "checks": {"keywords": []}},
        ],
    }
    dataset_path = root / "dataset.json"
    dataset_path.write_text(json.dumps(dataset, ensure_ascii=False), encoding="utf-8")
    write_csv(root / "rater_a.csv", [
        ("a-1", "v1", "relevance", "4.0", "0", ""),
        ("a-1", "v2", "relevance", "3.0", "1", "事实错误"),
        ("a-2", "v1", "relevance", "2.0", "0", ""),
        ("a-2", "v2", "relevance", "2.0", "0", ""),
    ])
    write_csv(root / "rater_b.csv", [
        ("a-1", "v1", "relevance", "4.0", "0", ""),
        ("a-1", "v2", "relevance", "3.0", "0", ""),
        ("a-2", "v1", "relevance", "2.0", "0", ""),
        ("a-2", "v2", "relevance", "2.0", "0", ""),
    ])
    return dataset_path


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        dataset_path = build_case(root)
        loads = []
        merges = []
        real_load = runner.load_rating_csv
        real_merge = runner.merge_ratings

        def spy_load(path, rater="rater_a"):
            loads.append(Path(path).name)
            return real_load(path, rater)

        def spy_merge(tables, version, function=None):
            merges.append(version)
            return real_merge(tables, version, function)

        runner.load_rating_csv = spy_load
        runner.merge_ratings = spy_merge
        try:
            outcome = execute(RunOptions(
                function="event_plan",
                template_version="v2",
                baseline="v1",
                dataset_path=dataset_path,
                templates_path=ROOT / "evals" / "templates" / "registry.json",
                out_dir=root / "runs",
                ratings_a=root / "rater_a.csv",
                ratings_b=root / "rater_b.csv",
                run_id="r20-pipeline",
                quiet=True,
            ))
        finally:
            runner.load_rating_csv = real_load
            runner.merge_ratings = real_merge

        assert loads.count("rater_a.csv") == 2, loads
        assert loads.count("rater_b.csv") == 2, loads
        assert merges == ["v1", "v2"], merges
        assert outcome.baseline_metrics["dimension_means"]["relevance"] == 3.0
        assert outcome.target_metrics["dimension_means"]["relevance"] == 2.5
        assert outcome.baseline_metrics["veto_count"] == 0
        assert outcome.target_metrics["veto_count"] == 1

        report = (outcome.run_dir / "report.md").read_text(encoding="utf-8")
        assert "relevance 4.00 → 3.00（-1.00）" in report
        results = safe_jsonl_load(outcome.run_dir / "results.jsonl")
        by_key = {(item["version"], item["sample_id"]): item for item in results}
        assert by_key[("v2", "a-2")]["scores"]["relevance"] == 2.0
        assert by_key[("v2", "a-1")]["veto"] is True

        body = Sample(id="ms-1", input={"sources": [
            {"id": "S-1", "title": "预算材料", "excerpt": "总预算不超过 30 万元"},
            {"id": "S-2", "title": "排期材料", "excerpt": "10 月 20 日完成素材定稿"},
        ]}, expected_points=[], checks={})
        assert check_references(
            {"citations": ["S-1"], "citation_quotes": {"S-1": "总预算不超过 30 万元"}}, body) == []
        assert check_references(
            {"citations": ["S-1"], "citation_quotes": {"S-1": "10 月 20 日完成素材定稿"}}, body
        ) == ["引用片段与来源不一致: S-1"]

    print("case: only a-1/relevance differs between v1 and v2; a-2 unchanged")
    print("loads: rater_a=2 rater_b=2 (v1, v2 each read once)")
    print("merge: v1, v2 separately")
    print("means: baseline=3.00 target=2.50 delta=-0.50")
    print("veto: baseline=0 target=1 (version-scoped row)")
    print("citation_quote: exact match PASS; cross-source quote FAIL")
    print("RESULT: PASS per_version_loads=4 merged_versions=2 sample_delta=-0.50 "
          "veto_v1=0 veto_v2=1 citation_exact=pass citation_mismatch=caught")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
