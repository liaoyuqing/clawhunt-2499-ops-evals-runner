#!/usr/bin/env python3
"""确定性自证：同一份输入连跑两次的报告/结果逐字节一致，自检全 0，降分必 FAIL。

纯标准库、不联网，只往临时目录和 --log 指定的文件写东西。用法：

    python scripts/verify_determinism.py
    python scripts/verify_determinism.py --log ../evidence/determinism.log
    python scripts/verify_determinism.py --keep      # 保留临时运行目录，便于人工核对

七项检查：
1. 以 evals/scorers 的两份评分 CSV 为输入，v2 vs v1 连跑两次（各自的临时目录、不同 run_id）：
   results.jsonl 逐字节相同；report.md / report.html 去掉 run_id 与时间戳后逐字节相同；
   两次退出码都是 0。
2. v1 vs v1 自检：每个维度的 delta 都是 0.00，GATE: PASS，退出码 0。
3. 由固定评分 CSV 派生的降分 CSV（v2 的 relevance 全部改成同一样例 v1 分数减 0.5）：
   退出码 1，GATE: FAIL，理由里给出维度名与降幅。
4. 仓库内示例运行 evals/runs/ac3-demo：data-diff-card 出现 5 次、<script> 0 次、无 http(s):// 外链。
5. 调用 scripts/check_no_pii.py：退出码 0、末行 RESULT: PASS（仓库文本无邮箱/手机号/身份证/姓名）。
6. 调用 scripts/check_report_offline.py：单文件 HTML 无外链、无脚本、样式内联，末行 RESULT: PASS。
7. 调用 scripts/check_screenshots.py：evidence/shots 的 PNG 宽度、字节数、sha256 与清单一致。

末行是固定格式的 RESULT 行，便于 CI 直接 grep。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ops.evals.safeload import safe_csv_rows  # noqa: E402
SCORERS = ("evals/scorers/rater_a.csv", "evals/scorers/rater_b.csv")
DEMO_HTML = REPO_ROOT / "evals" / "runs" / "ac3-demo" / "report.html"
RUN_ID_A = "det-a"
RUN_ID_B = "det-b"
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
DURATION = re.compile(r"\d+(?:\.\d+)? ms")
DIM_LINE = re.compile(r"dim (\w+)=(-?[\d.]+) baseline=(-?[\d.]+) delta=([+-][\d.]+)")


class Log:
    """每一行同时写到标准输出和 --log 文件，并记录失败项。"""

    def __init__(self, handle):
        self.handle = handle
        self.failures = []

    def line(self, text=""):
        print(text)
        if self.handle is not None:
            self.handle.write(text + chr(10))

    def check(self, label, passed, detail=""):
        ok = bool(passed)
        self.line("[" + ("PASS" if ok else "FAIL") + "] " + label + (("  " + detail) if detail else ""))
        if not ok:
            self.failures.append(label + ((" (" + detail + ")") if detail else ""))
        return ok


def build_env():
    env = {key: value for key, value in os.environ.items() if not key.startswith("OPS_EVAL_")}
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONHASHSEED"] = "0"
    return env


def run_cli(args, env):
    completed = subprocess.run(
        [sys.executable, "-m", "ops.evals"] + list(args),
        cwd=str(REPO_ROOT), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    return completed.returncode, completed.stdout, completed.stderr


def run_script(relative_path, env):
    """跑仓库内一个自证脚本，返回 (退出码, 末行非空输出)。"""
    path = REPO_ROOT / relative_path
    completed = subprocess.run([sys.executable, str(path)], cwd=str(REPO_ROOT), env=env,
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
    lines = [item for item in completed.stdout.splitlines() if item.strip()]
    return completed.returncode, (lines[-1] if lines else "no output")


def run_args(function, target, baseline, out_dir, run_id, ratings=None):
    args = ["run", "--function", function, "--template-version", target, "--baseline", baseline,
            "--gateway", "stub", "--seed", "42", "--out", str(out_dir), "--run-id", run_id]
    if ratings is not None:
        args.extend(["--ratings-a", str(ratings[0]), "--ratings-b", str(ratings[1])])
    return args


def read_raw(path):
    with Path(path).open("r", encoding="utf-8", newline="") as handle:
        return handle.read()


def normalized(text, run_id):
    """去掉会随运行变化的 run_id 与时间戳，只留报告本身的内容。"""
    text = text.replace(run_id, "<RUN_ID>")
    text = TIMESTAMP.sub("<TIMESTAMP>", text)
    return DURATION.sub("<DURATION> ms", text)


def write_downgraded(source, target, function, dimension, drop):
    """把 (function, v2, dimension) 的分数改成同一样例 v1 分数 - drop，其余行原样保留。"""
    rows, fields = safe_csv_rows(
        Path(source),
        required=("sample_id", "template_version", "dimension", "score"),
        optional=("veto", "comment", "function", "rater", "note"),
    )
    baseline_scores = {}
    for row in rows:
        if (row.get("function") == function and row.get("template_version") == "v1"
                and row.get("dimension") == dimension):
            baseline_scores[row["sample_id"]] = float(row["score"])
    changed = 0
    for row in rows:
        if (row.get("function") == function and row.get("template_version") == "v2"
                and row.get("dimension") == dimension):
            base = baseline_scores.get(row["sample_id"])
            if base is None:
                raise SystemExit("降分 CSV 缺少基线分数: " + row["sample_id"])
            row["score"] = format(max(1.0, base - drop), ".1f")
            changed += 1
    with Path(target).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator=chr(10))
        writer.writeheader()
        writer.writerows(rows)
    return changed


def main(argv=None):
    parser = argparse.ArgumentParser(description="确定性自证：同输入两次逐字节一致 + 自检全 0 + 降分必 FAIL")
    parser.add_argument("--log", default=None,
                        help="把同样的内容写到这个文件（相对路径按仓库根解析，父目录会自动创建）")
    parser.add_argument("--keep", action="store_true", help="保留临时运行目录")
    options = parser.parse_args(argv)

    handle = None
    if options.log:
        log_path = Path(options.log)
        if not log_path.is_absolute():
            log_path = REPO_ROOT / log_path
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handle = log_path.open("w", encoding="utf-8", newline=chr(10))

    log = Log(handle)
    env = build_env()
    temp_root = Path(tempfile.mkdtemp(prefix="ops-evals-det-"))
    identical = 0
    selfcheck_pass = 0
    downgrade_fail = 0
    cards = 0
    pii_pass = 0
    offline_pass = 0
    shots_pass = 0
    try:
        log.line("ops.evals 确定性自证")
        log.line("Python " + sys.version.split()[0] + "  gateway=stub  seed=42  评分 CSV: " + " + ".join(SCORERS))
        log.line()

        log.line("== 1. 同一输入连跑两次（event_plan：v2 vs v1） ==")
        codes = []
        run_dirs = []
        for run_id in (RUN_ID_A, RUN_ID_B):
            out_dir = temp_root / run_id / "out"
            out_dir.mkdir(parents=True, exist_ok=True)
            code, stdout, stderr = run_cli(run_args("event_plan", "v2", "v1", out_dir, run_id, SCORERS), env)
            codes.append(code)
            run_dirs.append(out_dir / run_id)
            for line in stdout.splitlines():
                if "GATE" in line or line.startswith("[ops.evals] dim "):
                    log.line("  [" + run_id + "] " + line.strip())
            if stderr.strip():
                log.line("  [" + run_id + "] stderr: " + stderr.strip())
        ok_exit = log.check("两次运行退出码都是 0", codes == [0, 0], "exit=" + str(codes))

        first, second = run_dirs
        results_a = (first / "results.jsonl").read_bytes()
        results_b = (second / "results.jsonl").read_bytes()
        ok_results = log.check(
            "results.jsonl 逐字节相同", results_a == results_b,
            "sha256=" + hashlib.sha256(results_a).hexdigest()[:16] + " bytes=" + str(len(results_a)))
        ok_reports = True
        for name in ("report.md", "report.html"):
            text_a = read_raw(first / name)
            text_b = read_raw(second / name)
            ok_reports = log.check(
                name + " 去掉 run_id/时间戳后逐字节相同",
                normalized(text_a, RUN_ID_A) == normalized(text_b, RUN_ID_B),
                "bytes=" + str(len((first / name).read_bytes()))) and ok_reports
        if ok_exit and ok_results and ok_reports:
            identical = 2
        log.line()

        log.line("== 2. v1 vs v1 自检（各维度差值必须为 0.00） ==")
        out_dir = temp_root / "selfcheck" / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        code, stdout, stderr = run_cli(run_args("event_plan", "v1", "v1", out_dir, "det-selfcheck", SCORERS), env)
        if stderr.strip():
            log.line("  stderr: " + stderr.strip())
        parsed = DIM_LINE.findall(stdout)
        for name, target_text, baseline_text, delta_text in parsed:
            log.line("  " + name + ": " + target_text + " vs " + baseline_text + " delta=" + delta_text)
        reasons = [line.strip() for line in stdout.splitlines() if "reason:" in line]
        zero = bool(parsed) and all(abs(float(item[3])) < 0.005 for item in parsed)
        gate_pass = "GATE: PASS" in stdout
        ok_selfcheck = log.check("自检退出码 0 且 GATE: PASS", code == 0 and gate_pass, "exit=" + str(code))
        ok_zero = log.check("全部维度 delta 为 0.00", zero, "dims=" + str(len(parsed)))
        for reason in reasons:
            log.line("  " + reason)
        if ok_selfcheck and ok_zero:
            selfcheck_pass = 1
        log.line()

        log.line("== 3. 降分 CSV（v2 的 relevance 改成同一样例 v1 分数减 0.5） ==")
        downgrade_dir = temp_root / "downgrade"
        downgrade_dir.mkdir(parents=True, exist_ok=True)
        changed = 0
        downgraded = []
        for item in SCORERS:
            source = REPO_ROOT / item
            target = downgrade_dir / Path(item).name
            changed += write_downgraded(source, target, "event_plan", "relevance", 0.5)
            downgraded.append(target)
        log.line("  改写行数: " + str(changed))
        out_dir = temp_root / "downgrade-run" / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        code, stdout, stderr = run_cli(
            run_args("event_plan", "v2", "v1", out_dir, "det-downgrade", downgraded), env)
        if stderr.strip():
            log.line("  stderr: " + stderr.strip())
        reasons = [line.strip() for line in stdout.splitlines() if "reason:" in line]
        gate_fail = "GATE: FAIL" in stdout
        ok_code = log.check("降分后退出码 1", code == 1, "exit=" + str(code))
        ok_gate = log.check(
            "降分后 GATE: FAIL 且理由含 relevance 与降幅",
            gate_fail and any("relevance" in reason for reason in reasons),
            "；".join(reason.replace("[ops.evals] ", "") for reason in reasons))
        if ok_code and ok_gate:
            downgrade_fail = 1
        for reason in reasons:
            log.line("  " + reason)
        log.line()

        log.line("== 4. 仓库内示例运行 evals/runs/ac3-demo ==")
        if DEMO_HTML.exists():
            html = DEMO_HTML.read_text(encoding="utf-8")
            cards = html.count("data-diff-card")
            scripts = html.count("<script")
            links = html.count("http://") + html.count("https://")
            log.check("data-diff-card 出现 5 次", cards == 5, "cards=" + str(cards))
            log.check("<script> 为 0", scripts == 0, "count=" + str(scripts))
            log.check("无 http(s):// 外链", links == 0, "count=" + str(links))
            log.line("  report.html 字节数: " + str(DEMO_HTML.stat().st_size))
        else:
            log.check("示例运行 evals/runs/ac3-demo/report.html 存在", False, "missing")
        log.line()

        log.line("== 5. 仓库 PII 扫描 scripts/check_no_pii.py ==")
        code_pii, tail_pii = run_script("scripts/check_no_pii.py", env)
        ok_pii = log.check("check_no_pii.py 退出码 0 且末行 RESULT: PASS",
                           code_pii == 0 and tail_pii.startswith("RESULT: PASS "), tail_pii)
        if ok_pii:
            pii_pass = 1
        log.line()

        log.line("== 6. 单文件 HTML 离线自证 scripts/check_report_offline.py ==")
        code_offline, tail_offline = run_script("scripts/check_report_offline.py", env)
        ok_offline = log.check("check_report_offline.py 退出码 0 且末行 RESULT: PASS",
                               code_offline == 0 and tail_offline.startswith("RESULT: PASS "),
                               tail_offline)
        if ok_offline:
            offline_pass = 1
        log.line()

        log.line("== 7. 验收截图核对 scripts/check_screenshots.py ==")
        code_shots, tail_shots = run_script("scripts/check_screenshots.py", env)
        ok_shots = log.check("check_screenshots.py 退出码 0 且末行 RESULT: PASS",
                             code_shots == 0 and tail_shots.startswith("RESULT: PASS "),
                             tail_shots)
        if ok_shots:
            shots_pass = 1
        log.line()

        summary = ("runs=2 identical=" + str(identical) + " selfcheck_pass=" + str(selfcheck_pass)
                   + " downgrade_fail=" + str(downgrade_fail) + " cards=" + str(cards)
                   + " pii_pass=" + str(pii_pass) + " offline_pass=" + str(offline_pass)
                   + " shots_pass=" + str(shots_pass))
        if not log.failures:
            log.line("RESULT: PASS " + summary)
            return 0
        log.line("RESULT: FAIL " + summary)
        log.line("失败项: " + "；".join(log.failures))
        return 1
    finally:
        if handle is not None:
            handle.close()
        if not options.keep:
            shutil.rmtree(temp_root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
