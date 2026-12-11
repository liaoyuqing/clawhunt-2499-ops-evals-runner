"""运行器：读评测集 -> 网关调用 -> 检查器/指标 -> 评分合并 -> 报告 -> 闸门。

离线口径：本模块只写 evals/runs/<run_id>/ 下的文件，不导入任何数据库/ORM 客户端，
也没有任何回写业务表的代码路径；业务侧要使用评测结论，必须重新生成并进复核队列。
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import report
from .checks import evaluate as evaluate_output
from .dataset import load_dataset
from .errors import ConfigError, EvalError
from .gateway import DEFAULT_MODEL, FEATURE_CODE, HttpGateway, StubGateway, build_request_payload
from .gateway import GatewayError
from .metrics import summarize
from .models import Dataset, GatewayCall, Sample
from .paths import display_path, project_path
from .ratings import RatingTable, load_rating_csv, merge_ratings
from .safeload import GATEWAY_LOG_LINE_SCHEMA, load_run_meta, safe_jsonl_load
from .templates import build_messages, load_templates, template_spec

DIFF_LIMIT = 5
RUN_TYPE_SELF_CHECK = "self-check"
RUN_TYPE_COMPARISON = "comparison"


@dataclass
class RunOptions:
    function: str
    template_version: str = "v2"
    baseline: str = "v1"
    dataset_path: Path = field(default_factory=lambda: project_path("evals", "datasets", "event_plan.json"))
    templates_path: Path = field(default_factory=lambda: project_path("evals", "templates", "registry.json"))
    out_dir: Path = field(default_factory=lambda: project_path("evals", "runs"))
    gateway_mode: str = "stub"
    gateway_url: Optional[str] = None
    gateway_key: Optional[str] = None
    model: str = DEFAULT_MODEL
    seed: int = 42
    timeout: float = 30.0
    retries: int = 2
    allow_private_network: bool = False
    # TLS 硬化（只在 gateway_mode="http" 时有意义）：固定可信包与证书指纹钉扎。
    ca_bundle: Optional[str] = None
    pin_sha256: Tuple[str, ...] = ()
    ratings_a: Optional[Path] = None
    ratings_b: Optional[Path] = None
    run_id: Optional[str] = None
    quiet: bool = False
    # 仅供单测/演示注入：把自定义 Transport 传给 HttpGateway，验证真实客户端主链。
    transport: Optional[Any] = None
    # 仅供自证脚本注入：直接给出一个实现 generate() 的网关（如 JitterGateway），
    # 绕过 _build_gateway 的模式白名单；CLI 不暴露该入口。
    gateway: Optional[Any] = None


@dataclass
class RunOutcome:
    run_id: str
    run_dir: Path
    exit_code: int
    gate: Dict[str, Any]
    target_metrics: Dict[str, Any]
    baseline_metrics: Dict[str, Any]


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _compact_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git_commit() -> str:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(project_path()),
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if completed.returncode != 0:
        return "unknown"
    return completed.stdout.strip() or "unknown"


def _default_ratings(function: str) -> Tuple[Optional[Path], Optional[Path]]:
    base = project_path("evals", "ratings", function)
    first = base / "rater_a.csv"
    second = base / "rater_b.csv"
    return (first if first.exists() else None, second if second.exists() else None)


def _build_gateway(options: RunOptions):
    if options.gateway is not None:
        return options.gateway
    if options.gateway_mode == "stub":
        # stub 不联网，TLS 相关开关在这里没有任何作用；明确报错，避免「传了却静默失效」。
        if options.ca_bundle or options.pin_sha256:
            raise ConfigError("--ca-bundle / --pin-sha256 只在 --gateway http 下有效；"
                              "stub 模式不联网，传了就会静默失效，因此直接拒绝")
        return StubGateway(seed=options.seed)
    if options.gateway_mode == "http":
        if not options.gateway_url:
            raise ConfigError("http 模式必须提供 --gateway-url 或环境变量 OPS_EVAL_GATEWAY_URL")
        return HttpGateway(base_url=options.gateway_url, credential=options.gateway_key,
                           timeout=options.timeout, retries=options.retries,
                           transport=options.transport,
                           allow_private_network=options.allow_private_network,
                           ca_bundle=options.ca_bundle, pin_sha256=options.pin_sha256)
    raise ConfigError("未知网关模式: " + options.gateway_mode + "（可选 stub / http）")


def _unique_run_dir(out_dir: Path, run_id: str) -> Path:
    candidate = out_dir / run_id
    suffix = 2
    while candidate.exists():
        candidate = out_dir / (run_id + "-" + str(suffix))
        suffix += 1
    candidate.mkdir(parents=True, exist_ok=False)
    return candidate


def _run_version(dataset: Dataset, spec: Dict[str, Any], gateway: Any, version: str,
                 options: RunOptions, run_id: str, log_handle: Any) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for sequence, sample in enumerate(dataset.samples, start=1):
        messages = build_messages(spec, sample)
        call = GatewayCall(
            function=dataset.function,
            template_version=version,
            sample=sample,
            model=options.model,
            messages=messages,
            seed=options.seed,
            temperature=float(spec.get("temperature", 0.0)),
            run_id=run_id,
        )
        payload = build_request_payload(call)
        try:
            response = gateway.generate(call)
        except GatewayError as exc:
            raise EvalError("网关调用失败 [" + exc.kind + "]: " + str(exc))
        log_handle.write(json.dumps({
            "seq": sequence,
            "feature_code": payload["feature_code"],
            "function": dataset.function,
            "template_version": version,
            "sample_id": sample.id,
            "request": payload,
            "response": {
                "request_id": response.request_id,
                "model": response.model,
                "latency_ms": response.latency_ms,
                "prompt_tokens": response.usage.prompt_tokens,
                "completion_tokens": response.usage.completion_tokens,
                "attempts": response.attempts,
            },
        }, ensure_ascii=False) + chr(10))
        log_handle.flush()

        check = evaluate_output(response.output, sample, dataset.function, spec["output_schema"])
        results.append({
            "version": version,
            "sample_id": sample.id,
            "output": response.output,
            "schema_ok": check.schema_ok,
            "schema_errors": check.schema_errors,
            "checker_errors": check.errors,
            "reference_issues": check.reference_issues,
            "latency_ms": response.latency_ms,
            "prompt_tokens": response.usage.prompt_tokens,
            "completion_tokens": response.usage.completion_tokens,
            "attempts": response.attempts,
            "request_id": response.request_id,
            "model": response.model or options.model,
            "scores": {},
            "veto": False,
            "disagreement": False,
        })
    return results


def _apply_ratings(results: List[Dict[str, Any]], merged: Dict[Tuple[str, str], Any],
                   dimensions: List[str]) -> None:
    for item in results:
        scores: Dict[str, Optional[float]] = {}
        veto = False
        disagreement = False
        for dimension in dimensions:
            rating = merged.get((item["sample_id"], dimension))
            if rating is None:
                scores[dimension] = None
                continue
            scores[dimension] = rating.score
            veto = veto or rating.veto
            disagreement = disagreement or rating.disagreement
        item["scores"] = scores
        item["veto"] = veto
        item["disagreement"] = disagreement


def _input_summary(sample: Sample) -> str:
    for key in ("brief", "topic", "channel"):
        value = sample.input.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:80]
    return json.dumps(sample.input, ensure_ascii=False)[:80]


def build_diffs(dataset: Dataset, baseline_results: List[Dict[str, Any]],
                target_results: List[Dict[str, Any]], dimensions: List[str]) -> List[Dict[str, Any]]:
    """按差异分降序取前 5 例：维度分差 + Schema 变化 + 检查器 error + 引用问题。"""
    baseline_map = {item["sample_id"]: item for item in baseline_results}
    target_map = {item["sample_id"]: item for item in target_results}
    diffs: List[Dict[str, Any]] = []
    for sample in dataset.samples:
        left = baseline_map.get(sample.id)
        right = target_map.get(sample.id)
        if left is None or right is None:
            continue
        points: List[str] = []
        score = 0.0
        for dimension in dimensions:
            left_score = (left.get("scores") or {}).get(dimension)
            right_score = (right.get("scores") or {}).get(dimension)
            if left_score is None or right_score is None:
                continue
            delta = float(right_score) - float(left_score)
            if abs(delta) < 1e-9:
                continue
            score += abs(delta)
            sign = "+" if delta > 0 else ""
            points.append(dimension + " " + format(float(left_score), ".2f") + " → "
                          + format(float(right_score), ".2f") + "（" + sign + format(delta, ".2f") + "）")
        schema_left = bool(left.get("schema_ok"))
        schema_right = bool(right.get("schema_ok"))
        if schema_left != schema_right:
            score += 2.0
            points.append("Schema " + ("通过" if schema_left else "失败") + " → " + ("通过" if schema_right else "失败"))
        checker_left = len(left.get("checker_errors", []))
        checker_right = len(right.get("checker_errors", []))
        if checker_left != checker_right:
            score += abs(checker_left - checker_right)
            points.append("检查器 error " + str(checker_left) + " → " + str(checker_right))
        refs_left = len(left.get("reference_issues", []))
        refs_right = len(right.get("reference_issues", []))
        if refs_left != refs_right:
            score += abs(refs_left - refs_right)
            points.append("引用问题 " + str(refs_left) + " → " + str(refs_right))
        diffs.append({
            "sample_id": sample.id,
            "input_summary": _input_summary(sample),
            "baseline_output": left.get("output", {}),
            "target_output": right.get("output", {}),
            "diff_score": round(score, 3),
            "points": points,
        })
    diffs.sort(key=lambda item: (-float(item["diff_score"]), item["sample_id"]))
    return diffs[:DIFF_LIMIT]


def build_selfcheck_cards(dataset: Dataset, results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """自检（基线=目标）也出 5 张并排卡片：取前 5 个样例，左右是同一份输出。

    差异分固定 0.00、没有差异点（报告里写「同版本，无差异点」）。这样报告第 3 节
    的渲染能力可以脱离「本次有没有差异」被机械断言，也不会为了凑卡片伪造差异。
    """
    by_id = {item["sample_id"]: item for item in results}
    cards: List[Dict[str, Any]] = []
    for sample in dataset.samples[:DIFF_LIMIT]:
        item = by_id.get(sample.id)
        if item is None:
            continue
        cards.append({
            "sample_id": sample.id,
            "input_summary": _input_summary(sample),
            "baseline_output": item.get("output", {}),
            "target_output": item.get("output", {}),
            "diff_score": 0.0,
            "points": [],
        })
    return cards


def _load_ratings(options: RunOptions, version: str):
    """按版本重新读取评分 CSV 并合并。

    每个版本各读一次原始 CSV、各自 merge，禁止把上一版本的合并结果复用到下一版本；
    同一 (sample_id, dimension) 在版本间是否不同，完全由 CSV 的 template_version 列决定。
    """
    paths = [options.ratings_a, options.ratings_b]
    names = ["rater_a", "rater_b"]
    tables: List[RatingTable] = []
    dropped_columns: List[str] = []
    for path, name in zip(paths, names):
        if path is None:
            continue
        table = load_rating_csv(Path(path), rater=name)
        tables.append(table)
        dropped_columns.extend(table.dropped_columns)
    merged: Dict[Tuple[str, str], Any] = {}
    disagreements: List[Dict[str, object]] = []
    if tables:
        merged, disagreements = merge_ratings(tables, version, options.function)
    return tables, merged, disagreements, dropped_columns


def execute(options: RunOptions) -> RunOutcome:
    dataset = load_dataset(Path(options.dataset_path))
    if dataset.function != options.function:
        raise ConfigError("评测集功能 " + dataset.function + " 与 --function " + options.function + " 不一致")
    templates = load_templates(Path(options.templates_path))
    target_spec = template_spec(templates, options.template_version, options.function)
    baseline_spec = template_spec(templates, options.baseline, options.function)

    if options.ratings_a is None and options.ratings_b is None:
        default_a, default_b = _default_ratings(options.function)
        options.ratings_a = default_a
        options.ratings_b = default_b
    rater_names = {"a": "rater_a", "b": "rater_b"}

    gateway = _build_gateway(options)
    started_at = _utc_now()
    started_clock = datetime.now(timezone.utc)
    run_id = options.run_id or (options.function + "-" + options.template_version + "-vs-"
                                + options.baseline + "-" + _compact_utc() + "-s" + str(options.seed))
    out_dir = Path(options.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    run_dir = _unique_run_dir(out_dir, run_id)

    log_path = run_dir / "gateway_requests.jsonl"
    versions: List[str] = []
    for version in (options.baseline, options.template_version):
        if version not in versions:
            versions.append(version)

    warnings: List[str] = []
    dropped_columns: List[str] = []
    merged_by_version: Dict[str, Tuple[Dict[Tuple[str, str], Any], List[Dict[str, object]]]] = {}
    for version in versions:
        tables, merged, disagreements, dropped = _load_ratings(options, version)
        merged_by_version[version] = (merged, disagreements)
        for column in dropped:
            if column not in dropped_columns:
                dropped_columns.append(column)
        if tables and not merged:
            warnings.append("版本 " + version + " 没有匹配的评分记录，维度均分记为 N/A")
        if disagreements:
            warnings.append("版本 " + version + " 有 " + str(len(disagreements)) + " 条评分人分歧")
    if dropped_columns:
        warnings.append("评分 CSV 忽略了 " + str(len(dropped_columns))
                        + " 个未知列（见 run.json ratings.dropped_columns）")

    results_by_version: Dict[str, List[Dict[str, Any]]] = {}
    with log_path.open("w", encoding="utf-8", newline=chr(10)) as log_handle:
        for version in versions:
            spec = baseline_spec if version == options.baseline else target_spec
            results = _run_version(dataset, spec, gateway, version, options, run_id, log_handle)
            merged = merged_by_version.get(version, ({}, []))[0]
            disagreements = merged_by_version.get(version, ({}, []))[1]
            _apply_ratings(results, merged, dataset.dimensions)
            results_by_version[version] = results
    baseline_results = results_by_version[options.baseline]
    target_results = results_by_version[options.template_version]
    baseline_metrics = summarize(baseline_results, dataset.dimensions)
    target_metrics = summarize(target_results, dataset.dimensions)
    gate_decision = _gate(options, target_metrics, baseline_metrics)
    exit_code = 0 if gate_decision["passed"] else 1
    finished_at = _utc_now()
    duration_ms = (datetime.now(timezone.utc) - started_clock).total_seconds() * 1000.0

    disagreements_all: List[Dict[str, object]] = []
    for version in versions:
        disagreements_all.extend(merged_by_version[version][1])

    # 日志是磁盘上的外部输入（可能被改过）：逐行走安全载入层，不裸 json.loads。
    request_sample: Dict[str, Any] = {}
    log_records = safe_jsonl_load(log_path, schema=GATEWAY_LOG_LINE_SCHEMA)
    if log_records:
        payload = dict(log_records[0]["request"])
        payload["messages"] = ["<omitted>"]
        request_sample = payload

    all_results = list(baseline_results)
    if options.template_version != options.baseline:
        all_results = all_results + list(target_results)
    with (run_dir / "results.jsonl").open("w", encoding="utf-8", newline=chr(10)) as handle:
        for item in all_results:
            handle.write(json.dumps(item, ensure_ascii=False) + chr(10))

    if options.template_version == options.baseline:
        diffs = build_selfcheck_cards(dataset, baseline_results)
        # 基线=目标时桩输出逐字节相同，卡片差值必须为 0；出现非零差异只能说明运行器
        # 自身逻辑被改坏（或基线/目标被错误地当成两次运行），按运行错误退出（exit 2）。
        breached = [item["sample_id"] for item in diffs
                    if abs(float(item.get("diff_score", 0.0))) > 0.0 or item.get("points")]
        if breached:
            raise EvalError("自检出现非零差异，运行器自身逻辑异常（样例: "
                            + ", ".join(breached[:3]) + "）")
    else:
        diffs = build_diffs(dataset, baseline_results, target_results, dataset.dimensions)

    run_meta = {
        "schema_version": "1.0",
        "run_id": run_dir.name,
        "function": options.function,
        "template_version": options.template_version,
        "baseline": options.baseline,
        "run_type": (RUN_TYPE_SELF_CHECK if options.template_version == options.baseline
                     else RUN_TYPE_COMPARISON),
        "gateway_mode": options.gateway_mode,
        "gateway": options.gateway_mode,
        "feature_code": FEATURE_CODE,
        "model": options.model,
        "seed": options.seed,
        "sample_count": len(dataset.samples),
        "request_count": len(versions) * len(dataset.samples),
        "dataset_path": display_path(options.dataset_path),
        "dataset_sha256": _sha256(Path(options.dataset_path)),
        "dataset_version": dataset.dataset_version,
        "ratings": {
            "a": display_path(options.ratings_a) if options.ratings_a else None,
            "b": display_path(options.ratings_b) if options.ratings_b else None,
        },
        "commit": _git_commit(),
        "python": sys.version.split()[0],
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_ms": round(duration_ms, 3),
        "exit_code": exit_code,
        "gate": gate_decision,
        "offline_only": True,
        "writeback": False,
        "reproduce": ("python -m ops.evals run --function " + options.function
                      + " --template-version " + options.template_version
                      + " --baseline " + options.baseline
                      + " --gateway " + options.gateway_mode
                      + " --seed " + str(options.seed)),
        "warnings": warnings,
    }
    if dropped_columns:
        # 只在确有未知列时写该键：既留档，又不改变无未知列样例的 run.json 字节。
        run_meta["ratings"]["dropped_columns"] = len(dropped_columns)
    (run_dir / "run.json").write_text(json.dumps(run_meta, ensure_ascii=False, indent=2) + chr(10),
                                      encoding="utf-8", newline=chr(10))
    # 落盘后再走一次安全载入：保证报告消费方（脚本 / CI）读到的 run.json 能过 schema，
    # 也让 run.json 与评测集、评分 CSV 走同一条校验路径。
    load_run_meta(run_dir / "run.json")

    context = {
        "run": run_meta,
        "baseline": baseline_metrics,
        "target": target_metrics,
        "gate": gate_decision,
        "diffs": diffs,
        "disagreements": disagreements_all,
        "raters": rater_names,
        "results": all_results,
        "dimensions": list(dataset.dimensions),
        "request_sample": request_sample,
    }
    (run_dir / "report.md").write_text(report.render_markdown(context), encoding="utf-8", newline=chr(10))
    (run_dir / "report.html").write_text(report.render_html(context), encoding="utf-8", newline=chr(10))

    if not options.quiet:
        _print_summary(run_meta, target_metrics, baseline_metrics, gate_decision, run_dir)
    return RunOutcome(run_id=run_dir.name, run_dir=run_dir, exit_code=exit_code,
                      gate=gate_decision, target_metrics=target_metrics,
                      baseline_metrics=baseline_metrics)


def _gate(options: RunOptions, target: Dict[str, Any], baseline: Dict[str, Any]) -> Dict[str, Any]:
    from .gate import evaluate as gate_evaluate
    return gate_evaluate(target, baseline)


def _print_summary(run_meta: Dict[str, Any], target: Dict[str, Any], baseline: Dict[str, Any],
                   gate_decision: Dict[str, Any], run_dir: Path) -> None:
    print("[ops.evals] run_id=" + run_meta["run_id"] + " function=" + run_meta["function"]
          + " " + run_meta["template_version"] + " vs " + run_meta["baseline"]
          + " run_type=" + run_meta.get("run_type", "unknown")
          + " gateway=" + run_meta["gateway_mode"] + " samples=" + str(run_meta["sample_count"]))
    print("[ops.evals] schema=" + format(float(target["schema_pass_rate"]) * 100.0, ".2f") + "%"
          + " veto=" + str(target["veto_count"])
          + " avg_latency_ms=" + format(float(target.get("latency_avg_ms") or 0.0), ".1f"))
    for dimension in sorted(target.get("dimension_means") or {}):
        left = (baseline.get("dimension_means") or {}).get(dimension)
        right = (target.get("dimension_means") or {}).get(dimension)
        if left is None or right is None:
            print("[ops.evals] dim " + dimension + " = N/A")
            continue
        print("[ops.evals] dim " + dimension + "=" + format(float(right), ".2f")
              + " baseline=" + format(float(left), ".2f")
              + " delta=" + format(float(right) - float(left), "+.2f"))
    print("[ops.evals] GATE: " + gate_decision["status"] + " exit=" + str(run_meta["exit_code"]))
    for reason in gate_decision["reasons"]:
        print("[ops.evals] reason: " + reason)
    print("[ops.evals] report: " + (run_dir / "report.md").as_posix())
    print("[ops.evals] html: " + (run_dir / "report.html").as_posix())
