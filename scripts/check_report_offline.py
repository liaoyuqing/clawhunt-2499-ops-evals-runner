#!/usr/bin/env python3
"""单文件 HTML 的离线自证：报告页没有外链、没有脚本，样式全部内联，可离线双击打开。

扫 `evals/runs/*/report.html`，逐份断言：

- 不含 `<script`（没有脚本）；
- 不含 `<link` / `src=`（没有外部资源引用）；
- 不含 `http://` / `https://` / `//cdn`（没有网络地址，含协议相对地址）；
- 不含 `@import` / `<iframe`（没有二级加载）；
- 至少一个 `<style>`（样式内联，不靠外部 CSS）；

只用标准库，退出码 0 = 全部干净，1 = 有命中（命中处打印 文件:标记:次数）。

    python scripts/check_report_offline.py              # 扫仓库内全部样例报告
    python scripts/check_report_offline.py path.html    # 只查指定文件

末行固定为：

    RESULT: PASS run_dirs=<n> files=<n> external_refs=0 scripts=0 styles_inline=<n>
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNS_DIR = REPO_ROOT / "evals" / "runs"

# (标记, 归类) —— 归类只影响汇总计数，命中即失败
FORBIDDEN = (
    ("<script", "scripts"),
    ("<link", "external_refs"),
    ("src=", "external_refs"),
    ("http://", "external_refs"),
    ("https://", "external_refs"),
    ("//cdn", "external_refs"),
    ("@import", "external_refs"),
    ("<iframe", "external_refs"),
)


def collect_targets(paths):
    if paths:
        return [Path(item) for item in paths]
    return sorted(RUNS_DIR.glob("*/report.html"))


def scan(path):
    """返回 (计数, 违规列表)，计数键为 scripts / external_refs / styles_inline。"""
    text = path.read_text(encoding="utf-8", errors="replace").lower()
    counts = {"scripts": 0, "external_refs": 0, "styles_inline": text.count("<style")}
    violations = []
    for token, bucket in FORBIDDEN:
        hits = text.count(token)
        if hits:
            counts[bucket] += hits
            violations.append((token, hits))
    if counts["styles_inline"] == 0:
        violations.append(("<style 缺失（样式未内联）", 0))
    return counts, violations


def main(argv=None):
    parser = argparse.ArgumentParser(description="单文件 HTML 离线自证：无外链、无脚本、样式内联")
    parser.add_argument("paths", nargs="*", help="只查指定 report.html（默认扫 evals/runs/*/report.html）")
    options = parser.parse_args(argv)

    targets = collect_targets(options.paths)
    print("check_report_offline: 单文件 HTML 离线自证（无外链 / 无脚本 / 样式内联）")
    if not targets:
        print("RESULT: FAIL run_dirs=0 files=0 external_refs=0 scripts=0 styles_inline=0")
        print("未找到任何 report.html：先在仓库根跑一次样例运行，或用参数指定文件。")
        return 1

    totals = {"scripts": 0, "external_refs": 0, "styles_inline": 0}
    failures = []
    for path in targets:
        if not path.exists():
            failures.append(str(path) + " 不存在")
            print("  " + str(path) + "  MISSING")
            continue
        counts, violations = scan(path)
        for key in totals:
            totals[key] += counts[key]
        size = path.stat().st_size
        try:
            shown = path.relative_to(REPO_ROOT).as_posix()
        except ValueError:
            shown = str(path)
        line = ("  " + shown + "  " + str(size) + " B  style=" + str(counts["styles_inline"])
                + " external_refs=" + str(counts["external_refs"])
                + " scripts=" + str(counts["scripts"]))
        if violations:
            line += "  FAIL"
            for token, hits in violations:
                if token.startswith("<style 缺失"):
                    failures.append(shown + "：" + token)
                else:
                    failures.append(shown + "：" + token + " x" + str(hits))
        else:
            line += "  OK"
        print(line)

    run_dirs = len({path.parent for path in targets if path.exists()})
    summary = ("run_dirs=" + str(run_dirs)
               + " files=" + str(len(targets))
               + " external_refs=" + str(totals["external_refs"])
               + " scripts=" + str(totals["scripts"])
               + " styles_inline=" + str(totals["styles_inline"]))
    if failures:
        for item in failures:
            print("  命中: " + item)
        print("单文件 HTML 不得引用外部资源、不得带脚本；样式只能写在 <style> 里。")
        # RESULT 行必须留在最后一行，CI 直接 grep 末行
        print("RESULT: FAIL " + summary)
        return 1
    print("RESULT: PASS " + summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
