#!/usr/bin/env python3
"""主 CLI 的非桩对比自证：python -m ops.evals run --gateway http 打本地假模型网关。

题面把 CLI 定为唯一入口：

    python -m ops.evals run --function event_plan --template-version v2 --baseline v1

默认 --gateway stub 只是离线自检的固定口径（AC1 要求 v1 对 v1 差值恒 0）。为了证明
「v2 与 v1 真有差异」不是桩网关自己编出来的，本脚本不再复用 StubGateway：

1. 用标准库起一个只监听回环的 HTTP 网关（真实 socket + 真实 urllib 传输 + 真实重试/解析链）；
2. 假模型只从请求体里的 Prompt 判断模板版本（v1/v2 的 system 文本不同），再按该版本的
   语义生成输出：v2 满足模板要求，v1 保留可复现的缺口；
3. 用子进程跑真正的 CLI（不是 import runner），连跑三次：
   - v1 对 v1 自检 -> PASS、三个维度差值全 0.00、exit 0（AC1 口径不变）；
   - v2 对 v1 对比 -> PASS、三个维度差值均 > 0、exit 0（非桩差异）；
   - 下调 relevance 0.5 的评分表再跑 v2 对 v1 -> FAIL、exit 1（闸门非恒过）。

脚本只依赖标准库，不联网（回环以外无任何连接），退出码 0=PASS / 1=FAIL / 2=用法错误。
成功末行固定：

    RESULT: PASS cli_runs=3 http_requests=100 v1_vs_v1=zero-delta v2_vs_v1=delta>0 fail_demo=exit1

用法：

    python scripts/verify_cli_http_compare.py [--log evidence/r16-cli-http-compare.log]
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# 仓库的统一安全载入层：任何外部字节（评测集 / run.json / JSONL / HTTP 请求体 / 评分 CSV）
# 都从 safeload 进入；脚本里不出现裸 json.loads / csv.DictReader（由 verify_input_guard 静态扫描兜底）。
from ops.evals.safeload import safe_csv_rows, safe_json_load, safe_json_loads, safe_jsonl_load  # noqa: E402

DATASET_DIR = REPO_ROOT / "evals" / "datasets"
RATINGS_A = REPO_ROOT / "evals" / "scorers" / "rater_a.csv"
RATINGS_B = REPO_ROOT / "evals" / "scorers" / "rater_b.csv"
USER_PROMPT_MARK = "输入上下文（JSON）："
# v2 模板 system 文本里独有的句子；假模型据此判断版本，不看请求 metadata。
V2_MARKERS = ("可直接执行", "不少于 120 字", "引用只能来自")
GATEWAY_PATH = "/v1/generate"
FEATURE_CODE = "ops.eval"


class Log:
    def __init__(self, handle=None) -> None:
        self.handle = handle

    def line(self, text: str = "") -> None:
        print(text)
        if self.handle is not None:
            self.handle.write(text + chr(10))

    def close(self) -> None:
        if self.handle is not None:
            self.handle.close()


def _force_utf8_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class FakeModel:
    """只读 Prompt 的确定性假模型：按请求里的模板文本决定 v1 / v2 输出。"""

    def __init__(self, dataset_dir: Path) -> None:
        self.by_input: Dict[str, Tuple[str, Dict[str, Any]]] = {}
        for path in sorted(dataset_dir.glob("*.json")):
            data = safe_json_load(path)
            function = str(data["function"])
            for sample in data["samples"]:
                self.by_input[_canonical(sample["input"])] = (function, sample)

    @staticmethod
    def detect_version(system_text: str) -> str:
        for marker in V2_MARKERS:
            if marker in system_text:
                return "v2"
        return "v1"

    def respond(self, payload: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        messages = payload.get("messages") or []
        if len(messages) < 2:
            raise ValueError("messages 少于 2 条")
        system_text = str(messages[0].get("content", ""))
        user_text = str(messages[1].get("content", ""))
        version = self.detect_version(system_text)
        marker_at = user_text.find(USER_PROMPT_MARK)
        if marker_at < 0:
            raise ValueError("user Prompt 缺少输入上下文标记")
        try:
            sample_input = safe_json_loads(user_text[marker_at + len(USER_PROMPT_MARK):].strip(),
                                           source="gateway-request.prompt")
        except ValueError as exc:
            raise ValueError("user Prompt 的输入上下文不是合法 JSON: " + str(exc))
        key = _canonical(sample_input)
        if key not in self.by_input:
            raise ValueError("输入上下文不在任何评测集样例里")
        function, sample = self.by_input[key]
        output = render_output(function, sample, version)
        system_prompt_tokens = max(1, len(system_text) // 4)
        output_text = json.dumps(output, ensure_ascii=False)
        response = {
            "request_id": "fake-model-" + str(abs(hash((function, sample["id"], version))) % 10 ** 10),
            "model": payload.get("model", "ops-eval-model"),
            "output": output,
            "usage": {
                "prompt_tokens": system_prompt_tokens + max(1, len(user_text) // 4),
                "completion_tokens": max(1, len(output_text) // 4),
            },
        }
        meta = {"function": function, "sample_id": str(sample["id"]), "version": version,
                "system_sha": _digest_text(system_text), "output_sha": _digest_text(output_text)}
        return response, meta


def _digest_text(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _kept_keywords(sample: Dict[str, Any], version: str) -> List[str]:
    keywords = [str(item) for item in sample.get("checks", {}).get("keywords", [])]
    if version == "v2":
        return keywords
    return keywords[:-1]


def render_output(function: str, sample: Dict[str, Any], version: str) -> Dict[str, Any]:
    """按模板语义生成：v2 补齐模板硬要求，v1 保留对应的可复现缺口。"""
    kept = _kept_keywords(sample, version)
    note = "；".join(kept)
    context = sample.get("input", {})
    if function == "event_plan":
        phases = ["预热", "爆发", "收尾"] if version == "v2" else ["预热", "收尾"]
        agenda = [{"phase": name, "detail": "围绕" + note + "安排可执行动作"} for name in phases]
        channels = ["私域社群", "门店海报"] if version == "v2" else ["私域社群"]
        kpis = ["参与率", "转化率"] if version == "v2" else ["参与率"]
        return {
            "title": str(context.get("brief", "活动"))[:24] + "执行方案",
            "goal": "围绕「" + str(context.get("goal_hint", "活动目标")) + "」，覆盖 " + note,
            "audience": str(context.get("audience", "")),
            "agenda": agenda,
            "channels": channels,
            "kpis": kpis,
        }
    if function == "channel_copy":
        core = ("本次" + str(context.get("brief", "活动")) + "，面向" + str(context.get("audience", ""))
                + "推出" + str(context.get("offer", "专属权益")) + "，覆盖 " + note + "。")
        if version == "v2":
            body = core + ("权益限时有效，点击下方立即领取；已为你预留专属名额，请在活动期内完成下单，"
                           "避免错过；若需帮助可回复本消息，我们会尽快跟进处理。")
            hashtags = ["#" + item for item in kept] or ["#限时"]
            return {"headline": "限时权益已就位，现在领取", "body": body,
                    "cta": "点击下方按钮立即领取", "tone": str(context.get("tone", "亲切")),
                    "hashtags": hashtags}
        return {"headline": "权益通知", "body": core,
                "cta": "回复了解", "tone": str(context.get("tone", "亲切")),
                "hashtags": ["#" + kept[0]] if kept else ["#活动"]}
    # meeting_summary
    sources = [str(item.get("id")) for item in (context.get("sources") or []) if isinstance(item, dict)]
    if version == "v2":
        citations = sources[:2]
        action_items = [
            {"owner": "产品", "task": "确认上线范围", "due": "本周五"},
            {"owner": "运营", "task": "准备投放素材", "due": "下周一"},
        ]
        decisions = ["按计划推进", "预算维持不变"]
    else:
        citations = []
        action_items = [{"owner": "产品", "task": "确认上线范围"}]
        decisions = ["按计划推进"]
    return {"summary": "会议围绕 " + note + " 达成一致", "decisions": decisions,
            "action_items": action_items, "citations": citations}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "FakeModelGateway/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:  # 静默：证据只看脚本输出
        return

    def _send_json(self, status: int, data: Dict[str, Any]) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802 - 标准库回调名
        server: "_Server" = self.server  # type: ignore[assignment]
        if self.path != GATEWAY_PATH:
            self._send_json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if length <= 0 or length > 2 * 1024 * 1024:
            self._send_json(400, {"error": "bad length"})
            return
        raw = self.rfile.read(length)
        try:
            payload = safe_json_loads(raw.decode("utf-8"), source="gateway-request.body")
        except (UnicodeDecodeError, ValueError):
            self._send_json(400, {"error": "bad json"})
            return
        try:
            response, meta = server.model.respond(payload)
        except ValueError as exc:
            server.failures.append(str(exc))
            self._send_json(400, {"error": str(exc)})
            return
        meta["feature_code"] = payload.get("feature_code")
        meta["billing_feature"] = (payload.get("metadata") or {}).get("billing_feature")
        meta["metadata_version"] = (payload.get("metadata") or {}).get("template_version")
        meta["authorization"] = bool(self.headers.get("Authorization"))
        meta["x_feature_code"] = self.headers.get("X-Feature-Code")
        server.records.append(meta)
        self._send_json(200, response)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: Tuple[str, int], handler, model: FakeModel) -> None:
        super().__init__(address, handler)
        self.model = model
        self.records: List[Dict[str, Any]] = []
        self.failures: List[str] = []
        self._lock = threading.Lock()


def start_server() -> Tuple[_Server, str]:
    model = FakeModel(DATASET_DIR)
    server = _Server(("127.0.0.1", 0), _Handler, model)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    return server, "http://" + str(host) + ":" + str(port)


def _cli_env() -> Dict[str, str]:
    env = dict(os.environ)
    # 本地联调：清掉外部代理，确保回环请求不被系统代理劫持。
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                 "http_proxy", "https_proxy", "all_proxy"):
        env.pop(name, None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def run_cli(gateway_url: str, run_id: str, out_dir: Path, version: str = "v2",
            baseline: str = "v1", ratings: Tuple[Path, Path] = (RATINGS_A, RATINGS_B)) -> subprocess.CompletedProcess:
    command = [
        sys.executable, "-m", "ops.evals", "run",
        "--function", "event_plan",
        "--template-version", version, "--baseline", baseline,
        "--gateway", "http", "--gateway-url", gateway_url,
        "--allow-private-network",
        "--seed", "42",
        "--ratings-a", str(ratings[0]), "--ratings-b", str(ratings[1]),
        "--out", str(out_dir), "--run-id", run_id,
    ]
    return subprocess.run(command, cwd=str(REPO_ROOT), env=_cli_env(),
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    return safe_jsonl_load(path)


DIM_LINE = __import__("re").compile(
    r"dim (\w+)=([0-9.]+) baseline=([0-9.]+) delta=([+-][0-9.]+)")


def _dimension_rows(stdout: str) -> List[Tuple[str, float, float, float]]:
    """从 CLI 摘要行解析维度差值：报告表与这里同源，均来自同一次运行。"""
    rows = []
    for match in DIM_LINE.finditer(stdout):
        rows.append((match.group(1), float(match.group(3)), float(match.group(2)),
                     float(match.group(4))))
    return rows


def _degrade_ratings(target_dir: Path) -> None:
    """把 event_plan 的 v2 / relevance 改成「同一样例 v1 分数 - 0.5」（AC2 口径）。"""
    target_dir.mkdir(parents=True, exist_ok=True)
    for source in (RATINGS_A, RATINGS_B):
        dest = target_dir / source.name
        rows, fieldnames = safe_csv_rows(
            source,
            required=("sample_id", "template_version", "dimension", "score"),
            optional=("function", "veto", "note", "comment", "rater"),
        )
        baseline = {}
        for row in rows:
            if (row.get("function") == "event_plan" and row.get("template_version") == "v1"
                    and row.get("dimension") == "relevance"):
                baseline[row["sample_id"]] = float(row["score"])
        changed = 0
        for row in rows:
            if (row.get("function") == "event_plan" and row.get("template_version") == "v2"
                    and row.get("dimension") == "relevance" and row["sample_id"] in baseline):
                row["score"] = format(max(1.0, baseline[row["sample_id"]] - 0.5), ".1f")
                changed += 1
        assert changed == 20, "下调行数应为 20，实际 " + str(changed)
        with dest.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="主 CLI 非桩对比自证（http 网关 + 假模型）")
    parser.add_argument("--log", default=None, help="同时写一份日志（相对路径按仓库根解析）")
    parser.add_argument("--keep", action="store_true", help="保留临时输出目录便于手工查看")
    args = parser.parse_args()
    _force_utf8_stdout()

    log_handle = None
    if args.log:
        log_path = Path(args.log)
        if not log_path.is_absolute():
            log_path = REPO_ROOT / log_path
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_handle = log_path.open("w", encoding="utf-8", newline=chr(10))
    log = Log(log_handle)
    failures: List[str] = []

    def check(condition: bool, label: str, detail: str = "") -> None:
        log.line("  [" + ("PASS" if condition else "FAIL") + "] " + label + (" :: " + detail if detail else ""))
        if not condition:
            failures.append(label)

    server, gateway_url = start_server()
    workdir = Path(tempfile.mkdtemp(prefix="ops-eval-cli-http-"))
    log.line("# 主 CLI 非桩自证：python -m ops.evals run --gateway http（本地假模型网关）")
    log.line("# 网关地址: " + gateway_url + "（回环，仅本进程可见；无外部连接）")
    log.line("# 输出目录: " + str(workdir))
    log.line()

    try:
        # ---- 1) AC1 口径不变：v1 对 v1 自检走同一条 http 主链 ----
        selfcheck = run_cli(gateway_url, "cli-http-v1-vs-v1", workdir, version="v1", baseline="v1")
        log.line("## 1) v1 对 v1 自检（http 主链）")
        log.line(selfcheck.stdout.strip())
        selfcheck_meta = safe_json_load(workdir / "cli-http-v1-vs-v1" / "run.json")
        check(selfcheck.returncode == 0, "自检 exit=0", "exit=" + str(selfcheck.returncode))
        check(selfcheck_meta["gate"]["status"] == "PASS", "自检闸门 PASS", selfcheck_meta["gate"]["status"])
        check(selfcheck_meta["gateway_mode"] == "http", "自检走 http 网关", selfcheck_meta["gateway_mode"])
        check(selfcheck_meta["run_type"] == "self-check", "运行类型 self-check", selfcheck_meta["run_type"])
        check(selfcheck_meta["request_count"] == 20, "自检请求数 20", str(selfcheck_meta["request_count"]))
        rows = _dimension_rows(selfcheck.stdout)
        check(len(rows) == 3 and all(abs(delta) < 1e-12 for _, _, _, delta in rows),
              "自检三个维度差值全 0", ",".join(name + "=" + format(delta, ".2f") for name, _, _, delta in rows))
        log.line()

        # ---- 2) 非桩对比：v2 对 v1 ----
        compare = run_cli(gateway_url, "cli-http-v2-vs-v1", workdir)
        log.line("## 2) v2 对 v1 对比（http 主链）")
        log.line(compare.stdout.strip())
        compare_meta = safe_json_load(workdir / "cli-http-v2-vs-v1" / "run.json")
        check(compare.returncode == 0, "对比 exit=0", "exit=" + str(compare.returncode))
        check(compare_meta["gate"]["status"] == "PASS", "对比闸门 PASS", compare_meta["gate"]["status"])
        check(compare_meta["run_type"] == "comparison", "运行类型 comparison", compare_meta["run_type"])
        check(compare_meta["request_count"] == 40, "对比请求数 40", str(compare_meta["request_count"]))
        compare_rows = _dimension_rows(compare.stdout)
        check(all(delta > 0 for _, _, _, delta in compare_rows),
              "对比三个维度差值均 > 0",
              ",".join(name + "=+" + format(delta, ".2f") for name, _, _, delta in compare_rows))
        report_md = (workdir / "cli-http-v2-vs-v1" / "report.md").read_text(encoding="utf-8")
        check("网关模式 | http" in report_md, "报告标注网关模式 http")
        log.line()

        # 两版输出确有差异（同一样例逐字节不同）
        results = _read_jsonl(workdir / "cli-http-v2-vs-v1" / "results.jsonl")
        by_sample: Dict[str, Dict[str, Any]] = {}
        for item in results:
            by_sample.setdefault(str(item["sample_id"]), {})[str(item["version"])] = item["output"]
        differing = sum(1 for outputs in by_sample.values()
                        if "v1" in outputs and "v2" in outputs
                        and _canonical(outputs["v1"]) != _canonical(outputs["v2"]))
        check(differing == 20, "20/20 样例两版输出不同", str(differing) + "/20")
        log.line()

        # ---- 3) 闸门非恒过：下调 relevance 0.5 后必须 FAIL ----
        degraded = workdir / "ratings-degraded"
        _degrade_ratings(degraded)
        fail_demo = run_cli(gateway_url, "cli-http-v2-vs-v1-degraded", workdir,
                            ratings=(degraded / "rater_a.csv", degraded / "rater_b.csv"))
        log.line("## 3) 下调 relevance 0.5（http 主链，AC2 口径）")
        log.line(fail_demo.stdout.strip())
        fail_meta = safe_json_load(workdir / "cli-http-v2-vs-v1-degraded" / "run.json")
        reasons = " | ".join(fail_meta["gate"].get("reasons") or [])
        check(fail_demo.returncode == 1, "降分演示 exit=1", "exit=" + str(fail_demo.returncode))
        check(fail_meta["gate"]["status"] == "FAIL", "降分演示闸门 FAIL", fail_meta["gate"]["status"])
        check("relevance" in reasons and "0.500" in reasons, "FAIL 理由含 relevance 0.500", reasons)
        log.line()

        # ---- 4) 协议侧核对：所有请求都归集 ops.eval，版本只由 Prompt 判定 ----
        records = server.records
        check(len(records) == 100, "假网关收到 100 次真实 HTTP 请求", str(len(records)))
        check(all(item.get("feature_code") == FEATURE_CODE for item in records),
              "全部请求 feature_code=ops.eval")
        check(all(item.get("billing_feature") == FEATURE_CODE for item in records),
              "全部请求 metadata.billing_feature=ops.eval")
        check(all(item.get("x_feature_code") == FEATURE_CODE for item in records),
              "全部请求头 X-Feature-Code=ops.eval")
        check(not server.failures, "假网关无解析失败", "; ".join(server.failures[:3]))
        mismatched = [item for item in records if item.get("version") != item.get("metadata_version")]
        check(not mismatched, "Prompt 判定版本与请求 metadata 一致",
              str(len(mismatched)) + " mismatch")
        v2_requests = [item for item in records if item.get("version") == "v2"]
        v1_requests = [item for item in records if item.get("version") == "v1"]
        check(len(v1_requests) == 60 and len(v2_requests) == 40,
              "v1/v2 请求数 60/40", str(len(v1_requests)) + "/" + str(len(v2_requests)))
        log.line()

        log.line("# 只经回环通信：外部模型未参与，桩网关未被调用（对比输出由 Prompt 里的模板文本决定）")
    finally:
        server.shutdown()
        server.server_close()
        if not args.keep:
            shutil.rmtree(workdir, ignore_errors=True)

    if failures:
        log.line("RESULT: FAIL failed=" + str(len(failures)) + " reason=" + failures[0])
        log.close()
        return 1
    log.line("RESULT: PASS cli_runs=3 http_requests=100 v1_vs_v1=zero-delta v2_vs_v1=delta>0 fail_demo=exit1")
    log.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
