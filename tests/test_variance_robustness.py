"""波动鲁棒性的回归：抖动网关下同模板恒 0、退化目标必被抓、对抗文本安全渲染。

与 scripts/verify_variance_robustness.py 互补：脚本给的是 12 seed 的完整矩阵，
这里锁住它的关键不变量，防止以后把抖动写成「每次随机」而悄悄破坏基线可比性，
或把退化样例的阈值放宽到抓不住 0.5 的落差。
"""

import json
import os
import subprocess
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "verify_variance_robustness.py"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ops.evals import report  # noqa: E402
from ops.evals.runner import RunOptions, execute  # noqa: E402
from ops.evals.test_support import downgrade_ratings  # noqa: E402
from scripts import verify_variance_robustness as variance  # noqa: E402

RATINGS = ROOT / "evals" / "ratings" / "event_plan"


def _call(seed=1, version="v1", sample_id="s1"):
    return types.SimpleNamespace(
        seed=seed,
        function="event_plan",
        template_version=version,
        model="jitter-model",
        messages=[{"role": "user", "content": "生成活动方案"}],
        temperature=0.0,
        run_id="run-1",
        sample=types.SimpleNamespace(id=sample_id,
                                    input={"brief": "周末会员日", "goal_hint": "拉新", "audience": "会员"},
                                    checks={"keywords": ["拉新", "会员", "复购"]}),
    )


def _execute(tmp, seed, target, baseline, gateway, ratings_dir, run_id):
    options = RunOptions(
        function="event_plan",
        template_version=target,
        baseline=baseline,
        dataset_path=ROOT / "evals" / "datasets" / "event_plan.json",
        templates_path=ROOT / "evals" / "templates" / "registry.json",
        out_dir=Path(tmp),
        gateway_mode="jitter",
        gateway=gateway,
        seed=seed,
        ratings_a=Path(ratings_dir) / "rater_a.csv",
        ratings_b=Path(ratings_dir) / "rater_b.csv",
        run_id=run_id,
        quiet=True,
    )
    return execute(options)


def _drops(gate):
    return {item["dimension"]: float(item["drop"]) for item in gate.get("checks", [])
            if item.get("rule") == "dimension_drop" and item.get("dimension")}


def test_jitter_is_deterministic_per_key_and_seed_sensitive():
    gateway = variance.JitterGateway()
    first = gateway.generate(_call(seed=4, sample_id="s7"))
    second = gateway.generate(_call(seed=4, sample_id="s7"))
    assert first.output == second.output
    assert first.usage == second.usage
    assert first.latency_ms == second.latency_ms
    assert first.request_id == second.request_id
    other = gateway.generate(_call(seed=5, sample_id="s7"))
    assert other.output != first.output or other.latency_ms != first.latency_ms
    # 噪声只由 seed/function/version/sample 决定，换样例也必须可能不同
    moved = [gateway.generate(_call(seed=4, sample_id="s" + str(i))).output for i in range(1, 6)]
    assert len({json.dumps(item, sort_keys=True, ensure_ascii=False) for item in moved}) > 1


def test_same_template_runs_stay_byte_identical():
    with tempfile.TemporaryDirectory() as tmp:
        one = _execute(tmp, 3, "v1", "v1", variance.JitterGateway(), RATINGS, "same-a")
        two = _execute(tmp, 3, "v1", "v1", variance.JitterGateway(), RATINGS, "same-b")
        assert one.exit_code == 0
        assert one.gate["status"] == "PASS"
        drops = _drops(one.gate)
        assert len(drops) == 3 and all(abs(value) < 1e-12 for value in drops.values())
        assert (one.run_dir / "results.jsonl").read_bytes() == (two.run_dir / "results.jsonl").read_bytes()


def test_degraded_target_is_caught_under_jitter():
    with tempfile.TemporaryDirectory() as tmp:
        ratings = Path(tmp) / "degraded"
        changed = downgrade_ratings(RATINGS, ratings, "relevance", 0.5)
        assert changed == 40
        for seed in (1, 7):
            outcome = _execute(tmp, seed, "v2", "v1", variance.JitterGateway(degrade_target=True),
                               ratings, "degraded-s" + str(seed))
            assert outcome.exit_code == 1
            assert outcome.gate["status"] == "FAIL"
            assert abs(_drops(outcome.gate)["relevance"] - 0.5) < 1e-9
            reasons = " ".join(outcome.gate["reasons"])
            assert "relevance" in reasons and "0.500" in reasons


def test_adversarial_render_has_no_bare_script():
    context = variance.adversarial_context()
    html = report.render_html(context)
    markdown = report.render_markdown(context)
    assert "<script" not in html.lower()
    assert variance._script_outside_fence(markdown) == []
    assert variance._fences_balanced(markdown)
    assert "&lt;script&gt;" in markdown


def test_variance_script_passes():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "variance.log"
        proc = subprocess.run([sys.executable, str(SCRIPT), "--log", str(log)], cwd=str(ROOT),
                              env=env, capture_output=True, text=True, encoding="utf-8",
                              errors="replace")
        assert proc.returncode == 0, proc.stdout + proc.stderr
        last = proc.stdout.strip().splitlines()[-1]
        assert last == ("RESULT: PASS seeds=12 same_template_pass=12 degraded_fail=12"
                        " identical=1 adversarial_ok=1")
        assert log.read_text(encoding="utf-8").strip().splitlines()[-1] == last
