#!/usr/bin/env python3
"""波动鲁棒性自证：抖动网关下，同模板仍恒 0 差异，退化目标 12/12 全部抓住。

AC1 的定义就是「v1 对 v1、同输入同 seed，差值恒 0」，所以自检必须用确定性桩。
但「恒 0」也可能来自管线不会区分差异，而不是来自输入相同。本脚本用独立的
JitterGateway 补这半边证据：

1. 噪声只由 (seed, function, template_version, sample_id) 决定——同一个单元格
   在基线与目标两次调用里逐字节相同，不同 seed 才不同；
2. 同模板矩阵：v1 vs v1，12 个 seed，每次都必须 gate=PASS、三个维度 drop=0.0、exit 0；
3. 退化目标矩阵：把评分表里 v2 的 relevance 统一改成「同一样例 v1 分数 - 0.5」，
   并让抖动网关在 v2 输出里少给一个字段（kpis），12 个 seed 都必须 gate=FAIL、
   exit 1，且理由同时含 relevance 与 0.500——证明真实退化不是被噪声淹没，而是 12/12 被抓；
4. 对抗文本渲染：把超长中文、emoji、U+2028、<script>、空串、null 塞进样例 id /
   输出 / 评分人名，report.md 与 report.html 都必须正常渲染，HTML 里 <script 为 0，
   Markdown 围栏成对。

末行固定（全部成立时退出 0）：

    RESULT: PASS seeds=12 same_template_pass=12 degraded_fail=12 identical=1 adversarial_ok=1

用法：

    python scripts/verify_variance_robustness.py
    python scripts/verify_variance_robustness.py --log evidence/r15-variance-robustness.log
    python scripts/verify_variance_robustness.py --keep   # 保留临时运行目录，便于人工核对
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import ops.evals.gateway as gateway_module  # noqa: E402
from ops.evals import report  # noqa: E402
from ops.evals.gate import evaluate as gate_evaluate  # noqa: E402
from ops.evals.metrics import summarize  # noqa: E402
from ops.evals.safeload import safe_jsonl_load  # noqa: E402
from ops.evals.models import GatewayResponse, GatewayUsage  # noqa: E402
from ops.evals.runner import RunOptions, execute  # noqa: E402
from ops.evals.test_support import downgrade_ratings  # noqa: E402

SEEDS = tuple(range(1, 13))
FUNCTION = "event_plan"
DIMENSION = "relevance"
DEGRADE_DROP = 0.5
DATASET = REPO_ROOT / "evals" / "datasets" / "event_plan.json"
TEMPLATES = REPO_ROOT / "evals" / "templates" / "registry.json"
RATINGS = REPO_ROOT / "evals" / "ratings" / "event_plan"


class Log:
    """同一行同时写标准输出与 --log 文件。"""

    def __init__(self, handle):
        self.handle = handle
        self.failures: List[str] = []

    def line(self, text: str = "") -> None:
        print(text)
        if self.handle is not None:
            self.handle.write(text + chr(10))

    def check(self, label: str, passed: bool, detail: str = "") -> bool:
        ok = bool(passed)
        self.line("[" + ("PASS" if ok else "FAIL") + "] " + label + (("  " + detail) if detail else ""))
        if not ok:
            self.failures.append(label + ((" (" + detail + ")") if detail else ""))
        return ok


def _force_utf8_stdout() -> None:
    """Windows 控制台默认 GBK，固定成 UTF-8，保证日志与屏幕输出一致。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def redact(text: str, root: Path) -> str:
    """临时目录的真实路径不写进日志，统一替换成 <temp>。"""
    return text.replace(str(root), "<temp>").replace(str(root).replace(chr(92), "/"), "<temp>")


class JitterGateway:
    """抖动网关：实现与 StubGateway 相同的 generate() 协议，但输出带真实波动。

    噪声键固定为 (call.seed, function, template_version, sample_id)，不含 run_id，
    因此同模板同 seed 的基线与目标两次调用得到逐字节相同的输出（确定性抖动），
    而换 seed 后措辞、字段顺序、延迟、token 都会变化。degrade_target=True 时
    只对 v2 输出删掉 kpis 字段，用来模拟「目标模板少给一个字段」的退化模型。
    """

    def __init__(self, degrade_target: bool = False) -> None:
        self.degrade_target = bool(degrade_target)
        self.requests: List[Dict[str, Any]] = []

    def generate(self, call: Any) -> GatewayResponse:
        payload = gateway_module.build_request_payload(call)
        self.requests.append(payload)
        key = "|".join(str(part) for part in (call.seed, call.function,
                                              call.template_version, call.sample.id))
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        rng = random.Random(int(digest[:16], 16))
        output = gateway_module._stub_output(call, digest)
        output = _perturb(output, rng)
        if self.degrade_target and call.template_version == "v2":
            output.pop("kpis", None)
        prompt_tokens = 160 + len(json.dumps(call.messages, ensure_ascii=False)) // 4
        completion_tokens = 40 + len(json.dumps(output, ensure_ascii=False)) // 4
        prompt_tokens = max(1, int(round(prompt_tokens * (0.8 + 0.4 * rng.random()))))
        completion_tokens = max(1, int(round(completion_tokens * (0.8 + 0.4 * rng.random()))))
        base_latency = 180.0 + float(int(digest[2:6], 16) % 420)
        latency = round(base_latency * (0.3 + 2.7 * rng.random()), 3)
        return GatewayResponse(
            output=output,
            usage=GatewayUsage(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens),
            latency_ms=latency,
            model=call.model,
            request_id="jitter-" + digest[:12],
            attempts=1,
            raw_text=json.dumps(payload, ensure_ascii=False),
        )


