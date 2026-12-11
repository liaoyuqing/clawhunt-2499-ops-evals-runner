#!/usr/bin/env python3
"""AC2 单点演示：把 relevance 维度评分整体下调 0.5，跑完整评测流程，闸门必须 FAIL、退出码 1。

为什么单独有这条脚本：验收条款写的是「人为把某维度评分下调 0.5 后运行输出 FAIL」。
tests/test_downgrade_half_point.py 用单测固定了这条；本脚本再走一遍完整 CLI（python -m ops.evals run），
把「降分 CSV -> 批跑 -> 闸门 -> 报告 -> 退出码」连起来跑给人看，末行是固定格式的 RESULT，便于 grep。

做法：从 evals/ratings/event_plan/{rater_a,rater_b}.csv 复制到临时目录，
把 v2 的 relevance 分数改成「同一样例 v1 分数 - 0.5」，其余维度与样例全部不动；
然后用这两份 CSV 跑 event_plan v2 vs v1（stub 网关、固定 seed、临时输出目录）。

用法：

    python scripts/demo_downgrade_half.py
    python scripts/demo_downgrade_half.py --log evidence/ac2-downgrade-half.log
    python scripts/demo_downgrade_half.py --keep   # 保留临时运行目录，便于人工看报告

成功末行（退出码 0）：

    RESULT: PASS downgrade=0.5 dimension=relevance gate=FAIL exit_code=1
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ops.evals.safeload import load_run_meta, safe_csv_rows  # noqa: E402
RATINGS_DIR = REPO_ROOT / "evals" / "ratings" / "event_plan"
DIMENSION = "relevance"
DOWNGRADE = 0.5
RUN_ID = "downgrade-half"


class Log:
    """同一行同时写标准输出与 --log 文件。"""

    def __init__(self, handle):
        self.handle = handle

    def line(self, text=""):
        print(text)
        if self.handle is not None:
            self.handle.write(text + chr(10))


def _force_utf8_stdout() -> None:
    """Windows 控制台默认 GBK，固定成 UTF-8，保证日志与屏幕输出一致。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def build_env():
    env = {key: value for key, value in os.environ.items() if not key.startswith("OPS_EVAL_")}
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONHASHSEED"] = "0"
    return env


def redact(text: str, root: Path) -> str:
    """临时目录的真实路径不写进日志，统一替换成 <temp>。"""
    return text.replace(str(root), "<temp>").replace(str(root).replace(chr(92), "/"), "<temp>")


def downgrade_csv(source: Path, target: Path) -> int:
    """把 v2 的 relevance 改成「同一样例 v1 分数 - 0.5」，其余行原样保留。"""
    rows, fields = safe_csv_rows(
        source,
        required=("sample_id", "template_version", "dimension", "score"),
        optional=("veto", "comment", "function", "rater", "note"),
    )
    baseline = {}
    for row in rows:
        if row.get("template_version") == "v1" and row.get("dimension") == DIMENSION:
            baseline[row["sample_id"]] = float(row["score"])
    changed = 0
    for row in rows:
        if row.get("template_version") == "v2" and row.get("dimension") == DIMENSION:
            row["score"] = format(max(1.0, baseline[row["sample_id"]] - DOWNGRADE), ".1f")
            changed += 1
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator=chr(10))
        writer.writeheader()
        writer.writerows(rows)
    return changed


def run_cli(args, env):
    completed = subprocess.run(
        [sys.executable, "-m", "ops.evals"] + list(args),
        cwd=str(REPO_ROOT), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    return completed.returncode, completed.stdout, completed.stderr


def relevance_check(gate):
    for item in gate.get("checks", []):
        if item.get("rule") == "dimension_drop" and item.get("dimension") == DIMENSION:
            return item
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="演示：relevance 评分整体下调 0.5 -> 闸门 FAIL、退出码 1")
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
    env = build_env()
    temp_root = Path(tempfile.mkdtemp(prefix="ops-evals-downgrade-half-"))
    exit_code = None
    gate_status = "unknown"
    drop_value = None
    ok = False
    try:
        ratings = temp_root / "ratings"
        ratings.mkdir(parents=True, exist_ok=True)
        changed = 0
        for name in ("rater_a.csv", "rater_b.csv"):
            shutil.copyfile(RATINGS_DIR / name, ratings / name)
            changed += downgrade_csv(ratings / name, ratings / name)

        log.line("ops.evals AC2 单点演示：某维度评分下调 0.5 -> 闸门 FAIL")
        log.line("Python " + sys.version.split()[0] + "  gateway=stub  seed=42")
        log.line("评分来源：evals/ratings/event_plan/{rater_a,rater_b}.csv（v2 的 " + DIMENSION
                 + " 改为同样例 v1 分数 - " + str(DOWNGRADE) + "，共改 " + str(changed) + " 行）")
        log.line()

        out_dir = temp_root / "runs"
        args = [
            "run", "--function", "event_plan",
            "--template-version", "v2", "--baseline", "v1",
            "--gateway", "stub", "--seed", "42",
            "--ratings-a", str(ratings / "rater_a.csv"),
            "--ratings-b", str(ratings / "rater_b.csv"),
            "--out", str(out_dir), "--run-id", RUN_ID,
        ]
        log.line("$ python -m ops.evals " + redact(" ".join(args), temp_root))
        exit_code, stdout, stderr = run_cli(args, env)
        for line in stdout.splitlines():
            if line.strip():
                log.line("  " + redact(line.strip(), temp_root))
        if stderr.strip():
            log.line("  stderr: " + stderr.strip())
        log.line()

        run_dir = out_dir / RUN_ID
        meta = load_run_meta(run_dir / "run.json")
        gate = meta.get("gate", {})
        gate_status = str(gate.get("status", "unknown"))
        check = relevance_check(gate) or {}
        drop_value = check.get("drop")
        reasons = list(gate.get("reasons", []))
        report = (run_dir / "report.md").read_text(encoding="utf-8")

        log.line("核对：")
        log.line("  exit_code=" + str(exit_code) + "（要求 1）")
        log.line("  gate=" + gate_status + "（要求 FAIL）")
        log.line("  " + DIMENSION + " check: status=" + str(check.get("status"))
                 + " drop=" + str(drop_value) + " limit=" + str(check.get("limit")))
        log.line("  reasons=" + json.dumps(reasons, ensure_ascii=False))
        log.line("  report.md 结论行：" + next((line for line in report.splitlines()
                                                   if line.startswith("结论：")), "（未找到）"))

        ok = (exit_code == 1 and gate_status == "FAIL"
              and check.get("status") == "fail"
              and drop_value is not None and abs(float(drop_value) - DOWNGRADE) < 1e-9
              and any(DIMENSION in str(reason) for reason in reasons)
              and "结论：**FAIL**" in report)
        if options.keep:
            log.line()
            log.line("临时运行目录已保留：" + redact(str(run_dir), temp_root))

        drop_text = str(DOWNGRADE) if drop_value is None else format(float(drop_value), ".1f")
        log.line()
        if ok:
            log.line("RESULT: PASS downgrade=" + drop_text + " dimension=" + DIMENSION
                     + " gate=" + gate_status + " exit_code=" + str(exit_code))
            return 0
        log.line("RESULT: FAIL downgrade=" + drop_text + " dimension=" + DIMENSION
                 + " gate=" + gate_status + " exit_code=" + str(exit_code))
        return 1
    finally:
        if handle is not None:
            handle.close()
        if not options.keep:
            shutil.rmtree(temp_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
