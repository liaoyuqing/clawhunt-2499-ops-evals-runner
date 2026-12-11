#!/usr/bin/env python3
"""静态扫描已提交的 evals/runs/*/report.md：Markdown 注入与围栏闭合（不联网）。

威胁模型：report.md 里混有外部数据集/模型输出；若动态文本未净化，攻击者可以写入
裸 HTML（<script>/<img>/<a ）、Markdown 图片（![x](url)）、外链（含 ://）或
javascript: 链接；也可以用更长的 ~~~ 提前闭合代码块，让后续内容被渲染器当成 Markdown。

检查口径：
  - 代码围栏之外（即「裸」文本）出现上述任一构造即判注入；围栏内的 JSON 内容不参与
    该计数，但必须被严格闭合的围栏包住；
  - 每个 ~~~ 或 ``` 围栏必须成对闭合，闭合围栏长度 >= 开启长度，字符一致；
  - 输出每个文件的块数与注入数，末行固定：
    RESULT: PASS files=<n> injections=0 fences=<n> balanced=<n>
"""

from __future__ import annotations

import re
import sys
import argparse
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parents[1]
RUNS_DIR = ROOT / "evals" / "runs"
FENCE_RE = re.compile(r"^(`{3,}|~{3,})([A-Za-z0-9_+.-]*)$")
PATTERNS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("html_script", re.compile(r"<script", re.IGNORECASE)),
    ("html_img", re.compile(r"<img", re.IGNORECASE)),
    ("html_anchor", re.compile(r"<a\s", re.IGNORECASE)),
    ("md_image", re.compile(r"!\[[^\]]*\]\(")),
    ("external_link", re.compile(r"://")),
    ("js_scheme", re.compile(r"javascript:", re.IGNORECASE)),
)


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return path.name


def _scan(path: Path) -> Tuple[int, int, int, List[str]]:
    """返回 (围栏块数, 成对闭合数, 裸文本注入数, 问题列表)。"""
    problems: List[str] = []
    lines = path.read_text(encoding="utf-8").splitlines()
    blocks = 0
    balanced = 0
    injections = 0
    opener = ""
    opener_len = 0
    opener_line = 0
    for number, line in enumerate(lines, start=1):
        match = FENCE_RE.match(line.strip())
        if opener:
            if match and match.group(1)[0] == opener and len(match.group(1)) >= opener_len \
                    and match.group(2) == "":
                balanced += 1
                opener = ""
            continue
        if match:
            opener = match.group(1)[0]
            opener_len = len(match.group(1))
            opener_line = number
            blocks += 1
            continue
        for name, pattern in PATTERNS:
            if pattern.search(line):
                injections += 1
                problems.append(_rel(path) + ":" + str(number) + " " + name)
    if opener:
        problems.append(_rel(path) + ":" + str(opener_line) + " 围栏未闭合")
    return blocks, balanced, injections, problems


def main(argv: List[str] = None) -> int:
    parser = argparse.ArgumentParser(description="扫描 report.md 的 Markdown 注入与围栏闭合")
    parser.add_argument("--root", default=str(RUNS_DIR), help="报告根目录（默认 evals/runs）")
    args = parser.parse_args(argv)
    runs_dir = Path(args.root)
    if not runs_dir.is_dir():
        print("RESULT: FAIL files=0 injections=0 fences=0 balanced=0")
        return 1
    reports = sorted(runs_dir.rglob("report.md"))
    total_blocks = 0
    total_balanced = 0
    total_injections = 0
    problems: List[str] = []
    for report in reports:
        blocks, balanced, injections, issues = _scan(report)
        total_blocks += blocks
        total_balanced += balanced
        total_injections += injections
        problems.extend(issues)
        print("FILE " + _rel(report) + " blocks=" + str(blocks)
              + " balanced=" + str(balanced) + " injections=" + str(injections))
    if problems or total_blocks != total_balanced or total_injections:
        for problem in problems[:20]:
            print("PROBLEM " + problem)
        print("RESULT: FAIL files=" + str(len(reports)) + " injections=" + str(total_injections)
              + " fences=" + str(total_blocks) + " balanced=" + str(total_balanced))
        return 1
    print("RESULT: PASS files=" + str(len(reports)) + " injections=" + str(total_injections)
          + " fences=" + str(total_blocks) + " balanced=" + str(total_balanced))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
