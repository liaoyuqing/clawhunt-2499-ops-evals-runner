#!/usr/bin/env python3
"""真实网关主链自证：HttpGateway + 假 Transport + 完整 runner。

与 scripts/verify_determinism.py 的分工：

- verify_determinism.py 用 StubGateway 证明离线确定性（同输入逐字节一致、同版本差值为 0）；
- 本脚本把 Transport 换成假实现，让 HttpGateway.generate()（请求体、_parse、重试）真正跑一遍，
  证明同一套评分合并 / 指标 / 闸门 / 差异逻辑在真实网关客户端上同样成立。

三个用例（都跑完整 runner.execute）：

1. stub 自检 v1 vs v1：保留原桩路径，差值全 0、PASS、退出码 0；
2. HttpGateway 自检 v1 vs v1：同一 (sample_id, v1) 固定输出 -> 差值全 0；
3. HttpGateway 对比 v1 vs v2：v2 输出多两个字段（内容不同）+ relevance 评分整体下调 0.5
   -> 闸门 FAIL、退出码 1、差异卡片 5 张。

假 Transport 的响应体是合法网关 JSON（output 对象 + usage），不是 StubGateway 的返回结构。

用法：

    python scripts/verify_http_gateway.py
    python scripts/verify_http_gateway.py --log evidence/http-gateway-pipeline.log
    python scripts/verify_http_gateway.py --keep   # 保留临时运行目录，便于人工看报告

成功末行（退出码 0）：

    RESULT: PASS cases=3 stub_selfcheck=1 http_pipeline=1 gate_fail=1 diff_cards=5 samples=20 requests=80
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ops.evals.dataset import load_dataset
from ops.evals.gateway import FEATURE_CODE
from ops.evals.runner import RunOptions, build_diffs, execute
from ops.evals.safeload import safe_jsonl_load
from ops.evals.test_support import FakeTransport, downgrade_ratings, keywords_by_sample

DATASET = REPO_ROOT / "evals" / "datasets" / "event_plan.json"
RATINGS = REPO_ROOT / "evals" / "ratings" / "event_plan"
GATEWAY_URL = "https://gateway.example.invalid"
CREDENTIAL = "unit-test-credential"
DIFF_LIMIT = 5


class Log:
    def __init__(self, handle):
        self.handle = handle

    def line(self, text: str = "") -> None:
        print(text)
        if self.handle is not None:
            self.handle.write(text + chr(10))


def _force_utf8_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def run_pipeline(out_dir: Path, ratings_dir: Path, target: str, baseline: str, run_id: str,
                 transport, mode: str = "http"):
    options = RunOptions(
        function="event_plan",
        template_version=target,
        baseline=baseline,
        dataset_path=DATASET,
        out_dir=out_dir,
        gateway_mode=mode,
        gateway_url=GATEWAY_URL if mode == "http" else None,
        gateway_key=CREDENTIAL if mode == "http" else None,
        ratings_a=ratings_dir / "rater_a.csv",
        ratings_b=ratings_dir / "rater_b.csv",
        run_id=run_id,
        quiet=True,
        seed=42,
        retries=0,
        transport=transport,
    )
    return execute(options)


def read_results(run_dir: Path):
    records = safe_jsonl_load(run_dir / "results.jsonl")
    by_version = {}
    for item in records:
        by_version.setdefault(item["version"], {})[item["sample_id"]] = item
    return by_version


def main() -> int:
    parser = argparse.ArgumentParser(description="真实网关主链自证（HttpGateway + 假 Transport）")
    parser.add_argument("--log", default=None, help="同时写一份日志（相对路径按仓库根解析）")
    parser.add_argument("--keep", action="store_true", help="保留临时运行目录")
    args = parser.parse_args()
    _force_utf8_stdout()

    log_handle = None
    log_path = None
    if args.log:
        log_path = Path(args.log)
        if not log_path.is_absolute():
            log_path = REPO_ROOT / log_path
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_handle = log_path.open("w", encoding="utf-8", newline=chr(10))
    log = Log(log_handle)
    failures = []

    def check(condition: bool, label: str, detail: str = "") -> None:
        status = "PASS" if condition else "FAIL"
        suffix = (" :: " + detail) if detail else ""
        log.line("  [" + status + "] " + label + suffix)
        if not condition:
            failures.append(label)

    root = Path(tempfile.mkdtemp(prefix="http-gateway-pipeline-"))
    try:
        ratings_dir = root / "ratings"
        changed = downgrade_ratings(RATINGS, ratings_dir)
        log.line("[http-gateway] 降分评分：v2 relevance = 同样例 v1 - 0.5，改动 " + str(changed) + " 行")

        log.line("[http-gateway] 用例 1/3：stub 自检 v1 vs v1（保留原桩路径）")
        stub_outcome = run_pipeline(root / "runs", RATINGS, "v1", "v1", "stub-selfcheck", None, "stub")
        stub_deltas = [stub_outcome.target_metrics["dimension_means"][name]
                       - stub_outcome.baseline_metrics["dimension_means"][name]
                       for name in stub_outcome.baseline_metrics["dimension_means"]]
        check(stub_outcome.exit_code == 0, "stub 自检退出码 0", "exit=" + str(stub_outcome.exit_code))
        check(stub_outcome.gate["status"] == "PASS", "stub 自检闸门 PASS")
        check(all(abs(delta) < 1e-12 for delta in stub_deltas), "stub 自检各维度差值 0")

        log.line("[http-gateway] 用例 2/3：HttpGateway 自检 v1 vs v1（假 Transport 固定输出）")
        self_transport = FakeTransport(keywords_by_sample(DATASET))
        self_outcome = run_pipeline(root / "runs", RATINGS, "v1", "v1", "http-selfcheck",
                                    self_transport)
        self_deltas = [self_outcome.target_metrics["dimension_means"][name]
                       - self_outcome.baseline_metrics["dimension_means"][name]
                       for name in self_outcome.baseline_metrics["dimension_means"]]
        check(self_outcome.exit_code == 0, "HttpGateway 自检退出码 0",
              "exit=" + str(self_outcome.exit_code))
        check(self_outcome.gate["status"] == "PASS", "HttpGateway 自检闸门 PASS")
        check(all(abs(delta) < 1e-12 for delta in self_deltas), "同版本差值全 0")
        check(len(self_transport.requests) == 20, "自检请求数 20",
              "requests=" + str(len(self_transport.requests)))
        self_html = (self_outcome.run_dir / "report.html").read_text(encoding="utf-8")
        check(self_html.count("data-diff-card") == DIFF_LIMIT, "自检并排卡片 5 张",
              "cards=" + str(self_html.count("data-diff-card")))

        log.line("[http-gateway] 用例 3/3：HttpGateway 对比 v1 vs v2（降分 0.5）")
        compare_transport = FakeTransport(keywords_by_sample(DATASET))
        compare_outcome = run_pipeline(root / "runs", ratings_dir, "v2", "v1", "http-v2-vs-v1",
                                       compare_transport)
        merge_results = read_results(compare_outcome.run_dir)
        dataset = load_dataset(DATASET)
        diffs = build_diffs(dataset, list(merge_results["v1"].values()),
                            list(merge_results["v2"].values()), dataset.dimensions)
        relevance = [check_item for check_item in compare_outcome.gate["checks"]
                     if check_item.get("rule") == "dimension_drop"
                     and check_item.get("dimension") == "relevance"][0]
        compare_html = (compare_outcome.run_dir / "report.html").read_text(encoding="utf-8")
        feature_ok = all(request["payload"]["feature_code"] == FEATURE_CODE
                         and request["payload"]["metadata"]["billing_feature"] == FEATURE_CODE
                         and request["payload"]["tags"][0] == FEATURE_CODE
                         and request["headers"]["X-Feature-Code"] == FEATURE_CODE
                         for request in compare_transport.requests)
        credential_ok = all("Authorization" not in request["payload"]
                            and CREDENTIAL not in json.dumps(request["payload"], ensure_ascii=False)
                            and request["headers"]["Authorization"] == "Bearer " + CREDENTIAL
                            for request in compare_transport.requests)
        response_ok = all(isinstance(raw.get("output"), dict)
                          and isinstance(raw.get("usage"), dict)
                          for raw in compare_transport.responses)
        check(compare_outcome.exit_code == 1, "对比运行退出码 1",
              "exit=" + str(compare_outcome.exit_code))
        check(compare_outcome.gate["status"] == "FAIL", "闸门 FAIL")
        check(relevance["drop"] == 0.5 and relevance["status"] == "fail",
              "relevance 降幅 0.500 且该维度 fail", "drop=" + str(relevance["drop"]))
        check(compare_outcome.target_metrics["schema_pass_rate"] == 1.0, "Schema 100%")
        check(compare_outcome.target_metrics["veto_count"] == 0, "一票否决 0")
        check(len(diffs) == DIFF_LIMIT and any(item["diff_score"] > 0 for item in diffs),
              "差异列表 5 条且差值 > 0",
              "max_diff=" + str(max(item["diff_score"] for item in diffs)))
        check(compare_html.count("data-diff-card") == DIFF_LIMIT, "对比并排卡片 5 张",
              "cards=" + str(compare_html.count("data-diff-card")))
        check(merge_results["v1"]["ep-001"]["scores"]["relevance"] == 4.0,
              "两名评分人均值合并（ep-001 v1 relevance=4.0）")
        check(merge_results["v1"]["ep-001"]["output"] != merge_results["v2"]["ep-001"]["output"],
              "v1 与 v2 内容不同（受控）")
        check(len(compare_transport.requests) == 40, "对比请求数 40",
              "requests=" + str(len(compare_transport.requests)))
        check(feature_ok, "所有请求 feature_code=ops.eval")
        check(credential_ok, "凭据只进 Authorization 头，不进请求体")
        check(response_ok, "响应体是合法网关 JSON（output + usage）")

        log.line("[http-gateway] run_ids: " + " ".join([stub_outcome.run_id, self_outcome.run_id,
                                                       compare_outcome.run_id]))
    finally:
        if args.keep:
            log.line("[http-gateway] 临时目录已保留（未写入日志）")
        else:
            shutil.rmtree(root, ignore_errors=True)

    if failures:
        log.line("RESULT: FAIL cases=3 failed=" + str(len(failures)) + " reason=" + failures[0])
        if log_handle is not None:
            log_handle.close()
        return 1
    log.line("RESULT: PASS cases=3 stub_selfcheck=1 http_pipeline=1 gate_fail=1 diff_cards=5"
             + " samples=20 requests=80")
    if log_handle is not None:
        log_handle.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