def _perturb(value: Any, rng: random.Random) -> Any:
    """确定性扰动：字段顺序打乱、措辞后缀、引用顺序、少量空白；不做结构性删除。"""
    if isinstance(value, dict):
        keys = list(value)
        rng.shuffle(keys)
        return {key: _perturb(value[key], rng) for key in keys}
    if isinstance(value, list):
        items = [_perturb(item, rng) for item in value]
        if items and rng.random() < 0.5:
            rng.shuffle(items)
        return items
    if isinstance(value, str) and value:
        roll = rng.random()
        if roll < 0.4:
            return value + "（抖动变体）"
        if roll < 0.7:
            return value + "  "
        return value
    return value


def _drops(gate: Dict[str, Any]) -> Dict[str, float]:
    return {item["dimension"]: float(item["drop"]) for item in gate.get("checks", [])
            if item.get("rule") == "dimension_drop" and item.get("dimension")}


def _run(tmp: Path, seed: int, target: str, baseline: str, gateway: JitterGateway,
         ratings_a: Path, ratings_b: Path, run_id: str, out_root: Path) -> Any:
    options = RunOptions(
        function=FUNCTION,
        template_version=target,
        baseline=baseline,
        dataset_path=DATASET,
        templates_path=TEMPLATES,
        out_dir=out_root,
        gateway_mode="jitter",
        gateway=gateway,
        seed=seed,
        ratings_a=ratings_a,
        ratings_b=ratings_b,
        run_id=run_id,
        quiet=True,
    )
    return execute(options)


def _fence_marker(stripped: str) -> Any:
    """围栏行：(波浪线长度, 是否有语言标记)；不是围栏返回 None。闭合行不允许带语言标记。"""
    if not stripped.startswith("~"):
        return None
    size = len(stripped) - len(stripped.lstrip("~"))
    rest = stripped[size:].strip()
    if size < 3 or not rest.isalnum() and rest:
        return None
    return (size, bool(rest))


def _fences_balanced(text: str) -> bool:
    """围栏开/闭成对，且闭合长度不小于开启长度；行内 JSON 不会以 ~ 开头（有缩进）。"""
    opened = None
    count = 0
    for line in text.splitlines():
        marker = _fence_marker(line.strip())
        if marker is None:
            continue
        size, has_info = marker
        if opened is None:
            if not has_info:
                return False
            opened = size
            count += 1
        elif not has_info and size >= opened:
            opened = None
            count += 1
    return opened is None and count % 2 == 0


def _script_outside_fence(text: str) -> List[int]:
    """围栏(~~~)之外出现 "<script" 的行号；围栏内是原始 JSON，Markdown 渲染器会转义。"""
    inside = False
    opened = None
    bad: List[int] = []
    for number, line in enumerate(text.splitlines(), 1):
        marker = _fence_marker(line.strip())
        if marker is not None:
            size, has_info = marker
            if not inside:
                inside = True
                opened = size
            elif not has_info and size >= opened:
                inside = False
                opened = None
            continue
        if "<script" in line.lower() and not inside:
            bad.append(number)
    return bad


