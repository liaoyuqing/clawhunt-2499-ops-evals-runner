"""默认 CLI 原样跑：stub 必须版本感知，v2-vs-v1 有非零差异，v1-vs-v1 仍零差异。

预检第四轮曾判断「stub 对两版生成完全相同的输出」，实际 StubGateway 以
call.template_version 分支；这组用例把默认命令（不传 --gateway）的行为钉在测试里，
避免后续改动把版本差异抹平而不被发觉。
"""

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIM_ROW = re.compile(
    r"^\| (relevance|completeness|actionability) \| [\d.]+ \| [\d.]+ \| ([+-]?[\d.]+) \|",
    re.MULTILINE,
)


def run_default_cli(tmp_path, target, baseline, run_id):
    """与 README 主命令一致：只给 function/版本，不传 --gateway（默认 stub）。"""
    out_dir = tmp_path / "runs"
    command = [
        sys.executable, "-m", "ops.evals", "run",
        "--function", "event_plan",
        "--template-version", target,
        "--baseline", baseline,
        "--out", str(out_dir),
        "--run-id", run_id,
    ]
    proc = subprocess.run(
        command, cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return out_dir / run_id


def read_dimension_deltas(report_md):
    rows = DIM_ROW.findall(report_md)
    assert {name for name, _ in rows} == {"relevance", "completeness", "actionability"}, rows
    return {name: float(delta) for name, delta in rows}


def test_default_cli_v2_vs_v1_differs_and_passes(tmp_path):
    run_dir = run_default_cli(tmp_path, "v2", "v1", "default-v2-vs-v1")
    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    report_md = (run_dir / "report.md").read_text(encoding="utf-8")
    report_html = (run_dir / "report.html").read_text(encoding="utf-8")

    assert meta["gateway_mode"] == "stub"
    assert meta["run_type"] == "comparison"
    assert meta["request_count"] == 40
    assert meta["exit_code"] == 0
    assert meta["gate"]["status"] == "PASS"
    assert report_html.count('data-diff-card="') == 5

    deltas = read_dimension_deltas(report_md)
    assert all(delta > 0 for delta in deltas.values()), deltas

    rows = [json.loads(line) for line in
            (run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    v1 = {row["sample_id"]: row["output"] for row in rows if row["version"] == "v1"}
    v2 = {row["sample_id"]: row["output"] for row in rows if row["version"] == "v2"}
    assert len(v1) == len(v2) == 20
    assert all(v2[sample_id] != v1[sample_id] for sample_id in v2), "两版输出不应完全相同"
    assert all(set(v1[sample_id]) < set(v2[sample_id]) for sample_id in v2), "v2 应在 v1 上补齐字段"


def test_default_cli_v1_vs_v1_stays_zero_delta(tmp_path):
    run_dir = run_default_cli(tmp_path, "v1", "v1", "default-v1-vs-v1")
    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    report_md = (run_dir / "report.md").read_text(encoding="utf-8")
    report_html = (run_dir / "report.html").read_text(encoding="utf-8")

    assert meta["gateway_mode"] == "stub"
    assert meta["run_type"] == "self-check"
    assert meta["exit_code"] == 0
    assert meta["gate"]["status"] == "PASS"
    assert report_html.count('data-diff-card="') == 5
    deltas = read_dimension_deltas(report_md)
    assert all(delta == 0.0 for delta in deltas.values()), deltas

    rows = [json.loads(line) for line in
            (run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 20
    assert all(row["version"] == "v1" for row in rows)
    v1 = {row["sample_id"]: row["output"] for row in rows}
    assert len(v1) == 20
    assert all(row["output"] == v1[row["sample_id"]] for row in rows), "自检各条输出必须稳定"
