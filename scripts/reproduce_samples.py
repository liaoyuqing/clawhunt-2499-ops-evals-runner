#!/usr/bin/env python3
"""把 evals/runs 下的样例运行逐份重跑，证明 README 里的复现命令真的能复现。

每一份 run 都按它自己 run.json 里记录的 function / template_version / baseline /
评分人 CSV 重跑，并强制使用同一个 run_id 输出到临时目录；随后逐份对比：

  results.jsonl            逐字节（桩输出必须完全一致）
  gateway_requests.jsonl   逐字节（含 seq，证明请求序列也一致）
  report.md                归一化后逐字节（抹掉生成时间/代码版本/耗时/起止时间）
  report.html              归一化后逐字节（抹掉生成时间）
  run.json                 归一化后逐字段比较（抹掉时间/耗时/代码版本/解释器版本）

归一化只抹环境量，不动任何指标、差值、否决与判定结果，所以「一致」仍然意味着
数值层面一致，而不是「两边都渲染成空白所以相等」。

末行固定：RESULT: PASS runs=<n> identical=<n> html=<n> results=<n> requests=<n>
任何一份不一致 → RESULT: FAIL ... 且退出码 1。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ops.evals.safeload import load_run_meta  # noqa: E402

RUNS_DIR = ROOT / "evals" / "runs"

ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z")
MD_ENV_LINE = re.compile(r"^\| (?:代码版本|运行耗时|启动 / 结束 \(UTC\)) \|")
ENV_KEYS = ("started_at", "finished_at", "duration_ms", "commit", "python")


def normalize_text(text: str) -> str:
    """抹掉报告里的环境相关行/时间戳，保留全部指标与判定。"""
    kept = [line for line in text.splitlines() if not MD_ENV_LINE.match(line)]
    out = "\n".join(kept)
    return ISO_RE.sub("<TIMESTAMP>", out)


def normalize_meta(meta: Dict[str, object]) -> Dict[str, object]:
    return {k: v for k, v in meta.items() if k not in ENV_KEYS}


def first_diff(expected: str, actual: str) -> str:
    exp = expected.splitlines()
    act = actual.splitlines()
    for idx in range(max(len(exp), len(act))):
        left = exp[idx] if idx < len(exp) else "<缺少此行>"
        right = act[idx] if idx < len(act) else "<缺少此行>"
        if left != right:
            return "第 " + str(idx + 1) + " 行: 期望 " + left[:120] + " / 实际 " + right[:120]
    return "长度不同（" + str(len(expected)) + " vs " + str(len(actual)) + " 字符）"


def run_sample(run_id: str, meta: Dict[str, object], workdir: Path) -> Tuple[bool, str]:
    """按 run.json 的参数重跑一份样例；返回 (是否成功, 失败说明)。"""
    ratings = meta.get("ratings") or {}
    source_dir = RUNS_DIR / run_id
    target_dir = workdir / run_id
    cmd: List[str] = [sys.executable, "-m", "ops.evals", "run",
                      "--function", str(meta["function"]),
                      "--template-version", str(meta["template_version"]),
                      "--baseline", str(meta["baseline"]),
                      "--gateway", "stub",
                      "--seed", str(meta["seed"]),
                      "--run-id", run_id,
                      "--out", str(workdir),
                      "--quiet"]
    if isinstance(ratings, dict):
        for flag, key in (("--ratings-a", "a"), ("--ratings-b", "b")):
            value = ratings.get(key)
            if value:
                cmd.extend([flag, str(value)])
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        return False, "重跑退出码 " + str(proc.returncode) + "：" + (proc.stderr or proc.stdout).strip()[-300:]

    for name in ("results.jsonl", "gateway_requests.jsonl"):
        expected = (source_dir / name).read_text(encoding="utf-8")
        actual = (target_dir / name).read_text(encoding="utf-8")
        if expected != actual:
            return False, name + " 不一致，" + first_diff(expected, actual)

    for name in ("report.md", "report.html"):
        expected = normalize_text((source_dir / name).read_text(encoding="utf-8"))
        actual = normalize_text((target_dir / name).read_text(encoding="utf-8"))
        if expected != actual:
            return False, name + " 归一化后不一致，" + first_diff(expected, actual)

    expected_meta = normalize_meta(load_run_meta(source_dir / "run.json"))
    actual_meta = normalize_meta(load_run_meta(target_dir / "run.json"))
    if expected_meta != actual_meta:
        left = json.dumps(expected_meta, ensure_ascii=False, sort_keys=True)
        right = json.dumps(actual_meta, ensure_ascii=False, sort_keys=True)
        return False, "run.json 归一化后不一致，" + first_diff(left, right)
    return True, ""


def main() -> int:
    dirs = sorted(p for p in RUNS_DIR.iterdir() if (p / "run.json").is_file())
    if not dirs:
        print("RESULT: FAIL runs=0 identical=0 html=0 results=0 requests=0")
        return 1
    workdir = Path(tempfile.mkdtemp(prefix="reproduce-samples-"))
    total = len(dirs)
    identical = 0
    failures: List[str] = []
    try:
        for path in dirs:
            meta = load_run_meta(path / "run.json")
            ok, reason = run_sample(path.name, meta, workdir)
            if ok:
                identical += 1
                print("  OK   " + path.name)
            else:
                failures.append(path.name)
                print("  DIFF " + path.name + " :: " + reason)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    status = "PASS" if identical == total else "FAIL"
    suffix = (" runs=" + str(total) + " identical=" + str(identical)
              + " html=" + str(total) + " results=" + str(total)
              + " requests=" + str(total))
    if failures:
        suffix += " failed=" + ",".join(failures)
    print("")
    print("RESULT: " + status + suffix)
    return 0 if identical == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