def adversarial_context() -> Dict[str, Any]:
    """全字段污染的渲染上下文：样例 id / 输出 / 评分人名都带攻击串。"""
    dangerous_id = "样例" + "超长中文" * 40 + "🧪\u2028<script>alert(1)</script>"
    dangerous_output = {
        "title": dangerous_id,
        "goal": "",
        "audience": None,
        "agenda": [{"phase": "~" * 7, "detail": "<script>alert(2)</script>"}],
        "channels": ["<img src=x onerror=alert(3)>"],
        "kpis": [],
        "notes": "javascript:alert(4) https://evil.example/a?q=<script>",
    }
    dimensions = ["relevance", "completeness", "actionability"]
    results = [{
        "version": "v1<script>",
        "sample_id": dangerous_id,
        "schema_ok": True,
        "checker_errors": [],
        "reference_issues": [],
        "scores": {"relevance": 4.0, "completeness": 3.5, "actionability": 3.0},
        "veto": False,
        "latency_ms": 12.5,
        "prompt_tokens": 10,
        "completion_tokens": 20,
    }]
    metrics = summarize(results, dimensions)
    gate = gate_evaluate(metrics, metrics)
    diffs = [{
        "sample_id": dangerous_id,
        "input_summary": "输入\u2028摘要 <script>alert(5)</script> ~~~~~~~",
        "points": ["[click](javascript:alert(6))"],
        "baseline_output": dangerous_output,
        "target_output": dangerous_output,
        "diff_score": 0.0,
    }]
    return {
        "run": {
            "run_id": "run<script>",
            "function": FUNCTION,
            "template_version": "v1",
            "baseline": "v1",
            "run_type": "self-check",
            "gateway_mode": "jitter",
            "feature_code": "ops.eval",
            "model": "jitter-model",
            "seed": 1,
            "sample_count": 1,
            "request_count": 1,
            "started_at": "2026-01-01T00:00:00Z",
            "finished_at": "2026-01-01T00:00:01Z",
            "duration_ms": 12.5,
            "commit": "deadbeef",
            "dataset_path": "evals/datasets/<script>.json",
            "dataset_sha256": "a" * 64,
            "exit_code": 0,
        },
        "baseline": metrics,
        "target": metrics,
        "gate": gate,
        "diffs": diffs,
        "disagreements": [{
            "sample_id": dangerous_id,
            "dimension": "relevance",
            "scores": {"评分人<script>": 1.0, "评分~人\u2028": 5.0},
            "delta": 4.0,
            "raters": ["评分人<script>", "评分~人\u2028"],
        }],
        "raters": {"a": "评分人<script>", "b": "评分~人\u2028"},
        "results": results,
        "dimensions": dimensions,
        "request_sample": {"metadata": {"sample_id": dangerous_id}, "messages": ["<omitted>"]},
    }


