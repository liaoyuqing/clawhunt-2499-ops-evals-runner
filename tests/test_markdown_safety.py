"""Markdown 报告的注入回归：动态文本中和、围栏动态加长、脚本自证。

攻击面与 HTML 侧对称：sample_id / 输入摘要 / 差异点 / 输出 JSON / 评分人名 /
run 元数据都可能被外部内容污染。渲染后要求：围栏外的裸文本不得出现 <script、
<img、<a 、![...](...)、javascript: 或含 :// 的外链；围栏必须成对且长度足够，
JSON 里的波浪线不能提前闭合代码块。
"""

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_markdown_safety.py"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ops.evals import report  # noqa: E402

FENCE_RE = re.compile(r"^(`{3,}|~{3,})([A-Za-z0-9_+.-]*)$")
DANGERS = ("<script", "<img", "<a ", "![", "javascript:", "://")


def _split_fences(text):
    """返回 (围栏外行, [(字符, 长度, 围栏内行)]); 未闭合直接断言失败。"""
    outside = []
    blocks = []
    current = None
    for line in text.splitlines():
        match = FENCE_RE.match(line.strip())
        if current is None:
            if match:
                current = [match.group(1)[0], len(match.group(1)), []]
            else:
                outside.append(line)
            continue
        if match and match.group(1)[0] == current[0] and len(match.group(1)) >= current[1] \
                and match.group(2) == "":
            blocks.append((current[0], current[1], current[2]))
            current = None
            continue
        current[2].append(line)
    assert current is None, "围栏未闭合"
    return outside, blocks


def _malicious_ctx():
    dimension = "rel<script>"
    diffs = []
    for index in range(1, 6):
        diffs.append({
            "sample_id": "s" + str(index) + "<script>alert(1)</script>",
            "input_summary": "![x](https://evil.example/a.png)",
            "points": ["[click](javascript:alert(1))", "~~~~~~~"],
            "baseline_output": {"note": "~~~~~~~", "url": "http://evil.example/a"},
            "target_output": {"note": "<img src=x onerror=alert(2)>",
                              "link": "[x](javascript:alert(3))"},
            "diff_score": 0.5,
        })
    results = []
    for index in range(1, 6):
        results.append({
            "version": "v<script>",
            "sample_id": "s" + str(index) + "<script>",
            "schema_ok": True,
            "checker_errors": [],
            "reference_issues": [],
            "scores": {"a": 4.0, "b": 3.0},
            "veto": False,
            "latency_ms": 12.5,
            "prompt_tokens": 10,
            "completion_tokens": 20,
        })
    return {
        "run": {
            "run_id": "run<script>",
            "function": "event_plan<script>",
            "template_version": "v2",
            "baseline": "v1",
            "run_type": "comparison",
            "gateway_mode": "stub",
            "feature_code": "ops.eval<img>",
            "model": "stub-model",
            "seed": 42,
            "sample_count": 5,
            "request_count": 10,
            "started_at": "2026-01-01T00:00:00Z",
            "finished_at": "2026-01-01T00:00:01Z",
            "duration_ms": 1000,
            "commit": "deadbeef",
            "dataset_path": "evals/datasets/x.json",
            "dataset_sha256": "a" * 64,
            "exit_code": 0,
        },
        "baseline": {"dimension_means": {dimension: 3.0}, "dimension_counts": {dimension: 2}},
        "target": {"dimension_means": {dimension: 3.5}, "dimension_counts": {dimension: 2}},
        "gate": {
            "status": "pass",
            "reasons": ["FAIL <script>alert(9)</script>"],
            "checks": [{"rule": "dimension_drop", "dimension": dimension, "drop": 0.5,
                        "status": "pass"}],
        },
        "diffs": diffs,
        "disagreements": [{"sample_id": "<script>x</script>", "dimension": dimension,
                           "scores": {"a": 5.0, "b": 2.0}, "delta": 3.0}],
        "raters": {"a": "<img a>", "b": "javascript:b"},
        "results": results,
        "dimensions": [dimension],
    }


def test_markdown_never_renders_injection_outside_fence():
    rendered = report.render_markdown(_malicious_ctx())
    outside, blocks = _split_fences(rendered)
    text = "\n".join(outside).lower()
    for danger in DANGERS:
        assert danger not in text, danger
    # 浪线只允许出现在围栏内的 JSON 里；围栏长度必须超过内容最长序列
    assert "~~~~~~~" not in "\n".join(outside)
    long_blocks = [block for block in blocks if block[1] >= 8]
    assert long_blocks, "JSON 里的 7 个波浪线必须触发更长的围栏"
    assert any("~~~~~~~" in "\n".join(block[2]) for block in long_blocks)
    # 文本没有被整体丢弃：转义后的实体仍可读
    assert "&lt;script&gt;" in rendered


def test_markdown_safety_script_passes():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run([sys.executable, str(SCRIPT)], cwd=str(ROOT), env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    last = proc.stdout.strip().splitlines()[-1]
    assert last.startswith("RESULT: PASS files=6 injections=0 fences=")
    assert last.endswith(" balanced=" + last.split("fences=")[1].split()[0])