def main(argv: Any = None) -> int:
    parser = argparse.ArgumentParser(description="抖动网关 + 12 seed：证明闸门对真实波动有判别力")
    parser.add_argument("--log", default=None,
                        help="同时把输出写到这个文件（相对路径按仓库根解析，父目录自动创建）")
    parser.add_argument("--keep", action="store_true", help="保留临时运行目录")
    options = parser.parse_args(argv)
    _force_utf8_stdout()

    handle = None
    if options.log:
        log_path = Path(options.log)
        if not log_path.is_absolute():
            log_path = REPO_ROOT / log_path
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handle = log_path.open("w", encoding="utf-8", newline=chr(10))

    log = Log(handle)
    temp_root = Path(tempfile.mkdtemp(prefix="ops-evals-variance-"))
    same_template_pass = 0
    degraded_fail = 0
    identical = 0
    adversarial_ok = 0
    try:
        log.line("ops.evals 波动鲁棒性自证：抖动网关，同模板恒 0 / 退化目标必抓")
        log.line("Python " + sys.version.split()[0]
                 + "  seeds=" + str(len(SEEDS))
                 + "  function=" + FUNCTION
                 + "  噪声键=(seed,function,template_version,sample_id)")
        log.line()

        log.line("== 1. 同模板矩阵：v1 vs v1，12 个 seed（gate 必须 PASS，drop 必须全 0） ==")
        for seed in SEEDS:
            outcome = _run(temp_root, seed, "v1", "v1", JitterGateway(),
                           RATINGS / "rater_a.csv", RATINGS / "rater_b.csv",
                           "same-v1v1-s" + str(seed), temp_root / "same" / ("s" + str(seed)))
            drops = _drops(outcome.gate)
            ok = (outcome.exit_code == 0 and outcome.gate.get("status") == "PASS"
                  and len(drops) == 3 and all(abs(value) < 1e-12 for value in drops.values()))
            if ok:
                same_template_pass += 1
            log.check("seed=" + str(seed) + " gate=" + str(outcome.gate.get("status"))
                      + " exit=" + str(outcome.exit_code),
                      ok, "drops=" + ",".join(format(drops[key], ".1f") for key in sorted(drops)))
        log.line()

        log.line("== 2. 抖动确定性：同 (seed,function,version,sample) 两次逐字节相同 ==")
        first = _run(temp_root, 1, "v1", "v1", JitterGateway(),
                     RATINGS / "rater_a.csv", RATINGS / "rater_b.csv",
                     "identical-a", temp_root / "id" / "a")
        second = _run(temp_root, 1, "v1", "v1", JitterGateway(),
                      RATINGS / "rater_a.csv", RATINGS / "rater_b.csv",
                      "identical-b", temp_root / "id" / "b")
        bytes_a = (first.run_dir / "results.jsonl").read_bytes()
        bytes_b = (second.run_dir / "results.jsonl").read_bytes()
        same = bytes_a == bytes_b
        if same:
            identical = 1
        log.check("同 seed 两次 results.jsonl 逐字节相同", same,
                  "sha256=" + hashlib.sha256(bytes_a).hexdigest()[:16]
                  + " bytes=" + str(len(bytes_a)))
        other = _run(temp_root, 2, "v1", "v1", JitterGateway(),
                     RATINGS / "rater_a.csv", RATINGS / "rater_b.csv",
                     "identical-seed2", temp_root / "id" / "c")
        rows_a = safe_jsonl_load(first.run_dir / "results.jsonl")
        rows_c = safe_jsonl_load(other.run_dir / "results.jsonl")
        moved = sum(1 for left, right in zip(rows_a, rows_c) if left["output"] != right["output"])
        log.check("换 seed 后输出确实变化", moved > 0, "changed_samples=" + str(moved))
        log.line()

        log.line("== 3. 退化目标矩阵：v2（relevance -0.5、少一个字段）vs v1，12 个 seed ==")
        degraded_dir = temp_root / "ratings-degraded"
        changed = downgrade_ratings(RATINGS, degraded_dir, DIMENSION, DEGRADE_DROP)
        log.line("评分 CSV：v2 的 " + DIMENSION + " 改为同一样例 v1 分数 - "
                 + str(DEGRADE_DROP) + "，两份评分人共改 " + str(changed) + " 行")
        for seed in SEEDS:
            outcome = _run(temp_root, seed, "v2", "v1", JitterGateway(degrade_target=True),
                           degraded_dir / "rater_a.csv", degraded_dir / "rater_b.csv",
                           "degraded-v2-s" + str(seed), temp_root / "bad" / ("s" + str(seed)))
            drops = _drops(outcome.gate)
            reasons = " ".join(str(item) for item in outcome.gate.get("reasons", []))
            drop = drops.get(DIMENSION)
            ok = (outcome.exit_code == 1 and outcome.gate.get("status") == "FAIL"
                  and drop is not None and abs(drop - DEGRADE_DROP) < 1e-9
                  and DIMENSION in reasons and "0.500" in reasons)
            if ok:
                degraded_fail += 1
            log.check("seed=" + str(seed) + " gate=" + str(outcome.gate.get("status"))
                      + " exit=" + str(outcome.exit_code),
                      ok, "relevance_drop=" + (format(drop, ".3f") if drop is not None else "missing")
                      + " reasons=" + str(len(outcome.gate.get("reasons", []))))
        log.line()

        log.line("== 4. 对抗文本渲染：样例 id / 输出 / 评分人名 ==")
        context = adversarial_context()
        markdown = report.render_markdown(context)
        html = report.render_html(context)
        html_clean = "<script" not in html.lower()
        bare_lines = _script_outside_fence(markdown)
        fences_ok = _fences_balanced(markdown)
        if html_clean and not bare_lines and fences_ok:
            adversarial_ok = 1
        log.check("report.md / report.html 正常渲染", True,
                  "md=" + str(len(markdown)) + "B html=" + str(len(html)) + "B")
        log.check("HTML 全文无 <script", html_clean)
        log.check("Markdown 围栏外无裸 <script", not bare_lines,
                  "outside_fence=" + str(len(bare_lines)))
        log.check("Markdown 围栏成对且长度足够", fences_ok)
        if options.keep:
            log.line()
            log.line("临时运行目录已保留：" + redact(str(temp_root), temp_root))
        log.line()

        ok = (same_template_pass == len(SEEDS) and degraded_fail == len(SEEDS)
              and identical == 1 and adversarial_ok == 1 and not log.failures)
        if ok:
            log.line("RESULT: PASS seeds=" + str(len(SEEDS))
                     + " same_template_pass=" + str(same_template_pass)
                     + " degraded_fail=" + str(degraded_fail)
                     + " identical=" + str(identical)
                     + " adversarial_ok=" + str(adversarial_ok))
            return 0
        log.line("RESULT: FAIL seeds=" + str(len(SEEDS))
                 + " same_template_pass=" + str(same_template_pass)
                 + " degraded_fail=" + str(degraded_fail)
                 + " identical=" + str(identical)
                 + " adversarial_ok=" + str(adversarial_ok)
                 + " failures=" + str(len(log.failures)))
        return 1
    finally:
        if handle is not None:
            handle.close()
        if not options.keep:
            shutil.rmtree(temp_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())